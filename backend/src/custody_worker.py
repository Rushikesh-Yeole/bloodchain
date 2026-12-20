"""Step Functions Standard workflow Lambda task worker for BloodChain."""

from __future__ import annotations

import time
from typing import Any

from constants import COMPONENT_SPECS, LOCK_LEASE_SECONDS, TICK_SIM_MIN, TICK_WAIT_SECONDS
from core import (
    advance_box_temp,
    build_unit_update_op,
    commit,
    compute_holdover_min,
    decide_sla,
    event_for,
    find_compatible_unit,
    find_salvage_hub,
    get,
    get_seed_key,
    is_cond_failed,
    is_tx_canceled,
    is_tx_conflict,
    marshal_item,
    marshal_value,
    put_event_op,
    requests_table,
    scan_all,
    seed_fence,
    transact,
    units_table,
)


def _flat(
    unit_id: str,
    wait_seconds: int,
    execution_arn: str | None,
    *,
    decision: str | None = None,
    breach_reason: str | None = None,
    salvage_bank_id: str | None = None,
    salvage_eta_min: int | None = None,
    backup_unit_id: str | None = None,
    tick_count: int = 0,
) -> dict:
    return {
        "unit_id": unit_id,
        "wait_seconds": int(wait_seconds),
        "execution_arn": execution_arn,
        "decision": decision,
        "breach_reason": breach_reason,
        "salvage_bank_id": salvage_bank_id,
        "salvage_eta_min": salvage_eta_min,
        "backup_unit_id": backup_unit_id,
        "tick_count": int(tick_count),
    }


def _load_fenced_unit(unit_id: str, execution_arn: str | None) -> tuple[dict, dict]:
    seed_key = get_seed_key()
    if seed_key is None:
        raise RuntimeError("Missing SYSTEM_SEEDED fence")
    unit = get(units_table(), {"unit_id": unit_id})
    if unit is None:
        raise RuntimeError(f"Unit {unit_id} not found")
    if execution_arn is not None and unit.get("execution_arn") != execution_arn:
        raise RuntimeError(f"Stale execution ARN for {unit_id}")
    return unit, seed_key


def _do_init(unit_id: str, wait_seconds: int, execution_arn: str | None, prev_ctx: dict) -> dict:
    unit, seed_key = _load_fenced_unit(unit_id, execution_arn)
    if unit["status"] != "IN_TRANSIT":
        raise RuntimeError(f"Cannot INIT unit {unit_id} in status {unit['status']}")
    if unit.get("temp_history"):
        return _flat(unit_id, wait_seconds, execution_arn, tick_count=int(unit["tick_count"]))

    seal_code = prev_ctx.get("seal_code") or unit.get("seal_code")
    seal_status = unit.get("seal_status") if unit.get("seal_status") in ("INTACT", "BROKEN") else "INTACT"
    dispatch_epoch = int(unit.get("dispatch_epoch") or int(time.time()))
    init_point = {
        "t_min": 0,
        "temp_c": round(float(unit["box_temp_c"]), 4),
        "ambient_c": round(float(unit["ambient_temp_c"]), 4),
        "holdover_min": round(float(unit["holdover_remaining_min"]), 2),
    }
    ev = event_for(
        unit,
        "PICKUP_SEALED",
        f"Sealed pickup {seal_code or 'UNSET'} for {unit_id} ({unit['origin_bank_id']} -> {unit['destination_bank_id']})",
        actor="custody-sfn",
        primitive="Step Functions: InitializeCustody",
        severity="INFO",
        details={
            "seal_code": seal_code,
            "seal_status": seal_status,
            "box_temp_c": init_point["temp_c"],
            "ambient_temp_c": init_point["ambient_c"],
            "holdover_min": init_point["holdover_min"],
            "eta_total_min": unit["eta_total_min"],
        },
        execution_arn=execution_arn,
    )
    try:
        commit(
            unit,
            {
                "seal_code": seal_code,
                "seal_status": seal_status,
                "dispatch_epoch": dispatch_epoch,
                "temp_history": [init_point],
            },
            ev,
            seed_key=seed_key,
            expected_arn=execution_arn,
            extra_cond="size(temp_history) = :zero_len",
            extra_values={":zero_len": {"N": "0"}},
        )
    except Exception as exc:
        if is_tx_canceled(exc) or is_cond_failed(exc):
            fresh = get(units_table(), {"unit_id": unit_id})
            if fresh and fresh.get("execution_arn") == execution_arn and fresh.get("temp_history"):
                return _flat(unit_id, wait_seconds, execution_arn, tick_count=int(fresh["tick_count"]))
        raise

    return _flat(unit_id, wait_seconds, execution_arn, tick_count=int(unit["tick_count"]))


