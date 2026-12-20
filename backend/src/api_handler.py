"""HTTP API v2 Lambda handler for the 7 BloodChain routes."""

from __future__ import annotations

import base64
import concurrent.futures
import json
import logging
import math
import random
import re
import threading
import time
import uuid
from typing import Any

from constants import (
    BANKS,
    COMPONENT_SPECS,
    FOG_DELAY_MIN,
    INTERNAL_UNIT_FIELDS,
    RACE_FALLBACK_UNIT_ID,
    RACE_TARGET_UNIT_ID,
    RESERVED_RACE_UNITS,
    ROUTE_PAIRS,
    SEAL_BROKEN_TAU_FACTOR,
    TICK_WAIT_SECONDS,
    seed_rows,
    utc_iso_ms,
)
from core import (
    aws_error_code,
    aws_region,
    build_unit_update_op,
    cancellation_reasons,
    clients,
    commit,
    compute_holdover_min,
    event_for,
    events_table,
    get,
    get_seed_key,
    is_cond_failed,
    is_tx_canceled,
    is_tx_conflict,
    json_default,
    lock_unit_atomic,
    marshal_item,
    marshal_value,
    put_event_op,
    query_feed,
    requests_table,
    route_eta,
    scan_all,
    seed_fence,
    state_machine_arn,
    transact,
    units_table,
)
from sweeper_handler import run_sweep

logger = logging.getLogger(__name__)

_SEAL_RE = re.compile(r"^SEAL-[0-9]{4}$")
_VALID_CHAOS = frozenset({"FOG_DELAY", "THERMAL_SPIKE", "TEMP_SPIKE", "COLD_SNAP", "BREAK_SEAL"})
_CONFLICT_BACKOFF_S = (0.05, 0.10, 0.20)
_TIMEOUT_ERROR_CODES = frozenset({"RequestTimeout", "InternalFailure", "ServiceUnavailable", "ThrottlingException"})


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, conflict_reason: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.conflict_reason = conflict_reason

    def to_payload(self) -> dict:
        body: dict[str, Any] = {"error": self.message, "code": self.code}
        if self.conflict_reason is not None:
            body["conflict_reason"] = self.conflict_reason
        return body


def console_url(execution_arn: str, region: str) -> str:
    return f"https://{region}.console.aws.amazon.com/states/home?region={region}#/v2/executions/details/{execution_arn}"


def reply(status: int, data: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
        },
        "body": json.dumps(data, default=json_default, allow_nan=False),
    }


def _reject_nonfinite(token: str) -> None:
    raise ValueError(f"Non-finite JSON constant: {token}")


def _parse_body(event: dict) -> dict:
    raw = event.get("body")
    if raw is None or raw == "":
        return {}
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except Exception as exc:
            raise ApiError(400, "INVALID_BODY", "Malformed base64 request body") from exc
    try:
        parsed = json.loads(raw, parse_constant=_reject_nonfinite)
    except Exception as exc:
        raise ApiError(400, "INVALID_JSON", "Malformed JSON request body") from exc
    if not isinstance(parsed, dict):
        raise ApiError(400, "INVALID_JSON", "Request body must be a JSON object")
    return parsed


def _require_str(body: dict, key: str) -> str:
    val = body.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ApiError(400, "MISSING_FIELD", f"Field '{key}' must be a non-empty string")
    return val.strip()


def _parse_optional_number(val: Any, default: float, *, positive: bool = False) -> float:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ApiError(400, "INVALID_NUMBER", "Value must be a finite number")
    num = float(val)
    if not math.isfinite(num):
        raise ApiError(400, "INVALID_NUMBER", "Value must be finite")
    if positive and num <= 0:
        raise ApiError(400, "INVALID_NUMBER", "Value must be greater than zero")
    return num


def _require_seed_key() -> dict:
    seed_key = get_seed_key()
    if seed_key is None:
        raise ApiError(409, "NOT_SEEDED", "Database not seeded; run Reset Demo first")
    return seed_key


def public_unit(unit: dict, now: int) -> dict:
    out = {k: v for k, v in unit.items() if k not in INTERNAL_UNIT_FIELDS}
    out["expires_in_hours"] = round((int(unit["expires_at_epoch"]) - now) / 3600.0, 2)
    return out


# ---------------------------------------------------------------------------
# Route 1: GET /api/state
# ---------------------------------------------------------------------------


