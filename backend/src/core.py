"""BloodChain physics, clinical matching, hashing, and DynamoDB helpers."""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
import uuid
from decimal import Decimal
from typing import Any

from constants import (
    BANKS,
    COMPONENT_SPECS,
    LOCK_LEASE_SECONDS,
    MAX_TRANSIT_TICKS,
    PLATELET_COMPAT,
    PRBC_COMPAT,
    RACE_FALLBACK_UNIT_ID,
    RACE_TARGET_UNIT_ID,
    RESERVED_RACE_UNITS,
    ROUTE_ETA_MIN,
    SAFETY_BUFFER_MIN,
    SALVAGE_ETA_MIN,
    utc_iso_ms,
)

RESERVED_ALIASES: dict[str, str] = {
    "status": "#st",
    "version": "#ver",
    "action": "#act",
    "type": "#typ",
    "state": "#state_val",
    "timestamp": "#ts",
    "ttl": "#ttl_val",
}

_CLIENT_LOCK = threading.Lock()
_CLIENTS: tuple[Any, Any] | None = None
_SER: Any = None
_DESER: Any = None


def units_table() -> str:
    return os.environ["UNITS_TABLE"]


def requests_table() -> str:
    return os.environ["REQUESTS_TABLE"]


def events_table() -> str:
    return os.environ["EVENTS_TABLE"]


def state_machine_arn() -> str:
    return os.environ["STATE_MACHINE_ARN"]


def aws_region() -> str:
    return os.environ.get("AWS_REGION_NAME") or os.environ.get("AWS_REGION") or "ap-south-1"


# ---------------------------------------------------------------------------
# Thermal physics
# ---------------------------------------------------------------------------


def advance_box_temp(t_cur: float | Decimal, t_amb: float | Decimal, dt_min: float | Decimal, tau_min: float | Decimal) -> float:
    cur = float(t_cur)
    amb = float(t_amb)
    dt = float(dt_min)
    tau = float(tau_min)
    return amb + (cur - amb) * math.exp(-dt / tau)


def compute_holdover_min(
    t_cur: float | Decimal,
    t_amb: float | Decimal,
    t_min: float | Decimal,
    t_max: float | Decimal,
    tau_min: float | Decimal,
) -> float:
    cur = float(t_cur)
    amb = float(t_amb)
    lo = float(t_min)
    hi = float(t_max)
    tau = float(tau_min)
    if cur < lo or cur > hi:
        return 0.0
    if amb > hi:
        return round(-tau * math.log((amb - hi) / (amb - cur)), 2)
    if amb < lo:
        return round(-tau * math.log((lo - amb) / (cur - amb)), 2)
    return 999.0


# ---------------------------------------------------------------------------
# Clinical compatibility, matching, and SLA decision
# ---------------------------------------------------------------------------


def route_eta(origin: str, dest: str) -> int:
    if origin == dest:
        return 0
    return ROUTE_ETA_MIN[(origin, dest)]


def compatible(component: str, donor: str, recipient: str) -> bool:
    matrix = PRBC_COMPAT if component == "PRBC" else PLATELET_COMPAT
    return recipient in matrix.get(donor, ())


def find_compatible_unit(
    units: list[dict],
    request: dict,
    now: int,
    *,
    mode: str = "sweep",
    failed: dict | None = None,
) -> dict | None:
    comp = request["component_type"]
    spec = COMPONENT_SPECS[comp]
    req_bg = request["blood_group"]
    hosp = request["hospital_id"]
    floor_sec = spec["min_shelf_on_arrival_hours"] * 3600
    failed_id = failed["unit_id"] if failed else None
    failed_origin = failed.get("origin_bank_id") or failed.get("bank_id") if failed else None

    candidates: list[tuple[tuple, dict]] = []
    for unit in units:
        uid = unit["unit_id"]
        status = unit["status"]
        if status not in ("AVAILABLE", "AT_RISK"):
            continue
        if mode == "race_fallback":
            if uid != RACE_FALLBACK_UNIT_ID:
                continue
        elif uid in RESERVED_RACE_UNITS:
            continue
        if failed_id and uid == failed_id:
            continue
        if unit["component_type"] != comp:
            continue
        if mode == "backup" and comp == "PLATELET":
            if unit["blood_group"] != req_bg:
                continue
        elif not compatible(comp, unit["blood_group"], req_bg):
            continue
        if unit["bank_id"] == hosp:
            continue

        eta_min = route_eta(unit["bank_id"], hosp)
        rem_sec = int(unit["expires_at_epoch"]) - int(now)
        if rem_sec < (eta_min * 60 + floor_sec):
            continue

        if mode == "backup":
            diff_origin_rank = 0 if (failed_origin and unit["bank_id"] != failed_origin) else 1
            status_rank = 0 if status == "AVAILABLE" else 1
            sort_key: tuple = (diff_origin_rank, status_rank, -int(unit["expires_at_epoch"]), eta_min, uid)
        else:
            status_rank = 0 if status == "AT_RISK" else 1
            exact_bonus = 20 if unit["blood_group"] == req_bg else 0
            sort_key = (status_rank, int(unit["expires_at_epoch"]), -exact_bonus, eta_min, uid)
        candidates.append((sort_key, unit))

    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