def _do_evaluate(unit_id: str, wait_seconds: int, execution_arn: str | None, prev_ctx: dict) -> dict:
    prior_tick = int(prev_ctx.get("tick_count") or 0)
    seed_key = get_seed_key()
    if seed_key is None:
        raise RuntimeError("Missing SYSTEM_SEEDED fence")

    for attempt in range(2):
        unit = get(units_table(), {"unit_id": unit_id})
        if unit is None:
            raise RuntimeError(f"Unit {unit_id} not found")
        if execution_arn is not None and unit.get("execution_arn") != execution_arn:
            raise RuntimeError(f"Stale execution ARN for {unit_id}")
        if unit["status"] != "IN_TRANSIT":
            raise RuntimeError(f"Cannot EVALUATE unit {unit_id} in status {unit['status']}")

        cur_tick = int(unit["tick_count"])
        if cur_tick > prior_tick:
            # Already committed on an earlier invocation for this tick — do not double-tick.
            dispatch_epoch = int(unit.get("dispatch_epoch") or int(time.time()))
            expiry_min = (int(unit["expires_at_epoch"]) - dispatch_epoch) / 60.0 - float(unit["elapsed_min"])
            res = decide_sla(unit, expiry_min)
            return _flat(
                unit_id,
                wait_seconds,
                execution_arn,
                decision=unit.get("last_decision") or res["decision"],
                breach_reason=res["breach_reason"],
                salvage_bank_id=res["salvage_bank_id"],
                salvage_eta_min=res["salvage_eta_min"],
                backup_unit_id=unit.get("backup_unit_id"),
                tick_count=cur_tick,
            )

        chaos_pending = bool(unit.get("chaos_pending", False))
        eta_rem = float(unit["eta_remaining_min"])
        dt = 0.0 if chaos_pending else min(TICK_SIM_MIN, max(eta_rem, 0.0))

        spec = COMPONENT_SPECS[unit["component_type"]]
        tau = float(unit["tau_min"])
        t_amb = float(unit["ambient_temp_c"])
        t_raw = advance_box_temp(unit["box_temp_c"], t_amb, dt, tau)
        new_temp = round(t_raw, 4)
        new_elapsed = round(float(unit["elapsed_min"]) + dt, 4)
        new_eta_rem = round(max(eta_rem - dt, 0.0), 4)
        new_holdover = compute_holdover_min(t_raw, t_amb, spec["t_min_c"], spec["t_max_c"], tau)
        new_tick = cur_tick + 1

        dispatch_epoch = int(unit.get("dispatch_epoch") or int(time.time()))
        expiry_min = (int(unit["expires_at_epoch"]) - dispatch_epoch) / 60.0 - new_elapsed

        cand = {
            **unit,
            "box_temp_c": new_temp,
            "elapsed_min": new_elapsed,
            "eta_remaining_min": new_eta_rem,
            "holdover_remaining_min": new_holdover,
            "tick_count": new_tick,
        }
        res = decide_sla(cand, expiry_min)
        decision = res["decision"]

        pt = {
            "t_min": new_elapsed,
            "temp_c": new_temp,
            "ambient_c": round(t_amb, 4),
            "holdover_min": new_holdover,
        }
        new_history = (list(unit.get("temp_history") or []) + [pt])[-25:]

        severity = "CRITICAL" if decision == "QUARANTINE" else ("WARN" if decision == "SALVAGE_DIVERT" else "INFO")
        ev = event_for(
            unit,
            "THERMAL_TICK",
            f"Tick {new_tick}: {new_temp:.2f}°C, holdover {new_holdover:.2f}m vs ETA {new_eta_rem:.1f}m -> {decision}",
            actor="custody-sfn",
            primitive="Step Functions: EvaluateThermalSLA",
            severity=severity,
            details={
                "tick_count": new_tick,
                "dt_min": dt,
                "chaos_pending_cleared": chaos_pending,
                "box_temp_c": new_temp,
                "ambient_temp_c": round(t_amb, 4),
                "holdover_min": new_holdover,
                "eta_remaining_min": new_eta_rem,
                "expiry_min": round(expiry_min, 2),
                "decision": decision,
                "breach_reason": res["breach_reason"],
            },
            execution_arn=execution_arn,
        )
        try:
            commit(
                unit,
                {
                    "box_temp_c": new_temp,
                    "elapsed_min": new_elapsed,
                    "eta_remaining_min": new_eta_rem,
                    "holdover_remaining_min": new_holdover,
                    "tick_count": new_tick,
                    "temp_history": new_history,
                    "chaos_pending": False,
                    "last_decision": decision,
                },
                ev,
                seed_key=seed_key,
                expected_arn=execution_arn,
                extra_cond="tick_count = :prior_tick",
                extra_values={":prior_tick": marshal_value(cur_tick)},
            )
            return _flat(
                unit_id,
                wait_seconds,
                execution_arn,
                decision=decision,
                breach_reason=res["breach_reason"],
                salvage_bank_id=res["salvage_bank_id"],
                salvage_eta_min=res["salvage_eta_min"],
                backup_unit_id=unit.get("backup_unit_id"),
                tick_count=new_tick,
            )
        except Exception as exc:
            if (is_tx_canceled(exc) or is_cond_failed(exc) or is_tx_conflict(exc)) and attempt == 0:
                continue
            raise

    raise RuntimeError(f"Failed to commit EVALUATE for {unit_id}")