def state() -> dict:
    now = int(time.time())
    units_raw = scan_all(units_table())
    reqs_raw = scan_all(requests_table())
    events = query_feed(limit=60)

    units_raw.sort(key=lambda u: u["unit_id"])
    reqs_raw.sort(key=lambda r: r["request_id"])
    units = [public_unit(u, now) for u in units_raw]

    delivered = sum(1 for u in units if u["status"] == "DELIVERED")
    salvaged = sum(1 for u in units if u["status"] == "DELIVERED_SALVAGE")
    summary = {
        "total_units": len(units),
        "at_risk_count": sum(1 for u in units if u["status"] == "AT_RISK"),
        "locked_count": sum(1 for u in units if u["status"] == "LOCKED"),
        "in_transit_count": sum(1 for u in units if u["status"] == "IN_TRANSIT"),
        "salvaged_count": salvaged,
        "quarantined_count": sum(1 for u in units if u["status"] == "QUARANTINED"),
        "delivered_count": delivered,
        "units_saved_total": delivered + salvaged,
        "open_requests": sum(1 for r in reqs_raw if r["status"] == "OPEN"),
        "backup_locked_requests": sum(1 for r in reqs_raw if r["status"] == "BACKUP_LOCKED"),
    }

    return {
        "server_time": utc_iso_ms(now),
        "aws_region": aws_region(),
        "state_machine_arn": state_machine_arn(),
        "banks": [BANKS[bid] for bid in sorted(BANKS)],
        "routes": [
            {"from": a, "to": b, "km": km, "eta_min": eta}
            for a, b, km, eta in ROUTE_PAIRS
        ],
        "units": units,
        "requests": reqs_raw,
        "events": events,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# Route 3: POST /api/lock
# ---------------------------------------------------------------------------


def lock(body: dict) -> dict:
    unit_id = _require_str(body, "unit_id")
    request_id = _require_str(body, "request_id")
    hospital_id = _require_str(body, "hospital_id")

    seed_key = _require_seed_key()
    unit = get(units_table(), {"unit_id": unit_id})
    if unit is None:
        raise ApiError(404, "UNIT_NOT_FOUND", f"Unit {unit_id} not found")
    req = get(requests_table(), {"request_id": request_id})
    if req is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", f"Request {request_id} not found")
    if unit_id in RESERVED_RACE_UNITS:
        raise ApiError(409, "RESERVED_UNIT", f"Unit {unit_id} is reserved for race demo")
    if req["status"] != "OPEN" or req["hospital_id"] != hospital_id:
        raise ApiError(409, "INVALID_REQUEST_STATE", f"Request {request_id} is not OPEN for {hospital_id}")

    try:
        lock_unit_atomic(
            unit_id,
            request_id,
            hospital_id,
            expected_version=int(unit["version"]),
            unit=unit,
            request=req,
            seed_key=seed_key,
            mode="normal",
        )
    except ValueError as exc:
        raise ApiError(409, "INELIGIBLE_UNIT", str(exc)) from exc
    except Exception as exc:
        if is_tx_canceled(exc) or is_cond_failed(exc):
            raise ApiError(409, "LOCK_CONFLICT", "Unit already locked", conflict_reason="ConditionalCheckFailed") from exc
        raise

    return {"unit_id": unit_id, "request_id": request_id, "status": "LOCKED"}


# ---------------------------------------------------------------------------
# Route 4: POST /api/race-demo
# ---------------------------------------------------------------------------


def _race_contender(
    target: dict,
    req: dict,
    expected_version: int,
    seed_key: dict,
    barrier: threading.Barrier,
    now: int,
) -> dict:
    req_id = req["request_id"]
    hosp_id = req["hospital_id"]
    barrier.wait()
    t0 = time.perf_counter()

    for idx in range(len(_CONFLICT_BACKOFF_S) + 1):
        try:
            lock_unit_atomic(
                target["unit_id"],
                req_id,
                hosp_id,
                expected_version=expected_version,
                unit=target,
                request=req,
                seed_key=seed_key,
                mode="normal",
                now_epoch=now,
            )
            return {
                "request_id": req_id,
                "hospital_id": hosp_id,
                "outcome": "LOCKED",
                "http_status": 200,
                "latency_ms": max(1, int(round((time.perf_counter() - t0) * 1000))),
                "assigned_unit_id": target["unit_id"],
            }
        except Exception as exc:
            if is_tx_conflict(exc) and idx < len(_CONFLICT_BACKOFF_S):
                time.sleep(_CONFLICT_BACKOFF_S[idx])
                continue
            if is_tx_canceled(exc):
                reasons = cancellation_reasons(exc)
                if reasons:
                    unit_reason = reasons[0].get("Code")
                    if unit_reason == "ConditionalCheckFailed":
                        return {
                            "request_id": req_id,
                            "hospital_id": hosp_id,
                            "outcome": "CONFLICT_409",
                            "http_status": 409,
                            "latency_ms": max(1, int(round((time.perf_counter() - t0) * 1000))),
                            "conflict_reason": "ConditionalCheckFailed",
                        }
                    if unit_reason == "TransactionConflict" and idx < len(_CONFLICT_BACKOFF_S):
                        time.sleep(_CONFLICT_BACKOFF_S[idx])
                        continue
                    raise
                # Missing CancellationReasons: strongly verify winner and retry once unchanged.
                fresh = get(units_table(), {"unit_id": target["unit_id"]})
                if fresh and fresh.get("locked_by_request_id") and fresh.get("locked_by_request_id") != req_id:
                    if idx < 1:
                        continue
                    return {
                        "request_id": req_id,
                        "hospital_id": hosp_id,
                        "outcome": "CONFLICT_409",
                        "http_status": 409,
                        "latency_ms": max(1, int(round((time.perf_counter() - t0) * 1000))),
                        "conflict_reason": "ConditionalCheckFailed",
                    }
                raise
            raise

    raise RuntimeError(f"Exhausted retries for {req_id}")


def race_demo(body: dict) -> dict:
    requested_unit = body.get("unit_id", RACE_TARGET_UNIT_ID)
    if requested_unit != RACE_TARGET_UNIT_ID:
        raise ApiError(400, "INVALID_UNIT", f"Race demo supports only {RACE_TARGET_UNIT_ID}")

    seed_key = _require_seed_key()
    now = int(time.time())
    target = get(units_table(), {"unit_id": RACE_TARGET_UNIT_ID})
    fallback = get(units_table(), {"unit_id": RACE_FALLBACK_UNIT_ID})
    if target is None or fallback is None:
        raise ApiError(404, "UNIT_NOT_FOUND", "Race demo units missing; run Reset Demo")
    if target["status"] != "AVAILABLE" or fallback["status"] not in ("AVAILABLE", "AT_RISK"):
        raise ApiError(409, "RACE_ALREADY_RAN", "Race target or fallback unavailable; run Reset Demo")

    ts = utc_iso_ms(now)
    req_a = {
        "request_id": "REQ-RACE-A",
        "hospital_id": "BANK-B",
        "patient_label": "Hospital Race A (O- Trauma)",
        "component_type": "PRBC",
        "blood_group": "O-",
        "priority": "URGENT",
        "status": "OPEN",
        "assigned_unit_id": None,
        "previous_unit_id": None,
        "attempt_count": 0,
        "created_at": ts,
        "updated_at": ts,
    }
    req_b = {
        "request_id": "REQ-RACE-B",
        "hospital_id": "BANK-C",
        "patient_label": "Hospital Race B (O- Trauma)",
        "component_type": "PRBC",
        "blood_group": "O-",
        "priority": "URGENT",
        "status": "OPEN",
        "assigned_unit_id": None,
        "previous_unit_id": None,
        "attempt_count": 0,
        "created_at": ts,
        "updated_at": ts,
    }

    try:
        transact([
            {
                "Put": {
                    "TableName": requests_table(),
                    "Item": marshal_item(req_a),
                    "ConditionExpression": "attribute_not_exists(request_id)",
                }
            },
            {
                "Put": {
                    "TableName": requests_table(),
                    "Item": marshal_item(req_b),
                    "ConditionExpression": "attribute_not_exists(request_id)",
                }
            },
            seed_fence(seed_key),
        ])
    except Exception as exc:
        if is_tx_canceled(exc) or is_cond_failed(exc):
            raise ApiError(409, "RACE_ALREADY_RAN", "Race requests already exist; run Reset Demo") from exc
        raise

    # Ensure shared low-level clients exist before spawning contenders.
    clients()
    target_version_before = int(target["version"])
    barrier = threading.Barrier(2, timeout=5.0)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        fut_a = pool.submit(_race_contender, target, req_a, target_version_before, seed_key, barrier, now)
        fut_b = pool.submit(_race_contender, target, req_b, target_version_before, seed_key, barrier, now)
        attempts = [fut_a.result(), fut_b.result()]

    winners = [a for a in attempts if a["outcome"] == "LOCKED"]
    losers = [a for a in attempts if a["outcome"] == "CONFLICT_409"]
    if len(winners) != 1 or len(losers) != 1:
        raise ApiError(502, "RACE_PARTIAL_FAILURE", "Unexpected race outcome; run Reset Demo")

    winner = winners[0]
    loser = losers[0]
    loser_req = req_a if loser["request_id"] == "REQ-RACE-A" else req_b

    fresh_fb = get(units_table(), {"unit_id": RACE_FALLBACK_UNIT_ID})
    if fresh_fb is None:
        raise ApiError(502, "FALLBACK_MISSING", "Race fallback unit disappeared; run Reset Demo")

    lock_unit_atomic(
        RACE_FALLBACK_UNIT_ID,
        loser_req["request_id"],
        loser_req["hospital_id"],
        expected_version=int(fresh_fb["version"]),
        unit=fresh_fb,
        request=loser_req,
        seed_key=seed_key,
        mode="fallback",
        conflict_reason=loser.get("conflict_reason", "ConditionalCheckFailed"),
        now_epoch=now,
    )
    loser["fallback_unit_id"] = RACE_FALLBACK_UNIT_ID
    attempts.sort(key=lambda a: a["request_id"])

    return {
        "target_unit_id": RACE_TARGET_UNIT_ID,
        "target_version_before": target_version_before,
        "attempts": attempts,
        "winner_hospital": winner["hospital_id"],
        "loser_hospital": loser["hospital_id"],
        "fallback_unit_id": RACE_FALLBACK_UNIT_ID,
    }


# ---------------------------------------------------------------------------
# Route 5: POST /api/transfers/start
# ---------------------------------------------------------------------------


def _rollback_start(unit_snap: dict, req_snap: dict, dispatched_ver: int, exec_arn: str, seed_key: dict) -> None:
    try:
        restore_unit = {
            "status": "LOCKED",
            "origin_bank_id": unit_snap.get("origin_bank_id"),
            "destination_bank_id": unit_snap.get("destination_bank_id"),
            "original_destination_bank_id": unit_snap.get("original_destination_bank_id"),
            "eta_total_min": unit_snap["eta_total_min"],
            "eta_remaining_min": unit_snap["eta_remaining_min"],
            "elapsed_min": unit_snap["elapsed_min"],
            "tick_count": unit_snap["tick_count"],
            "box_temp_c": unit_snap["box_temp_c"],
            "ambient_temp_c": unit_snap["ambient_temp_c"],
            "tau_min": unit_snap["tau_min"],
            "holdover_remaining_min": unit_snap["holdover_remaining_min"],
            "temp_history": unit_snap.get("temp_history", []),
            "chaos_flags": unit_snap.get("chaos_flags", []),
            "breach_reason": unit_snap.get("breach_reason"),
            "backup_unit_id": unit_snap.get("backup_unit_id"),
            "seal_code": unit_snap.get("seal_code"),
            "seal_status": unit_snap["seal_status"],
            "execution_arn": unit_snap.get("execution_arn"),
            "lock_expires_at_epoch": unit_snap.get("lock_expires_at_epoch"),
            "chaos_pending": False,
            "dispatch_epoch": None,
            "last_decision": None,
        }
        unit_op = build_unit_update_op(
            unit_snap,
            restore_unit,
            unit_snap["last_event_hash"],
            expected_status="IN_TRANSIT",
            expected_version=dispatched_ver,
            expected_arn=exec_arn,
            extra_cond="size(temp_history) = :zero_len",
            extra_values={":zero_len": {"N": "0"}},
        )
        req_op = {
            "Update": {
                "TableName": requests_table(),
                "Key": marshal_item({"request_id": req_snap["request_id"]}),
                "UpdateExpression": "SET #st = :orig_st, updated_at = :ts",
                "ConditionExpression": "#st = :in_transit AND assigned_unit_id = :uid",
                "ExpressionAttributeNames": {"#st": "status"},
                "ExpressionAttributeValues": {
                    ":orig_st": marshal_value(req_snap["status"]),
                    ":in_transit": marshal_value("IN_TRANSIT"),
                    ":uid": marshal_value(unit_snap["unit_id"]),
                    ":ts": marshal_value(utc_iso_ms()),
                },
            }
        }
        transact([unit_op, req_op, seed_fence(seed_key)])
    except Exception:
        logger.exception("Guarded rollback after start_execution rejection failed for %s", unit_snap["unit_id"])


def start(body: dict) -> dict:
    unit_id = _require_str(body, "unit_id")
    raw_seal = body.get("seal_code")
    if isinstance(raw_seal, str) and _SEAL_RE.match(raw_seal.strip()):
        seal_code = raw_seal.strip()
    else:
        seal_code = f"SEAL-{random.randint(1000, 9999)}"

    seed_key = _require_seed_key()
    now = int(time.time())
    unit = get(units_table(), {"unit_id": unit_id})
    if unit is None:
        raise ApiError(404, "UNIT_NOT_FOUND", f"Unit {unit_id} not found")
    if unit["status"] != "LOCKED":
        raise ApiError(409, "INVALID_UNIT_STATE", f"Unit {unit_id} must be LOCKED to start transfer")

    req_id = unit.get("locked_by_request_id")
    hosp_id = unit.get("locked_by_hospital_id")
    lease_exp = unit.get("lock_expires_at_epoch")
    if not req_id or not hosp_id:
        raise ApiError(409, "INVALID_LOCK", f"Unit {unit_id} missing lock holder metadata")
    if lease_exp is None or int(lease_exp) < now:
        raise ApiError(409, "LOCK_EXPIRED", f"Reservation lease expired for {unit_id}")

    req = get(requests_table(), {"request_id": req_id})
    if req is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", f"Linked request {req_id} not found")
    if req.get("assigned_unit_id") != unit_id or req.get("hospital_id") != hosp_id or req.get("status") not in ("MATCHED", "REASSIGNED", "BACKUP_LOCKED"):
        raise ApiError(409, "INVALID_REQUEST_STATE", f"Linked request {req_id} does not match lock on {unit_id}")

    origin = unit["bank_id"]
    dest = hosp_id
    eta = route_eta(origin, dest)
    spec = COMPONENT_SPECS[unit["component_type"]]
    floor_sec = spec["min_shelf_on_arrival_hours"] * 3600
    if (int(unit["expires_at_epoch"]) - now) < (eta * 60 + floor_sec):
        raise ApiError(409, "INSUFFICIENT_SHELF_LIFE", f"Unit {unit_id} no longer meets shelf-life floor")

    exec_name = f"rc-{unit_id}-{now}-{uuid.uuid4().hex[:8]}"
    sm_arn = state_machine_arn()
    exec_arn = sm_arn.replace(":stateMachine:", ":execution:", 1) + f":{exec_name}"
    init_holdover = compute_holdover_min(spec["t_init_c"], spec["default_ambient_c"], spec["t_min_c"], spec["t_max_c"], spec["tau_min"])
    ts = utc_iso_ms(now)

    unit_changes = {
        "status": "IN_TRANSIT",
        "origin_bank_id": origin,
        "destination_bank_id": dest,
        "original_destination_bank_id": None,
        "eta_total_min": eta,
        "eta_remaining_min": eta,
        "elapsed_min": 0,
        "tick_count": 0,
        "box_temp_c": spec["t_init_c"],
        "ambient_temp_c": spec["default_ambient_c"],
        "tau_min": spec["tau_min"],
        "holdover_remaining_min": init_holdover,
        "temp_history": [],
        "chaos_flags": [],
        "breach_reason": None,
        "backup_unit_id": None,
        "seal_code": seal_code,
        "seal_status": "INTACT",
        "execution_arn": exec_arn,
        "lock_expires_at_epoch": None,
        "chaos_pending": False,
        "dispatch_epoch": now,
        "last_decision": None,
    }
    unit_op = build_unit_update_op(
        unit,
        unit_changes,
        unit["last_event_hash"],
        extra_cond="locked_by_request_id = :lreq AND locked_by_hospital_id = :lhosp",
        extra_values={":lreq": marshal_value(req_id), ":lhosp": marshal_value(hosp_id)},
        updated_at=ts,
    )
    req_op = {
        "Update": {
            "TableName": requests_table(),
            "Key": marshal_item({"request_id": req_id}),
            "UpdateExpression": "SET #st = :in_transit, updated_at = :ts",
            "ConditionExpression": "#st = :old_st AND assigned_unit_id = :uid AND created_at = :created",
            "ExpressionAttributeNames": {"#st": "status"},
            "ExpressionAttributeValues": {
                ":in_transit": marshal_value("IN_TRANSIT"),
                ":old_st": marshal_value(req["status"]),
                ":uid": marshal_value(unit_id),
                ":created": marshal_value(req["created_at"]),
                ":ts": marshal_value(ts),
            },
        }
    }
    try:
        transact([unit_op, req_op, seed_fence(seed_key)])
    except Exception as exc:
        if is_tx_canceled(exc) or is_cond_failed(exc):
            raise ApiError(409, "START_CONFLICT", f"Unit {unit_id} changed before dispatch") from exc
        raise

    dispatched_ver = int(unit["version"]) + 1
    payload = json.dumps({
        "unit_id": unit_id,
        "execution_name": exec_name,
        "seal_code": seal_code,
        "wait_seconds": TICK_WAIT_SECONDS,
    })
    _, sfn = clients()
    actual_arn = exec_arn
    try:
        resp = sfn.start_execution(stateMachineArn=sm_arn, name=exec_name, input=payload)
        actual_arn = resp.get("executionArn") or exec_arn
    except Exception as exc:
        code = aws_error_code(exc)
        is_ambiguous = code in _TIMEOUT_ERROR_CODES or isinstance(exc, (TimeoutError, ConnectionError))
        if is_ambiguous:
            try:
                resp = sfn.start_execution(stateMachineArn=sm_arn, name=exec_name, input=payload)
                actual_arn = resp.get("executionArn") or exec_arn
            except Exception as retry_exc:
                try:
                    desc = sfn.describe_execution(executionArn=exec_arn)
                    if desc.get("status") not in ("RUNNING", "SUCCEEDED"):
                        raise ApiError(502, "START_UNCERTAIN", f"Execution status uncertain: {desc.get('status')}") from retry_exc
                    actual_arn = desc.get("executionArn") or exec_arn
                except ApiError:
                    raise
                except Exception as desc_exc:
                    raise ApiError(502, "START_UNCERTAIN", "Step Functions start timed out; check AWS Console") from desc_exc
        else:
            _rollback_start(unit, req, dispatched_ver, exec_arn, seed_key)
            raise ApiError(502, "SFN_START_FAILED", "Step Functions rejected execution start") from exc

    return {
        "unit_id": unit_id,
        "execution_arn": actual_arn,
        "execution_console_url": console_url(actual_arn, aws_region()),
        "status": "IN_TRANSIT",
    }


# ---------------------------------------------------------------------------
# Route 6: POST /api/transfers/chaos
# ---------------------------------------------------------------------------


def chaos(body: dict) -> dict:
    unit_id = _require_str(body, "unit_id")
    chaos_type = _require_str(body, "type")
    if chaos_type not in _VALID_CHAOS:
        raise ApiError(400, "INVALID_CHAOS_TYPE", f"Unsupported chaos type: {chaos_type}")

    raw_val = body.get("value")
    seed_key = _require_seed_key()

    for attempt in range(2):
        unit = get(units_table(), {"unit_id": unit_id})
        if unit is None:
            raise ApiError(404, "UNIT_NOT_FOUND", f"Unit {unit_id} not found")
        if unit["status"] != "IN_TRANSIT":
            raise ApiError(400, "INVALID_PHASE", f"Chaos allowed only while IN_TRANSIT (status={unit['status']})")
        last_dec = unit.get("last_decision")
        if last_dec not in (None, "WAIT_AND_CONTINUE"):
            raise ApiError(400, "DECISION_COMMITTED", f"Terminal branch already committed ({last_dec})")

        spec = COMPONENT_SPECS[unit["component_type"]]
        changes: dict[str, Any] = {"chaos_pending": True}
        new_amb = float(unit["ambient_temp_c"])
        new_tau = float(unit["tau_min"])
        severity = "WARN"
        detail_val: float | None = None

        if chaos_type == "FOG_DELAY":
            delay = _parse_optional_number(raw_val, FOG_DELAY_MIN, positive=True)
            detail_val = delay
            changes["eta_remaining_min"] = round(float(unit["eta_remaining_min"]) + delay, 4)
            changes["eta_total_min"] = round(float(unit["eta_total_min"]) + delay, 4)
            msg = f"Fog delay +{delay:.0f}m injected on {unit_id}"
        elif chaos_type == "THERMAL_SPIKE":
            new_amb = spec["spike_ambient_c"] if unit["component_type"] == "PRBC" else spec["cold_ambient_c"]
            detail_val = new_amb
            changes["ambient_temp_c"] = new_amb
            msg = f"Thermal spike ({new_amb:.0f}°C ambient) injected on {unit_id}"
        elif chaos_type == "TEMP_SPIKE":
            new_amb = _parse_optional_number(raw_val, 34.0)
            detail_val = new_amb
            changes["ambient_temp_c"] = new_amb
            msg = f"Temperature spike ({new_amb:.0f}°C ambient) injected on {unit_id}"
        elif chaos_type == "COLD_SNAP":
            new_amb = _parse_optional_number(raw_val, -10.0)
            detail_val = new_amb
            changes["ambient_temp_c"] = new_amb
            msg = f"Cold snap ({new_amb:.0f}°C ambient) injected on {unit_id}"
        else:  # BREAK_SEAL
            new_tau = round(spec["tau_min"] / SEAL_BROKEN_TAU_FACTOR, 2)
            changes["seal_status"] = "BROKEN"
            changes["tau_min"] = new_tau
            severity = "CRITICAL"
            msg = f"Tamper seal BROKEN on {unit_id}; thermal tau dropped to {new_tau:.0f}m"

        new_holdover = compute_holdover_min(unit["box_temp_c"], new_amb, spec["t_min_c"], spec["t_max_c"], new_tau)
        changes["holdover_remaining_min"] = new_holdover
        flags = list(unit.get("chaos_flags") or [])
        flags.append(chaos_type)
        changes["chaos_flags"] = flags

        ev = event_for(
            unit,
            "CHAOS_INJECTED",
            msg,
            actor="demo-operator",
            primitive="API Gateway -> DynamoDB TransactWriteItems",
            severity=severity,
            details={
                "chaos_type": chaos_type,
                "value": detail_val,
                "ambient_temp_c": new_amb,
                "tau_min": new_tau,
                "holdover_remaining_min": new_holdover,
            },
        )
        try:
            commit(
                unit,
                changes,
                ev,
                seed_key=seed_key,
                extra_cond="(attribute_not_exists(last_decision) OR last_decision = :null_dec OR last_decision = :wait_dec)",
                extra_values={
                    ":null_dec": marshal_value(None),
                    ":wait_dec": marshal_value("WAIT_AND_CONTINUE"),
                },
            )
            return {"unit_id": unit_id, "type": chaos_type, "status": "IN_TRANSIT"}
        except Exception as exc:
            if (is_tx_canceled(exc) or is_cond_failed(exc) or is_tx_conflict(exc)) and attempt == 0:
                continue
            raise ApiError(409, "CHAOS_CONFLICT", f"Could not inject chaos on {unit_id}") from exc

    raise ApiError(409, "CHAOS_CONFLICT", f"Could not inject chaos on {unit_id}")


# ---------------------------------------------------------------------------
# Route 7: POST /api/reset
# ---------------------------------------------------------------------------


def _batch_delete_all(ddb: Any, table: str, key_attrs: tuple[str, ...]) -> None:
    items = scan_all(table)
    if not items:
        return
    keys = [{k: item[k] for k in key_attrs} for item in items]
    for i in range(0, len(keys), 25):
        pending: dict[str, list[dict]] = {
            table: [{"DeleteRequest": {"Key": marshal_item(k)}} for k in keys[i : i + 25]]
        }
        for attempt in range(4):
            resp = ddb.batch_write_item(RequestItems=pending)
            unprocessed = resp.get("UnprocessedItems") or {}
            if not unprocessed:
                break
            if attempt == 3:
                raise RuntimeError(f"Unprocessed batch delete items remain in {table}")
            pending = unprocessed
            time.sleep(0.05 * (2**attempt))


def _collect_running_arns(sfn: Any, sm_arn: str) -> set[str]:
    arns: set[str] = set()
    kwargs: dict[str, Any] = {"stateMachineArn": sm_arn, "statusFilter": "RUNNING"}
    while True:
        resp = sfn.list_executions(**kwargs)
        for ex in resp.get("executions", []):
            arn = ex.get("executionArn")
            if arn:
                arns.add(arn)
        token = resp.get("nextToken")
        if not token:
            break
        kwargs["nextToken"] = token

    for unit in scan_all(units_table()):
        arn = unit.get("execution_arn")
        if arn:
            arns.add(arn)
    return arns


def reset() -> dict:
    ddb, sfn = clients()
    sm_arn = state_machine_arn()

    stopped = 0
    for arn in sorted(_collect_running_arns(sfn, sm_arn)):
        try:
            desc = sfn.describe_execution(executionArn=arn)
            if desc.get("status") != "RUNNING":
                continue
        except Exception as exc:
            if aws_error_code(exc) == "ExecutionDoesNotExist":
                continue
            raise
        try:
            sfn.stop_execution(executionArn=arn, cause="Demo reset")
            stopped += 1
        except Exception as exc:
            if aws_error_code(exc) in ("ExecutionDoesNotExist", "ExecutionAlreadyExists"):
                continue
            # Ignore only verified terminal state.
            try:
                desc = sfn.describe_execution(executionArn=arn)
                if desc.get("status") in ("SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"):
                    continue
            except Exception:
                pass
            raise

    if stopped:
        time.sleep(0.5)

    # Invalidate seed marker FIRST so any stale in-flight writes fail ConditionCheck.
    existing_seed = get_seed_key()
    if existing_seed is not None:
        ddb.delete_item(TableName=events_table(), Key=marshal_item(existing_seed))

    _batch_delete_all(ddb, units_table(), ("unit_id",))
    _batch_delete_all(ddb, requests_table(), ("request_id",))
    _batch_delete_all(ddb, events_table(), ("unit_id", "event_sk"))

    now = int(time.time())
    units, requests = seed_rows(now)
    seed_ev = event_for(
        None,
        "SYSTEM_SEEDED",
        f"Seeded {len(units)} units and {len(requests)} open requests (simulated telemetry)",
        actor="demo-operator",
        primitive="DynamoDB TransactWriteItems",
        severity="INFO",
        details={"units_seeded": len(units), "requests_seeded": len(requests)},
        now_epoch=now,
    )

    tx_items: list[dict] = []
    for u in units:
        tx_items.append({"Put": {"TableName": units_table(), "Item": marshal_item(u)}})
    for r in requests:
        tx_items.append({"Put": {"TableName": requests_table(), "Item": marshal_item(r)}})
    tx_items.append({"Put": {"TableName": events_table(), "Item": marshal_item(seed_ev)}})
    transact(tx_items)

    return {
        "status": "RESET_COMPLETE",
        "units_seeded": len(units),
        "requests_seeded": len(requests),
    }


# ---------------------------------------------------------------------------
# HTTP API payload 2.0 dispatcher
# ---------------------------------------------------------------------------


def handler(event: dict, context: object) -> dict:
    try:
        http = (event.get("requestContext") or {}).get("http") or {}
        method = str(http.get("method") or "").upper()
        path = str(event.get("rawPath") or http.get("path") or "")

        if method == "GET" and path == "/api/state":
            return reply(200, state())
        if method == "POST" and path == "/api/sweep":
            _parse_body(event)
            return reply(200, run_sweep(triggered_by="api"))
        if method == "POST" and path == "/api/lock":
            return reply(200, lock(_parse_body(event)))
        if method == "POST" and path == "/api/race-demo":
            return reply(200, race_demo(_parse_body(event)))
        if method == "POST" and path == "/api/transfers/start":
            return reply(200, start(_parse_body(event)))
        if method == "POST" and path == "/api/transfers/chaos":
            return reply(200, chaos(_parse_body(event)))
        if method == "POST" and path == "/api/reset":
            _parse_body(event)
            return reply(200, reset())

        return reply(404, {"error": f"Route not found: {method} {path}", "code": "NOT_FOUND"})
    except ApiError as exc:
        return reply(exc.status_code, exc.to_payload())
    except Exception as exc:
        code = aws_error_code(exc)
        if code:
            logger.error("AWS error on request: %s (%s)", code, exc)
            return reply(502, {"error": f"Upstream AWS error ({code})", "code": "AWS_ERROR"})
        logger.exception("Unhandled error in API handler")
        return reply(500, {"error": "Internal server error", "code": "INTERNAL_ERROR"})