def find_salvage_hub(unit: dict, expiry_min: float) -> tuple[str, int] | None:
    origin = unit.get("origin_bank_id") or unit["bank_id"]
    dest = unit.get("destination_bank_id")
    holdover = float(unit["holdover_remaining_min"])

    reachable: list[tuple[int, str]] = []
    for cand in BANKS:
        if cand == origin or cand == dest:
            continue
        if origin == "BANK-A" and dest in ("BANK-B", "BANK-C") and cand == "BANK-D":
            eta = SALVAGE_ETA_MIN
        elif dest and (dest, cand) in ROUTE_ETA_MIN:
            eta = ROUTE_ETA_MIN[(dest, cand)]
        elif (origin, cand) in ROUTE_ETA_MIN:
            eta = ROUTE_ETA_MIN[(origin, cand)]
        else:
            continue
        if eta + SAFETY_BUFFER_MIN <= holdover and eta <= float(expiry_min):
            reachable.append((eta, cand))

    if not reachable:
        return None
    reachable.sort()
    eta, bank_id = reachable[0]
    return (bank_id, eta)


def decide_sla(unit: dict, expiry_min: float) -> dict:
    spec = COMPONENT_SPECS[unit["component_type"]]
    temp = float(unit["box_temp_c"])
    holdover = float(unit["holdover_remaining_min"])
    eta_rem = float(unit["eta_remaining_min"])
    tick_count = int(unit["tick_count"])

    if unit.get("seal_status") == "BROKEN":
        return {"decision": "QUARANTINE", "breach_reason": "SEAL_BROKEN", "salvage_bank_id": None, "salvage_eta_min": None}
    if temp < spec["t_min_c"] or temp > spec["t_max_c"]:
        return {"decision": "QUARANTINE", "breach_reason": "THERMAL_OUT_OF_BAND", "salvage_bank_id": None, "salvage_eta_min": None}
    if holdover < (eta_rem + SAFETY_BUFFER_MIN) or float(expiry_min) < eta_rem:
        reason = "HOLDOVER_BELOW_ETA" if holdover < (eta_rem + SAFETY_BUFFER_MIN) else "EXPIRY_EXCEEDED"
        hub = find_salvage_hub(unit, expiry_min)
        if hub:
            return {"decision": "SALVAGE_DIVERT", "breach_reason": reason, "salvage_bank_id": hub[0], "salvage_eta_min": hub[1]}
        return {"decision": "QUARANTINE", "breach_reason": "NO_REACHABLE_SALVAGE_HUB", "salvage_bank_id": None, "salvage_eta_min": None}
    if eta_rem <= 0.0:
        return {"decision": "DELIVER", "breach_reason": None, "salvage_bank_id": None, "salvage_eta_min": None}
    if tick_count >= MAX_TRANSIT_TICKS:
        return {"decision": "QUARANTINE", "breach_reason": "MAX_TRANSIT_TICKS_EXCEEDED", "salvage_bank_id": None, "salvage_eta_min": None}
    return {"decision": "WAIT_AND_CONTINUE", "breach_reason": None, "salvage_bank_id": None, "salvage_eta_min": None}