def _do_complete(unit_id: str, wait_seconds: int, execution_arn: str | None, prev_ctx: dict) -> dict:
    unit, seed_key = _load_fenced_unit(unit_id, execution_arn)
    if prev_ctx.get("decision") != "DELIVER":
        raise RuntimeError(f"COMPLETE requires DELIVER decision, got {prev_ctx.get('decision')}")
    if unit["status"] != "IN_TRANSIT":
        raise RuntimeError(f"Cannot COMPLETE unit {unit_id} in status {unit['status']}")
    if unit.get("seal_status") != "INTACT":
        raise RuntimeError(f"Refusing to COMPLETE unit {unit_id} with seal_status={unit.get('seal_status')}")

    req_id = unit.get("locked_by_request_id")
    extra: list[dict] = []
    ev = event_for(
        unit,
        "CUSTODY_DELIVERED",
        f"Delivered {unit_id} intact to {unit['destination_bank_id']} at {float(unit['box_temp_c']):.2f}°C",
        actor="custody-sfn",
        primitive="Step Functions: CompleteCustody",
        severity="SUCCESS",
        details={
            "destination_bank_id": unit["destination_bank_id"],
            "box_temp_c": round(float(unit["box_temp_c"]), 4),
            "request_id": req_id,
        },
        execution_arn=execution_arn,
    )
    if req_id:
        req = get(requests_table(), {"request_id": req_id})
        if not req or req.get("assigned_unit_id") != unit_id or req.get("status") != "IN_TRANSIT":
            raise RuntimeError(f"Linked request {req_id} not IN_TRANSIT for {unit_id}")
        extra.append({
            "Update": {
                "TableName": requests_table(),
                "Key": marshal_item({"request_id": req_id}),
                "UpdateExpression": "SET #st = :fulfilled, updated_at = :ts",
                "ConditionExpression": "#st = :in_transit AND assigned_unit_id = :uid",
                "ExpressionAttributeNames": {"#st": "status"},
                "ExpressionAttributeValues": {
                    ":fulfilled": marshal_value("FULFILLED"),
                    ":in_transit": marshal_value("IN_TRANSIT"),
                    ":uid": marshal_value(unit_id),
                    ":ts": marshal_value(ev["created_at"]),
                },
            }
        })

    commit(
        unit,
        {
            "status": "DELIVERED",
            "bank_id": unit["destination_bank_id"],
            "eta_remaining_min": 0,
            "last_decision": "DELIVER",
        },
        ev,
        extra=extra,
        seed_key=seed_key,
        expected_arn=execution_arn,
    )
    return _flat(
        unit_id,
        wait_seconds,
        execution_arn,
        decision="DELIVER",
        backup_unit_id=unit.get("backup_unit_id"),
        tick_count=int(unit["tick_count"]),
    )


