"""Idempotent expiry sweeper shared by EventBridge and POST /api/sweep."""

from __future__ import annotations

import json
import logging
import time

from constants import (
    COMPONENT_SPECS,
    PRIORITY_RANK,
    RACE_REQUEST_IDS,
    RESERVED_RACE_UNITS,
    utc_iso_ms,
)
from core import (
    commit,
    event_for,
    find_compatible_unit,
    get_seed_key,
    is_cond_failed,
    is_tx_canceled,
    is_tx_conflict,
    lock_unit_atomic,
    marshal_item,
    marshal_value,
    put_event_op,
    requests_table,
    scan_all,
    seed_fence,
    transact,
    units_table,
)

logger = logging.getLogger(__name__)


def _sweep_primitive(triggered_by: str) -> str:
    return "EventBridge -> Lambda" if triggered_by == "eventbridge" else "API -> Lambda (Sweeper)"


def _release_expired_locks(units: list[dict], requests_by_id: dict[str, dict], seed_key: dict, now: int, triggered_by: str) -> int:
    released = 0
    primitive = _sweep_primitive(triggered_by)
    for unit in units:
        if unit["status"] != "LOCKED":
            continue
        lease_exp = unit.get("lock_expires_at_epoch")
        if lease_exp is None or int(lease_exp) >= now:
            continue

        uid = unit["unit_id"]
        spec = COMPONENT_SPECS[unit["component_type"]]
        rem_sec = int(unit["expires_at_epoch"]) - now
        if uid in RESERVED_RACE_UNITS:
            restored_status = "AVAILABLE"
        elif rem_sec <= spec["at_risk_hours"] * 3600:
            restored_status = "AT_RISK"
        else:
            restored_status = "AVAILABLE"

        extra: list[dict] = []
        req_id = unit.get("locked_by_request_id")
        req = requests_by_id.get(req_id) if req_id else None
        reopened_req_id: str | None = None
        ev = event_for(
            unit,
            "LOCK_EXPIRED_RELEASED",
            f"Released expired lock on {uid}; restored to {restored_status}",
            actor="sweeper",
            primitive=primitive,
            severity="WARN",
            details={"previous_request_id": req_id, "restored_status": restored_status},
            now_epoch=now,
        )
        if req and req.get("assigned_unit_id") == uid and req.get("status") in ("MATCHED", "REASSIGNED", "BACKUP_LOCKED"):
            reopened_req_id = req["request_id"]
            extra.append({
                "Update": {
                    "TableName": requests_table(),
                    "Key": marshal_item({"request_id": reopened_req_id}),
                    "UpdateExpression": "SET #st = :open, assigned_unit_id = :null_val, updated_at = :ts",
                    "ConditionExpression": "#st = :old_st AND assigned_unit_id = :uid AND created_at = :created",
                    "ExpressionAttributeNames": {"#st": "status"},
                    "ExpressionAttributeValues": {
                        ":open": marshal_value("OPEN"),
                        ":null_val": marshal_value(None),
                        ":ts": marshal_value(ev["created_at"]),
                        ":old_st": marshal_value(req["status"]),
                        ":uid": marshal_value(uid),
                        ":created": marshal_value(req["created_at"]),
                    },
                }
            })

        try:
            commit(
                unit,
                {
                    "status": restored_status,
                    "locked_by_request_id": None,
                    "locked_by_hospital_id": None,
                    "lock_expires_at_epoch": None,
                },
                ev,
                extra=extra,
                seed_key=seed_key,
            )
            released += 1
        except Exception as exc:
            if is_tx_canceled(exc) or is_cond_failed(exc) or is_tx_conflict(exc):
                continue
            raise
    return released


def _flag_at_risk_units(units: list[dict], seed_key: dict, now: int, triggered_by: str) -> int:
    flagged = 0
    primitive = _sweep_primitive(triggered_by)
    for unit in units:
        if unit["status"] != "AVAILABLE":
            continue
        uid = unit["unit_id"]
        if uid in RESERVED_RACE_UNITS:
            continue
        spec = COMPONENT_SPECS[unit["component_type"]]
        rem_sec = int(unit["expires_at_epoch"]) - now
        if rem_sec <= 0 or rem_sec > spec["at_risk_hours"] * 3600:
            continue

        ev = event_for(
            unit,
            "UNIT_FLAGGED_AT_RISK",
            f"Flagged {uid} ({unit['blood_group']} {unit['component_type']}) AT_RISK ({round(rem_sec / 3600, 1)}h left)",
            actor="sweeper",
            primitive=primitive,
            severity="WARN",
            details={"expires_in_hours": round(rem_sec / 3600, 2)},
            now_epoch=now,
        )
        try:
            commit(unit, {"status": "AT_RISK"}, ev, seed_key=seed_key)
            flagged += 1
        except Exception as exc:
            if is_tx_canceled(exc) or is_cond_failed(exc) or is_tx_conflict(exc):
                continue
            raise
    return flagged