# ---------------------------------------------------------------------------
# Numeric normalization, JSON serialization, and SHA-256 hash chain
# ---------------------------------------------------------------------------


def to_dec(v: int | float | Decimal) -> Decimal:
    if isinstance(v, bool):
        raise TypeError("Boolean is not a numeric Decimal value")
    if isinstance(v, Decimal):
        if not v.is_finite():
            raise ValueError("Non-finite Decimal value")
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError("Non-finite float value")
        return Decimal(str(round(v, 4)))
    raise TypeError(f"Unsupported numeric type: {type(v).__name__}")


def normalize(v: Any) -> Any:
    if isinstance(v, bool):
        return v
    if v is None or isinstance(v, (str, int)):
        return v
    if isinstance(v, Decimal):
        if not v.is_finite():
            raise ValueError("Non-finite Decimal value")
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError("Non-finite float value")
        return int(v) if v.is_integer() else v
    if isinstance(v, (list, tuple)):
        return [normalize(x) for x in v]
    if isinstance(v, dict):
        return {k: normalize(val) for k, val in v.items()}
    raise TypeError(f"Unsupported value type: {type(v).__name__}")


def _to_ddb_value(v: Any) -> Any:
    if isinstance(v, bool) or v is None or isinstance(v, (str, int)):
        return v
    if isinstance(v, (float, Decimal)):
        return to_dec(v)
    if isinstance(v, (list, tuple)):
        return [_to_ddb_value(x) for x in v]
    if isinstance(v, dict):
        return {k: _to_ddb_value(val) for k, val in v.items()}
    raise TypeError(f"Unsupported DynamoDB value type: {type(v).__name__}")


def json_default(obj: Any) -> int | float:
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            raise ValueError("Non-finite Decimal value")
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def event_hash(event: dict) -> str:
    payload = normalize({k: v for k, v in event.items() if k != "event_hash"})
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Lazy AWS clients and low-level DynamoDB helpers
# ---------------------------------------------------------------------------


def clients() -> tuple[Any, Any]:
    global _CLIENTS
    if _CLIENTS is not None:
        return _CLIENTS
    with _CLIENT_LOCK:
        if _CLIENTS is None:
            import boto3  # lazy runtime import

            region = aws_region()
            _CLIENTS = (
                boto3.client("dynamodb", region_name=region),
                boto3.client("stepfunctions", region_name=region),
            )
    return _CLIENTS


def _serializers() -> tuple[Any, Any]:
    global _SER, _DESER
    if _SER is None or _DESER is None:
        with _CLIENT_LOCK:
            if _SER is None or _DESER is None:
                from boto3.dynamodb.types import TypeDeserializer, TypeSerializer  # lazy runtime import

                _SER = TypeSerializer()
                _DESER = TypeDeserializer()
    return _SER, _DESER


def marshal_value(v: Any) -> dict:
    ser, _ = _serializers()
    return ser.serialize(_to_ddb_value(v))


def marshal_item(item: dict) -> dict:
    ser, _ = _serializers()
    return {k: ser.serialize(_to_ddb_value(v)) for k, v in item.items()}


def unmarshal_item(item: dict) -> dict:
    _, deser = _serializers()
    return {k: normalize(deser.deserialize(v)) for k, v in item.items()}


def get(table: str, key: dict) -> dict | None:
    ddb, _ = clients()
    resp = ddb.get_item(TableName=table, Key=marshal_item(key), ConsistentRead=True)
    raw = resp.get("Item")
    return unmarshal_item(raw) if raw else None