def _do_divert(unit_id: str, wait_seconds: int, execution_arn: str | None, prev_ctx: dict) -> dict:
    unit, seed_key = _load_fenced_unit(unit_id, execution_arn)
    if unit["status"] != "IN_TRANSIT":
        raise RuntimeError(f"Cannot DIVERT unit {unit_id} in status {unit['status']}")

    salvage_bank_id = prev_ctx.get("salvage_bank_id")
    salvage_eta_min = prev_ctx.get("salvage_eta_min")
    breach_reason = prev_ctx.get("breach_reason") or "HOLDOVER_BELOW_ETA"

    if not salvage_bank_id or salvage_eta_min is None:
        dispatch_epoch = int(unit.get("dispatch_epoch") or int(time.time()))
        expiry_min = (int(unit["expires_at_epoch"]) - dispatch_epoch) / 60.0 - float(unit["elapsed_min"])
        hub = find_salvage_hub(unit, expiry_min)
        if not hub:
            raise RuntimeError(f"No reachable salvage hub for {unit_id}")
        salvage_bank_id, salvage_eta_min = hub

    orig_dest = unit["destination_bank_id"]
    ev = event_for(
        unit,
        "SALVAGE_DIVERTED",
        f"Diverted {unit_id} from {orig_dest} to salvage hub {salvage_bank_id} ({salvage_eta_min}m): {breach_reason}",
        actor="custody-sfn",
        primitive="Step Functions: ExecuteSalvageDivert",
        severity="WARN",
        details={
            "original_destination_bank_id": orig_dest,
            "salvage_bank_id": salvage_bank_id,
            "salvage_eta_min": salvage_eta_min,
            "breach_reason": breach_reason,
            "holdover_remaining_min": unit["holdover_remaining_min"],
            "eta_remaining_min": unit["eta_remaining_min"],
        },
        execution_arn=execution_arn,
    )
    commit(
        unit,
        {
            "status": "DIVERTED",
            "original_destination_bank_id": orig_dest,
            "destination_bank_id": salvage_bank_id,
            "eta_total_min": salvage_eta_min,
            "eta_remaining_min": salvage_eta_min,
            "breach_reason": breach_reason,
            "last_decision": "SALVAGE_DIVERT",
        },
        ev,
        seed_key=seed_key,
        expected_arn=execution_arn,
    )
    return _flat(
        unit_id,
        wait_seconds,
        execution_arn,
        decision="SALVAGE_DIVERT",
        breach_reason=breach_reason,
        salvage_bank_id=salvage_bank_id,
        salvage_eta_min=salvage_eta_min,
        backup_unit_id=unit.get("backup_unit_id"),
        tick_count=int(unit["tick_count"]),
    )


