"""BloodChain domain constants, compatibility matrices, and seed dataset."""

from __future__ import annotations

import math
from datetime import datetime, timezone

BANKS: dict[str, dict] = {
    "BANK-A": {
        "bank_id": "BANK-A",
        "name": "Central Red Cross Bank",
        "short_name": "Red Cross",
        "role": "SURPLUS_HUB",
        "x": 160,
        "y": 120,
    },
    "BANK-B": {
        "bank_id": "BANK-B",
        "name": "Apex Trauma Centre",
        "short_name": "Apex Trauma",
        "role": "DEMAND_HOSPITAL",
        "x": 820,
        "y": 130,
    },
    "BANK-C": {
        "bank_id": "BANK-C",
        "name": "Safdarjung Thalassemia Care",
        "short_name": "Thal. Care",
        "role": "THALASSEMIA_CLINIC",
        "x": 780,
        "y": 350,
    },
    "BANK-D": {
        "bank_id": "BANK-D",
        "name": "Metro Blood Hub (Salvage/Backup)",
        "short_name": "Metro Hub",
        "role": "BACKUP_HUB",
        "x": 470,
        "y": 245,
    },
}

ROUTE_PAIRS: tuple[tuple[str, str, int, int], ...] = (
    ("BANK-A", "BANK-B", 18, 32),
    ("BANK-A", "BANK-C", 22, 38),
    ("BANK-A", "BANK-D", 11, 20),
    ("BANK-D", "BANK-B", 9, 14),
    ("BANK-D", "BANK-C", 9, 14),
    ("BANK-B", "BANK-C", 12, 20),
)

ROUTE_KM: dict[tuple[str, str], int] = {}
ROUTE_ETA_MIN: dict[tuple[str, str], int] = {}
for _a, _b, _km, _eta in ROUTE_PAIRS:
    ROUTE_KM[(_a, _b)] = _km
    ROUTE_KM[(_b, _a)] = _km
    ROUTE_ETA_MIN[(_a, _b)] = _eta
    ROUTE_ETA_MIN[(_b, _a)] = _eta

SALVAGE_ETA_MIN = 14

COMPONENT_SPECS: dict[str, dict] = {
    "PRBC": {
        "label": "PRBC (35d)",
        "t_min_c": 2.0,
        "t_max_c": 6.0,
        "t_init_c": 4.0,
        "default_ambient_c": 22.0,
        "spike_ambient_c": 34.0,
        "cold_ambient_c": -10.0,
        "tau_min": 600.0,
        "at_risk_hours": 36.0,
        "min_shelf_on_arrival_hours": 4.0,
    },
    "PLATELET": {
        "label": "Platelet (5d)",
        "t_min_c": 20.0,
        "t_max_c": 24.0,
        "t_init_c": 22.0,
        "default_ambient_c": 4.0,
        "spike_ambient_c": 34.0,
        "cold_ambient_c": -10.0,
        "tau_min": 600.0,
        "at_risk_hours": 12.0,
        "min_shelf_on_arrival_hours": 2.0,
    },
}

SAFETY_BUFFER_MIN = 10.0
TICK_SIM_MIN = 10.0
TICK_WAIT_SECONDS = 5
MAX_TRANSIT_TICKS = 20
LOCK_LEASE_SECONDS = 900
SEAL_BROKEN_TAU_FACTOR = 3.0
FOG_DELAY_MIN = 75.0

# Donor blood group -> compatible recipient blood groups (RBC standard)
PRBC_COMPAT: dict[str, list[str]] = {
    "O-": ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"],
    "O+": ["O+", "A+", "B+", "AB+"],
    "A-": ["A-", "A+", "AB-", "AB+"],
    "A+": ["A+", "AB+"],
    "B-": ["B-", "B+", "AB-", "AB+"],
    "B+": ["B+", "AB+"],
    "AB-": ["AB-", "AB+"],
    "AB+": ["AB+"],
}

# Platelets: ABO plasma compatibility (identical strongly preferred via match score +20)
PLATELET_COMPAT: dict[str, list[str]] = {
    "AB-": ["AB-", "AB+", "A-", "A+", "B-", "B+", "O-", "O+"],
    "AB+": ["AB+", "A+", "B+", "O+", "AB-", "A-", "B-", "O-"],
    "A-": ["A-", "A+", "O-", "O+"],
    "A+": ["A+", "O+", "A-", "O-"],
    "B-": ["B-", "B+", "O-", "O+"],
    "B+": ["B+", "O+", "B-", "O-"],
    "O-": ["O-", "O+"],
    "O+": ["O+", "O-"],
}

RACE_TARGET_UNIT_ID = "UNIT-PRBC-102"
RACE_FALLBACK_UNIT_ID = "UNIT-PRBC-103"
RESERVED_RACE_UNITS = frozenset({RACE_TARGET_UNIT_ID, RACE_FALLBACK_UNIT_ID})
RACE_REQUEST_IDS = frozenset({"REQ-RACE-A", "REQ-RACE-B"})
PRIORITY_RANK: dict[str, int] = {"URGENT": 0, "HIGH": 1, "NORMAL": 2}