def run_sweep(triggered_by: str = "eventbridge") -> dict:
    now = int(time.time())
    seed_key = get_seed_key()
    if seed_key is None:
        logger.info("Sweep skipped: no SYSTEM_SEEDED fence found")
        return {
            "triggered_by": triggered_by,
            "expired_locks_released": 0,
            "flagged_at_risk": 0,
            "auto_locked": [],
            "skipped_requests": [],
        }

    units = scan_all(units_table())
    requests = scan_all(requests_table())
    requests_by_id = {r["request_id"]: r for r in requests}

    released = _release_expired_locks(units, requests_by_id, seed_key, now, triggered_by)
    if released:
        units = scan_all(units_table())
        requests = scan_all(requests_table())

    flagged = _flag_at_risk_units(units, seed_key, now, triggered_by)
    if flagged:
        units = scan_all(units_table())
        requests = scan_all(requests_table())

    open_reqs = [
        r for r in requests
        if r["status"] == "OPEN" and r["request_id"] not in RACE_REQUEST_IDS
    ]
    open_reqs.sort(key=lambda r: (PRIORITY_RANK.get(r["priority"], 99), r["request_id"]))

    auto_locked: list[dict] = []
    skipped_requests: list[str] = []

    for req in open_reqs:
        req_id = req["request_id"]
        current_req = req
        committed = False
        for attempt in range(2):
            cand = find_compatible_unit(units, current_req, now, mode="sweep")
            if cand is None:
                skipped_requests.append(req_id)
                committed = True
                break
            try:
                lock_unit_atomic(
                    cand["unit_id"],
                    req_id,
                    current_req["hospital_id"],
                    expected_version=int(cand["version"]),
                    unit=cand,
                    request=current_req,
                    seed_key=seed_key,
                    mode="sweep",
                    now_epoch=now,
                )
                auto_locked.append({
                    "request_id": req_id,
                    "unit_id": cand["unit_id"],
                    "blood_group": cand["blood_group"],
                    "component_type": cand["component_type"],
                })
                cand["status"] = "LOCKED"
                cand["locked_by_request_id"] = req_id
                cand["locked_by_hospital_id"] = current_req["hospital_id"]
                committed = True
                break
            except Exception as exc:
                if is_tx_canceled(exc) or is_cond_failed(exc) or is_tx_conflict(exc):
                    if attempt == 0:
                        units = scan_all(units_table())
                        requests = scan_all(requests_table())
                        refreshed = next((r for r in requests if r["request_id"] == req_id), None)
                        if not refreshed or refreshed["status"] != "OPEN":
                            committed = True
                            break
                        current_req = refreshed
                        continue
                    skipped_requests.append(req_id)
                    committed = True
                    break
                raise
        if not committed:
            skipped_requests.append(req_id)

    if released or flagged or auto_locked:
        summary_ev = event_for(
            None,
            "SWEEP_COMPLETED",
            f"Sweep ({triggered_by}): {released} released, {flagged} flagged, {len(auto_locked)} locked",
            actor="sweeper",
            primitive=_sweep_primitive(triggered_by),
            severity="INFO",
            details={
                "triggered_by": triggered_by,
                "expired_locks_released": released,
                "flagged_at_risk": flagged,
                "auto_locked_count": len(auto_locked),
                "skipped_count": len(skipped_requests),
                "timestamp": utc_iso_ms(now),
            },
            now_epoch=now,
        )
        transact([put_event_op(summary_ev), seed_fence(seed_key)])

    result = {
        "triggered_by": triggered_by,
        "expired_locks_released": released,
        "flagged_at_risk": flagged,
        "auto_locked": auto_locked,
        "skipped_requests": skipped_requests,
    }
    logger.info("Sweep result: %s", json.dumps(result))
    return result


def handler(event: dict, context: object) -> dict:
    return run_sweep(triggered_by="eventbridge")