def lock_backup(failed: dict, seed_key: dict, *, now_epoch: int | None = None) -> dict:
    if failed.get("backup_unit_id"):
        return {"backup_unit_id": failed["backup_unit_id"], "escalated": False}

    req_id = failed.get("locked_by_request_id")
    if not req_id:
        return {"backup_unit_id": None, "escalated": False}

    now = int(time.time()) if now_epoch is None else int(now_epoch)
    failed_id = failed["unit_id"]
    exec_arn = failed.get("execution_arn")

    for attempt in range(2):
        cur_failed = failed if attempt == 0 else (get(units_table(), {"unit_id": failed_id}) or failed)
        if cur_failed.get("backup_unit_id"):
            return {"backup_unit_id": cur_failed["backup_unit_id"], "escalated": False}

        req = get(requests_table(), {"request_id": req_id})
        if not req or req.get("assigned_unit_id") != failed_id or req.get("status") not in ("IN_TRANSIT", "MATCHED"):
            return {
                "backup_unit_id": cur_failed.get("backup_unit_id"),
                "escalated": bool(req and req.get("status") == "ESCALATED_NO_BACKUP"),
            }

        units = scan_all(units_table())
        cand = find_compatible_unit(units, req, now, mode="backup", failed=cur_failed)

        if cand is not None:
            lock_ev = event_for(
                cand,
                "UNIT_LOCKED",
                f"Backup locked {cand['unit_id']} ({cand['blood_group']} {cand['component_type']}) for {req_id} replacing {failed_id}",
                actor="custody-sfn",
                primitive="Step Functions: LockBackupUnit",
                severity="INFO",
                details={
                    "request_id": req_id,
                    "hospital_id": req["hospital_id"],
                    "replacing_unit_id": failed_id,
                    "mode": "backup",
                },
                now_epoch=now,
            )
            backup_ev = event_for(
                cur_failed,
                "BACKUP_LOCKED",
                f"Failover locked backup {cand['unit_id']} at {cand['bank_id']} for {req_id}",
                actor="custody-sfn",
                primitive="Step Functions: LockBackupUnit",
                severity="SUCCESS",
                details={
                    "request_id": req_id,
                    "backup_unit_id": cand["unit_id"],
                    "backup_bank_id": cand["bank_id"],
                },
                execution_arn=exec_arn,
                now_epoch=now,
            )
            cand_op = build_unit_update_op(
                cand,
                {
                    "status": "LOCKED",
                    "locked_by_request_id": req_id,
                    "locked_by_hospital_id": req["hospital_id"],
                    "lock_expires_at_epoch": now + LOCK_LEASE_SECONDS,
                },
                lock_ev["event_hash"],
                updated_at=lock_ev["created_at"],
            )
            failed_op = build_unit_update_op(
                cur_failed,
                {"backup_unit_id": cand["unit_id"]},
                backup_ev["event_hash"],
                expected_arn=exec_arn,
                updated_at=backup_ev["created_at"],
            )
            req_op = {
                "Update": {
                    "TableName": requests_table(),
                    "Key": marshal_item({"request_id": req_id}),
                    "UpdateExpression": (
                        "SET #st = :bk, previous_unit_id = :fid, assigned_unit_id = :cid, "
                        "attempt_count = attempt_count + :one, updated_at = :ts"
                    ),
                    "ConditionExpression": "#st = :r_st AND assigned_unit_id = :fid AND created_at = :created",
                    "ExpressionAttributeNames": {"#st": "status"},
                    "ExpressionAttributeValues": {
                        ":bk": marshal_value("BACKUP_LOCKED"),
                        ":fid": marshal_value(failed_id),
                        ":cid": marshal_value(cand["unit_id"]),
                        ":one": {"N": "1"},
                        ":ts": marshal_value(backup_ev["created_at"]),
                        ":r_st": marshal_value(req["status"]),
                        ":created": marshal_value(req["created_at"]),
                    },
                }
            }
            try:
                transact([
                    cand_op,
                    put_event_op(lock_ev),
                    failed_op,
                    put_event_op(backup_ev),
                    req_op,
                    seed_fence(seed_key),
                ])
                return {"backup_unit_id": cand["unit_id"], "escalated": False}
            except Exception as exc:
                if (is_tx_canceled(exc) or is_cond_failed(exc) or is_tx_conflict(exc)) and attempt == 0:
                    continue
                raise
        else:
            esc_ev = event_for(
                cur_failed,
                "NO_BACKUP_AVAILABLE",
                f"No compatible backup available for {req_id} after {failed_id} failure; escalated",
                actor="custody-sfn",
                primitive="Step Functions: LockBackupUnit",
                severity="CRITICAL",
                details={
                    "request_id": req_id,
                    "component_type": req["component_type"],
                    "blood_group": req["blood_group"],
                    "policy": "EXACT_MATCH_PLATELET_BACKUP" if req["component_type"] == "PLATELET" else "PRBC_COMPAT",
                },
                execution_arn=exec_arn,
                now_epoch=now,
            )
            failed_op = build_unit_update_op(
                cur_failed,
                {"backup_unit_id": None},
                esc_ev["event_hash"],
                expected_arn=exec_arn,
                updated_at=esc_ev["created_at"],
            )
            req_op = {
                "Update": {
                    "TableName": requests_table(),
                    "Key": marshal_item({"request_id": req_id}),
                    "UpdateExpression": (
                        "SET #st = :esc, previous_unit_id = :fid, assigned_unit_id = :null_val, "
                        "attempt_count = attempt_count + :one, updated_at = :ts"
                    ),
                    "ConditionExpression": "#st = :r_st AND assigned_unit_id = :fid AND created_at = :created",
                    "ExpressionAttributeNames": {"#st": "status"},
                    "ExpressionAttributeValues": {
                        ":esc": marshal_value("ESCALATED_NO_BACKUP"),
                        ":fid": marshal_value(failed_id),
                        ":null_val": marshal_value(None),
                        ":one": {"N": "1"},
                        ":ts": marshal_value(esc_ev["created_at"]),
                        ":r_st": marshal_value(req["status"]),
                        ":created": marshal_value(req["created_at"]),
                    },
                }
            }
            try:
                transact([
                    failed_op,
                    put_event_op(esc_ev),
                    req_op,
                    seed_fence(seed_key),
                ])
                return {"backup_unit_id": None, "escalated": True}
            except Exception as exc:
                if (is_tx_canceled(exc) or is_cond_failed(exc) or is_tx_conflict(exc)) and attempt == 0:
                    continue
                raise

    raise RuntimeError(f"Backup allocation contended for {failed_id}")