def scan_all(table: str) -> list[dict]:
    ddb, _ = clients()
    items: list[dict] = []
    kwargs: dict[str, Any] = {"TableName": table, "ConsistentRead": True}
    while True:
        resp = ddb.scan(**kwargs)
        items.extend(unmarshal_item(it) for it in resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            return items
        kwargs["ExclusiveStartKey"] = last_key


def query_feed(limit: int = 60) -> list[dict]:
    ddb, _ = clients()
    resp = ddb.query(
        TableName=events_table(),
        IndexName="feed-index",
        KeyConditionExpression="feed_pk = :global",
        ExpressionAttributeValues={":global": {"S": "GLOBAL"}},
        ScanIndexForward=False,
        Limit=limit,
    )
    return [unmarshal_item(it) for it in resp.get("Items", [])]


def get_seed_key() -> dict | None:
    ddb, _ = clients()
    kwargs: dict[str, Any] = {
        "TableName": events_table(),
        "KeyConditionExpression": "unit_id = :sys",
        "ExpressionAttributeValues": {":sys": {"S": "SYSTEM"}},
        "ConsistentRead": True,
        "ScanIndexForward": False,
    }
    while True:
        resp = ddb.query(**kwargs)
        for raw in resp.get("Items", []):
            item = unmarshal_item(raw)
            if item.get("action") == "SYSTEM_SEEDED":
                return {"unit_id": "SYSTEM", "event_sk": item["event_sk"]}
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            return None
        kwargs["ExclusiveStartKey"] = last_key


def seed_fence(seed_key: dict) -> dict:
    return {
        "ConditionCheck": {
            "TableName": events_table(),
            "Key": marshal_item({"unit_id": seed_key["unit_id"], "event_sk": seed_key["event_sk"]}),
            "ConditionExpression": "attribute_exists(event_sk)",
        }
    }


def transact(items: list[dict]) -> None:
    ddb, _ = clients()
    ddb.transact_write_items(TransactItems=items)


# ---------------------------------------------------------------------------
# AWS error inspection (avoids importing botocore at module load)
# ---------------------------------------------------------------------------


def aws_error_code(exc: Exception) -> str | None:
    resp = getattr(exc, "response", None)
    if isinstance(resp, dict):
        return resp.get("Error", {}).get("Code")
    return None


def cancellation_reasons(exc: Exception) -> list[dict]:
    resp = getattr(exc, "response", None)
    if isinstance(resp, dict):
        reasons = resp.get("CancellationReasons")
        if isinstance(reasons, list):
            return reasons
    return []


def is_tx_canceled(exc: Exception) -> bool:
    return aws_error_code(exc) == "TransactionCanceledException"


def is_tx_conflict(exc: Exception) -> bool:
    if aws_error_code(exc) == "TransactionConflictException":
        return True
    return any(r.get("Code") == "TransactionConflict" for r in cancellation_reasons(exc))


def is_cond_failed(exc: Exception) -> bool:
    if aws_error_code(exc) == "ConditionalCheckFailedException":
        return True
    return any(r.get("Code") == "ConditionalCheckFailed" for r in cancellation_reasons(exc))


# ---------------------------------------------------------------------------
# Custody events & atomic conditional commits
# ---------------------------------------------------------------------------


def event_for(
    unit: dict | None,
    action: str,
    message: str,
    *,
    actor: str,
    primitive: str,
    severity: str = "INFO",
    details: dict | None = None,
    execution_arn: str | None = None,
    now_epoch: float | None = None,
) -> dict:
    eid = uuid.uuid4().hex[:12]
    ts = utc_iso_ms(now_epoch)
    unit_id = unit["unit_id"] if unit else "SYSTEM"
    prev_hash = unit["last_event_hash"] if unit else "SYSTEM"
    exec_arn = execution_arn if execution_arn is not None else (unit.get("execution_arn") if unit else None)
    clean_details = normalize(_to_ddb_value(details or {}))
    ev: dict[str, Any] = {
        "unit_id": unit_id,
        "event_sk": f"{ts}#{eid[:6]}",
        "feed_pk": "GLOBAL",
        "event_id": eid,
        "action": action,
        "severity": severity,
        "aws_primitive": primitive,
        "actor": actor,
        "message": message,
        "execution_arn": exec_arn,
        "prev_hash": prev_hash,
        "details": clean_details,
        "created_at": ts,
    }
    ev["event_hash"] = event_hash(ev)
    return ev


def put_event_op(event: dict) -> dict:
    return {
        "Put": {
            "TableName": events_table(),
            "Item": marshal_item(event),
            "ConditionExpression": "attribute_not_exists(unit_id)",
        }
    }


def attr_ref(name: str, names: dict[str, str]) -> str:
    alias = RESERVED_ALIASES.get(name)
    if alias:
        names[alias] = name
        return alias
    return name


def build_unit_update_op(
    unit: dict,
    changes: dict,
    new_hash: str,
    *,
    expected_status: str | None = None,
    expected_version: int | None = None,
    expected_arn: str | None = None,
    extra_cond: str | None = None,
    extra_names: dict[str, str] | None = None,
    extra_values: dict[str, dict] | None = None,
    updated_at: str | None = None,
) -> dict:
    names: dict[str, str] = {}
    values: dict[str, dict] = {}
    set_parts: list[str] = []

    merged = dict(changes)
    merged["updated_at"] = updated_at or utc_iso_ms()
    merged["last_event_hash"] = new_hash
    merged.pop("version", None)

    for idx, (k, val) in enumerate(merged.items()):
        ref = attr_ref(k, names)
        vkey = f":u_{idx}"
        set_parts.append(f"{ref} = {vkey}")
        values[vkey] = marshal_value(val)

    ver_ref = attr_ref("version", names)
    values[":u_one"] = {"N": "1"}
    set_parts.append(f"{ver_ref} = {ver_ref} + :u_one")

    st_ref = attr_ref("status", names)
    old_st = expected_status if expected_status is not None else unit["status"]
    old_ver = expected_version if expected_version is not None else int(unit["version"])
    values[":c_st"] = marshal_value(old_st)
    values[":c_ver"] = marshal_value(int(old_ver))
    values[":c_prev"] = marshal_value(unit["last_event_hash"])
    values[":c_exp"] = marshal_value(int(unit["expires_at_epoch"]))
    cond_parts = [
        f"{st_ref} = :c_st",
        f"{ver_ref} = :c_ver",
        "last_event_hash = :c_prev",
        "expires_at_epoch = :c_exp",
    ]

    if expected_arn is not None:
        values[":c_arn"] = marshal_value(expected_arn)
        cond_parts.append("execution_arn = :c_arn")
    if extra_cond:
        cond_parts.append(extra_cond)
    if extra_names:
        names.update(extra_names)
    if extra_values:
        values.update(extra_values)

    update: dict[str, Any] = {
        "TableName": units_table(),
        "Key": marshal_item({"unit_id": unit["unit_id"]}),
        "UpdateExpression": "SET " + ", ".join(set_parts),
        "ConditionExpression": " AND ".join(cond_parts),
        "ExpressionAttributeValues": values,
    }
    if names:
        update["ExpressionAttributeNames"] = names
    return {"Update": update}


def commit(
    unit: dict,
    changes: dict,
    event: dict,
    *,
    extra: list[dict] | None = None,
    seed_key: dict | None = None,
    expected_status: str | None = None,
    expected_version: int | None = None,
    expected_arn: str | None = None,
    extra_cond: str | None = None,
    extra_names: dict[str, str] | None = None,
    extra_values: dict[str, dict] | None = None,
) -> None:
    ops = [
        build_unit_update_op(
            unit,
            changes,
            event["event_hash"],
            expected_status=expected_status,
            expected_version=expected_version,
            expected_arn=expected_arn,
            extra_cond=extra_cond,
            extra_names=extra_names,
            extra_values=extra_values,
            updated_at=event["created_at"],
        ),
        put_event_op(event),
    ]
    if seed_key is not None:
        ops.append(seed_fence(seed_key))
    if extra:
        ops.extend(extra)
    transact(ops)


def lock_unit_atomic(
    unit_id: str,
    request_id: str,
    hospital_id: str,
    *,
    expected_version: int,
    unit: dict,
    request: dict,
    seed_key: dict,
    mode: str = "normal",
    failed: dict | None = None,
    conflict_reason: str | None = None,
    now_epoch: int | None = None,
) -> dict:
    now = int(time.time()) if now_epoch is None else int(now_epoch)
    comp = request["component_type"]
    spec = COMPONENT_SPECS[comp]
    floor_sec = spec["min_shelf_on_arrival_hours"] * 3600

    if unit["unit_id"] != unit_id:
        raise ValueError("Unit snapshot mismatch")
    if unit["status"] not in ("AVAILABLE", "AT_RISK"):
        raise ValueError(f"Unit {unit_id} is not lockable (status={unit['status']})")
    if unit["component_type"] != comp:
        raise ValueError(f"Component mismatch for {unit_id}")
    if not compatible(comp, unit["blood_group"], request["blood_group"]):
        raise ValueError(f"Incompatible blood group {unit['blood_group']} for {request['blood_group']}")
    if unit["bank_id"] == hospital_id or request["hospital_id"] != hospital_id:
        raise ValueError("Invalid hospital bank pairing")
    if mode == "fallback" and unit_id != RACE_FALLBACK_UNIT_ID:
        raise ValueError(f"Invalid race fallback unit {unit_id}")
    if mode == "normal" and unit_id in RESERVED_RACE_UNITS and request_id not in ("REQ-RACE-A", "REQ-RACE-B"):
        raise ValueError(f"Unit {unit_id} is reserved for race demo")

    eta_min = route_eta(unit["bank_id"], hospital_id)
    if (int(unit["expires_at_epoch"]) - now) < (eta_min * 60 + floor_sec):
        raise ValueError(f"Insufficient shelf life on arrival for {unit_id}")

    if mode == "fallback":
        action = "LOCK_CONFLICT_REASSIGNED"
        primitive = "DynamoDB TransactWriteItems"
        actor = hospital_id
        msg = f"Race conflict on {RACE_TARGET_UNIT_ID}; reassigned {request_id} to {unit_id} at {unit['bank_id']}"
        severity = "WARN"
        details = {
            "request_id": request_id,
            "hospital_id": hospital_id,
            "contended_unit_id": RACE_TARGET_UNIT_ID,
            "conflict_reason": conflict_reason or "ConditionalCheckFailed",
            "expected_version": int(expected_version),
        }
        req_status = "REASSIGNED"
        attempt_inc = 2
        prev_unit_id = RACE_TARGET_UNIT_ID
    else:
        action = "UNIT_LOCKED"
        primitive = "DynamoDB TransactWriteItems"
        actor = "sweeper" if mode == "sweep" else hospital_id
        msg = f"Locked {unit_id} ({unit['blood_group']} {comp}) for {request_id} ({hospital_id})"
        severity = "INFO"
        details = {
            "request_id": request_id,
            "hospital_id": hospital_id,
            "expected_version": int(expected_version),
            "mode": mode,
        }
        req_status = "MATCHED"
        attempt_inc = 1
        prev_unit_id = None

    ev = event_for(unit, action, msg, actor=actor, primitive=primitive, severity=severity, details=details, now_epoch=now)

    req_names = {"#st": "status"}
    req_set = ["assigned_unit_id = :r_uid", "#st = :r_new_st", "attempt_count = attempt_count + :r_inc", "updated_at = :r_ts"]
    req_values: dict[str, dict] = {
        ":r_open": marshal_value("OPEN"),
        ":r_hosp": marshal_value(hospital_id),
        ":r_created": marshal_value(request["created_at"]),
        ":r_uid": marshal_value(unit_id),
        ":r_new_st": marshal_value(req_status),
        ":r_inc": {"N": str(attempt_inc)},
        ":r_ts": marshal_value(ev["created_at"]),
    }
    if prev_unit_id is not None:
        req_set.append("previous_unit_id = :r_prev_uid")
        req_values[":r_prev_uid"] = marshal_value(prev_unit_id)

    req_op = {
        "Update": {
            "TableName": requests_table(),
            "Key": marshal_item({"request_id": request_id}),
            "UpdateExpression": "SET " + ", ".join(req_set),
            "ConditionExpression": "#st = :r_open AND hospital_id = :r_hosp AND created_at = :r_created",
            "ExpressionAttributeNames": req_names,
            "ExpressionAttributeValues": req_values,
        }
    }

    unit_changes = {
        "status": "LOCKED",
        "locked_by_request_id": request_id,
        "locked_by_hospital_id": hospital_id,
        "lock_expires_at_epoch": now + LOCK_LEASE_SECONDS,
    }
    # Unit update stays at index 0 so CancellationReasons[0] identifies unit contention directly.
    commit(
        unit,
        unit_changes,
        ev,
        extra=[req_op],
        seed_key=seed_key,
        expected_version=int(expected_version),
    )
    return {
        "unit_id": unit_id,
        "request_id": request_id,
        "status": "LOCKED",
        "version": int(expected_version) + 1,
    }