SEED_UNITS: tuple[dict, ...] = (
    {"unit_id": "UNIT-PRBC-101", "bank_id": "BANK-A", "component_type": "PRBC", "blood_group": "O+", "expires_in_hours": 22.0, "status": "AT_RISK", "is_demo_hero": True},
    {"unit_id": "UNIT-PLT-201", "bank_id": "BANK-A", "component_type": "PLATELET", "blood_group": "O+", "expires_in_hours": 7.5, "status": "AT_RISK", "is_demo_hero": True},
    {"unit_id": "UNIT-PRBC-102", "bank_id": "BANK-A", "component_type": "PRBC", "blood_group": "O-", "expires_in_hours": 18.0, "status": "AVAILABLE", "is_demo_hero": True},
    {"unit_id": "UNIT-PRBC-103", "bank_id": "BANK-D", "component_type": "PRBC", "blood_group": "O-", "expires_in_hours": 210.0, "status": "AVAILABLE", "is_demo_hero": False},
    {"unit_id": "UNIT-PRBC-104", "bank_id": "BANK-D", "component_type": "PRBC", "blood_group": "A+", "expires_in_hours": 168.0, "status": "AVAILABLE", "is_demo_hero": False},
    {"unit_id": "UNIT-PRBC-105", "bank_id": "BANK-D", "component_type": "PRBC", "blood_group": "O+", "expires_in_hours": 240.0, "status": "AVAILABLE", "is_demo_hero": False},
    {"unit_id": "UNIT-PLT-202", "bank_id": "BANK-B", "component_type": "PLATELET", "blood_group": "B+", "expires_in_hours": 42.0, "status": "AVAILABLE", "is_demo_hero": False},
    {"unit_id": "UNIT-PRBC-106", "bank_id": "BANK-D", "component_type": "PRBC", "blood_group": "A-", "expires_in_hours": 9.0, "status": "AT_RISK", "is_demo_hero": False},
)

SEED_REQUESTS: tuple[dict, ...] = (
    {"request_id": "REQ-THAL-01", "hospital_id": "BANK-C", "patient_label": "Thalassemia Daycare #14 (Child)", "component_type": "PRBC", "blood_group": "O+", "priority": "URGENT"},
    {"request_id": "REQ-THAL-02", "hospital_id": "BANK-C", "patient_label": "Thalassemia Platelet #07", "component_type": "PLATELET", "blood_group": "O+", "priority": "HIGH"},
    {"request_id": "REQ-TRAUMA-01", "hospital_id": "BANK-B", "patient_label": "Emergency Trauma Standby #03", "component_type": "PRBC", "blood_group": "A-", "priority": "HIGH"},
)

INTERNAL_UNIT_FIELDS = frozenset({"chaos_pending", "dispatch_epoch", "last_decision"})


def utc_iso_ms(now_epoch: float | None = None) -> str:
    dt = (
        datetime.fromtimestamp(now_epoch, tz=timezone.utc)
        if now_epoch is not None
        else datetime.now(timezone.utc)
    )
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _initial_holdover(spec: dict) -> float:
    t_cur = spec["t_init_c"]
    t_amb = spec["default_ambient_c"]
    t_min = spec["t_min_c"]
    t_max = spec["t_max_c"]
    tau = spec["tau_min"]
    if t_amb > t_max:
        return round(-tau * math.log((t_amb - t_max) / (t_amb - t_cur)), 2)
    if t_amb < t_min:
        return round(-tau * math.log((t_min - t_amb) / (t_cur - t_amb)), 2)
    return 999.0


def seed_rows(now_epoch: int) -> tuple[list[dict], list[dict]]:
    ts = utc_iso_ms(now_epoch)
    units: list[dict] = []
    for tpl in SEED_UNITS:
        comp = tpl["component_type"]
        spec = COMPONENT_SPECS[comp]
        units.append({
            "unit_id": tpl["unit_id"],
            "bank_id": tpl["bank_id"],
            "component_type": comp,
            "blood_group": tpl["blood_group"],
            "volume_ml": 350 if comp == "PRBC" else 200,
            "expires_at_epoch": int(now_epoch + round(tpl["expires_in_hours"] * 3600)),
            "status": tpl["status"],
            "version": 1,
            "locked_by_request_id": None,
            "locked_by_hospital_id": None,
            "lock_expires_at_epoch": None,
            "origin_bank_id": None,
            "destination_bank_id": None,
            "original_destination_bank_id": None,
            "seal_code": None,
            "seal_status": "NONE",
            "execution_arn": None,
            "box_temp_c": spec["t_init_c"],
            "ambient_temp_c": spec["default_ambient_c"],
            "tau_min": spec["tau_min"],
            "holdover_remaining_min": _initial_holdover(spec),
            "eta_total_min": 0,
            "eta_remaining_min": 0,
            "elapsed_min": 0,
            "tick_count": 0,
            "temp_history": [],
            "chaos_flags": [],
            "breach_reason": None,
            "backup_unit_id": None,
            "last_event_hash": "GENESIS",
            "is_demo_hero": tpl["is_demo_hero"],
            "updated_at": ts,
        })

    requests: list[dict] = []
    for tpl in SEED_REQUESTS:
        requests.append({
            "request_id": tpl["request_id"],
            "hospital_id": tpl["hospital_id"],
            "patient_label": tpl["patient_label"],
            "component_type": tpl["component_type"],
            "blood_group": tpl["blood_group"],
            "priority": tpl["priority"],
            "status": "OPEN",
            "assigned_unit_id": None,
            "previous_unit_id": None,
            "attempt_count": 0,
            "created_at": ts,
            "updated_at": ts,
        })

    return units, requests