def _do_lock_backup(unit_id: str, wait_seconds: int, execution_arn: str | None, prev_ctx: dict) -> dict:
    unit, seed_key = _load_fenced_unit(unit_id, execution_arn)
    if unit["status"] not in ("DIVERTED", "QUARANTINED"):
        raise RuntimeError(f"Cannot LOCK_BACKUP for unit {unit_id} in status {unit['status']}")
    bk = lock_backup(unit, seed_key)
    return _flat(
        unit_id,
        wait_seconds,
        execution_arn,
        decision=prev_ctx.get("decision"),
        breach_reason=prev_ctx.get("breach_reason") or unit.get("breach_reason"),
        salvage_bank_id=prev_ctx.get("salvage_bank_id") or unit.get("destination_bank_id"),
        salvage_eta_min=prev_ctx.get("salvage_eta_min"),
        backup_unit_id=bk["backup_unit_id"],
        tick_count=int(unit["tick_count"]),
    )


def _do_quarantine(unit_id: str, wait_seconds: int, execution_arn: str | None, prev_ctx: dict) -> dict:
    unit, seed_key = _load_fenced_unit(unit_id, execution_arn)
    reason = prev_ctx.get("breach_reason") or unit.get("breach_reason") or "SEAL_BROKEN"

    if unit["status"] == "IN_TRANSIT":
        ev = event_for(
            unit,
            "UNIT_QUARANTINED",
            f"Quarantined {unit_id}; unsafe delivery refused ({reason})",
            actor="custody-sfn",
            primitive="Step Functions: QuarantineUnit",
            severity="CRITICAL",
            details={
                "breach_reason": reason,
                "seal_status": unit.get("seal_status"),
                "box_temp_c": unit.get("box_temp_c"),
            },
            execution_arn=execution_arn,
        )
        commit(
            unit,
            {
                "status": "QUARANTINED",
                "breach_reason": reason,
                "last_decision": "QUARANTINE",
            },
            ev,
            seed_key=seed_key,
            expected_arn=execution_arn,
        )
        failed = get(units_table(), {"unit_id": unit_id}) or unit
    elif unit["status"] == "QUARANTINED":
        failed = unit
    else:
        raise RuntimeError(f"Cannot QUARANTINE unit {unit_id} in status {unit['status']}")

    bk = lock_backup(failed, seed_key)
    return _flat(
        unit_id,
        wait_seconds,
        execution_arn,
        decision="QUARANTINE",
        breach_reason=failed.get("breach_reason") or reason,
        backup_unit_id=bk["backup_unit_id"],
        tick_count=int(failed["tick_count"]),
    )


def _do_complete_salvage(unit_id: str, wait_seconds: int, execution_arn: str | None, prev_ctx: dict) -> dict:
    unit, seed_key = _load_fenced_unit(unit_id, execution_arn)
    if unit["status"] != "DIVERTED":
        raise RuntimeError(f"Cannot COMPLETE_SALVAGE unit {unit_id} in status {unit['status']}")
    if unit.get("seal_status") != "INTACT":
        raise RuntimeError(f"Refusing salvage delivery for {unit_id} with seal_status={unit.get('seal_status')}")

    spec = COMPONENT_SPECS[unit["component_type"]]
    dt = max(float(unit["eta_remaining_min"]), 0.0)
    tau = float(unit["tau_min"])
    t_amb = float(unit["ambient_temp_c"])
    t_raw = advance_box_temp(unit["box_temp_c"], t_amb, dt, tau)
    if t_raw < spec["t_min_c"] or t_raw > spec["t_max_c"]:
        raise RuntimeError(f"Salvage arrival temperature {t_raw:.2f}C outside safe band for {unit_id}")

    new_temp = round(t_raw, 4)
    new_elapsed = round(float(unit["elapsed_min"]) + dt, 4)
    dispatch_epoch = int(unit.get("dispatch_epoch") or int(time.time()))
    expiry_min = (int(unit["expires_at_epoch"]) - dispatch_epoch) / 60.0 - new_elapsed
    if expiry_min < 0:
        raise RuntimeError(f"Salvage unit {unit_id} expired before hub arrival")

    new_holdover = compute_holdover_min(t_raw, t_amb, spec["t_min_c"], spec["t_max_c"], tau)
    pt = {
        "t_min": new_elapsed,
        "temp_c": new_temp,
        "ambient_c": round(t_amb, 4),
        "holdover_min": new_holdover,
    }
    new_history = (list(unit.get("temp_history") or []) + [pt])[-25:]

    ev = event_for(
        unit,
        "CUSTODY_DELIVERED_SALVAGE",
        f"Salvage delivered {unit_id} to {unit['destination_bank_id']} at {new_temp:.2f}°C",
        actor="custody-sfn",
        primitive="Step Functions: DeliverSalvagedUnit",
        severity="SUCCESS",
        details={
            "salvage_bank_id": unit["destination_bank_id"],
            "original_destination_bank_id": unit.get("original_destination_bank_id"),
            "box_temp_c": new_temp,
            "holdover_min": new_holdover,
            "backup_unit_id": unit.get("backup_unit_id"),
        },
        execution_arn=execution_arn,
    )
    commit(
        unit,
        {
            "status": "DELIVERED_SALVAGE",
            "bank_id": unit["destination_bank_id"],
            "box_temp_c": new_temp,
            "elapsed_min": new_elapsed,
            "eta_remaining_min": 0,
            "holdover_remaining_min": new_holdover,
            "temp_history": new_history,
        },
        ev,
        seed_key=seed_key,
        expected_arn=execution_arn,
    )
    return _flat(
        unit_id,
        wait_seconds,
        execution_arn,
        decision="SALVAGE_DIVERT",
        breach_reason=unit.get("breach_reason"),
        salvage_bank_id=unit["destination_bank_id"],
        salvage_eta_min=0,
        backup_unit_id=unit.get("backup_unit_id"),
        tick_count=int(unit["tick_count"]),
    )


_DISPATCH: dict[str, Any] = {
    "INIT": _do_init,
    "EVALUATE": _do_evaluate,
    "COMPLETE": _do_complete,
    "DIVERT": _do_divert,
    "QUARANTINE": _do_quarantine,
    "LOCK_BACKUP": _do_lock_backup,
    "COMPLETE_SALVAGE": _do_complete_salvage,
}


def handler(event: dict, context: object) -> dict:
    action = event.get("action")
    fn = _DISPATCH.get(action)
    if fn is None:
        raise ValueError(f"Unknown custody worker action: {action!r}")
    unit_id = event["unit_id"]
    wait_seconds = int(event.get("wait_seconds", TICK_WAIT_SECONDS))
    execution_arn = event.get("execution_arn")
    prev_ctx = event.get("context") or {}
    return fn(unit_id, wait_seconds, execution_arn, prev_ctx)
