"""Comprehensive pure-stdlib unit tests for BloodChain backend + SAM/ASL contracts."""

from __future__ import annotations

import base64
import copy
import json
import os
import sys
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "backend" / "src"
sys.path.insert(0, str(SRC_DIR))

import api_handler
import constants
import core
import custody_worker
import sweeper_handler

# Independent §5.5 clinical compatibility fixtures (do not import from constants).
EXPECTED_PRBC_COMPAT = {
    "O-": {"O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"},
    "O+": {"O+", "A+", "B+", "AB+"},
    "A-": {"A-", "A+", "AB-", "AB+"},
    "A+": {"A+", "AB+"},
    "B-": {"B-", "B+", "AB-", "AB+"},
    "B+": {"B+", "AB+"},
    "AB-": {"AB-", "AB+"},
    "AB+": {"AB+"},
}
EXPECTED_PLATELET_COMPAT = {
    "AB-": {"AB-", "AB+", "A-", "A+", "B-", "B+", "O-", "O+"},
    "AB+": {"AB+", "A+", "B+", "O+", "AB-", "A-", "B-", "O-"},
    "A-": {"A-", "A+", "O-", "O+"},
    "A+": {"A+", "O+", "A-", "O-"},
    "B-": {"B-", "B+", "O-", "O+"},
    "B+": {"B+", "O+", "B-", "O-"},
    "O-": {"O-", "O+"},
    "O+": {"O+", "O-"},
}
ALL_GROUPS = ("O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+")

EXPECTED_UNIT_KEYS = {
    "unit_id", "bank_id", "last_event_hash", "updated_at", "component_type", "blood_group",
    "volume_ml", "expires_at_epoch", "expires_in_hours", "version", "box_temp_c",
    "ambient_temp_c", "tau_min", "holdover_remaining_min", "eta_total_min",
    "eta_remaining_min", "elapsed_min", "tick_count", "status", "lock_expires_at_epoch",
    "locked_by_request_id", "locked_by_hospital_id", "origin_bank_id", "destination_bank_id",
    "original_destination_bank_id", "seal_code", "execution_arn", "breach_reason",
    "backup_unit_id", "seal_status", "temp_history", "chaos_flags", "is_demo_hero",
}

EXPECTED_REQUEST_KEYS = {
    "request_id", "hospital_id", "patient_label", "created_at", "updated_at",
    "component_type", "blood_group", "priority", "status", "assigned_unit_id",
    "previous_unit_id", "attempt_count",
}

EXPECTED_EVENT_KEYS = {
    "unit_id", "event_sk", "event_id", "aws_primitive", "actor", "message",
    "prev_hash", "event_hash", "created_at", "feed_pk", "action", "severity",
    "execution_arn", "details",
}


class FakeClientError(Exception):
    def __init__(self, code: str, message: str = "", reasons: list[dict] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.response: dict = {"Error": {"Code": code, "Message": message}}
        if reasons is not None:
            self.response["CancellationReasons"] = reasons


class _FakeSer:
    """Pure-stdlib stand-in for boto3.dynamodb.types.TypeSerializer."""

    def serialize(self, value):
        if value is None:
            return {"NULL": True}
        if isinstance(value, bool):
            return {"BOOL": value}
        if isinstance(value, (int, float, Decimal)):
            return {"N": str(value)}
        if isinstance(value, str):
            return {"S": value}
        if isinstance(value, list):
            return {"L": [self.serialize(x) for x in value]}
        if isinstance(value, dict):
            return {"M": {k: self.serialize(v) for k, v in value.items()}}
        raise TypeError(f"Cannot serialize {type(value)}")


class _FakeDeser:
    """Pure-stdlib stand-in for boto3.dynamodb.types.TypeDeserializer."""

    def deserialize(self, av):
        if "NULL" in av:
            return None
        if "BOOL" in av:
            return bool(av["BOOL"])
        if "N" in av:
            return Decimal(av["N"])
        if "S" in av:
            return av["S"]
        if "L" in av:
            return [self.deserialize(x) for x in av["L"]]
        if "M" in av:
            return {k: self.deserialize(v) for k, v in av["M"].items()}
        raise TypeError(f"Cannot deserialize {av}")


def _ddb_to_py(item: dict) -> dict:
    deser = _FakeDeser()
    return {k: core.normalize(deser.deserialize(v)) for k, v in item.items()}


def _py_to_ddb(item: dict) -> dict:
    ser = _FakeSer()
    return {k: ser.serialize(core._to_ddb_value(v)) for k, v in item.items()}


def _eval_condition(item: dict | None, expr: str, names: dict | None, values: dict | None) -> bool:
    """Lightweight evaluator covering all ConditionExpressions emitted by backend/src."""
    if not expr:
        return True
    names = names or {}
    values = values or {}
    deser = _FakeDeser()

    def resolve_name(tok: str) -> str:
        return names.get(tok, tok)

    def resolve_val(tok: str):
        return core.normalize(deser.deserialize(values[tok]))

    def eval_atom(atom: str) -> bool:
        atom = atom.strip()
        if atom.startswith("(") and atom.endswith(")"):
            return any(eval_atom(p) for p in atom[1:-1].split(" OR "))
        if atom.startswith("attribute_not_exists(") and atom.endswith(")"):
            attr = resolve_name(atom[len("attribute_not_exists("):-1].strip())
            return item is None or attr not in item
        if atom.startswith("attribute_exists(") and atom.endswith(")"):
            attr = resolve_name(atom[len("attribute_exists("):-1].strip())
            return item is not None and attr in item
        if atom.startswith("size("):
            lhs, rhs = atom.split("=", 1)
            attr = resolve_name(lhs.strip()[len("size("):-1].strip())
            actual = len(item.get(attr) or []) if item else 0
            return actual == resolve_val(rhs.strip())
        if "=" in atom:
            lhs, rhs = atom.split("=", 1)
            attr = resolve_name(lhs.strip())
            expected = resolve_val(rhs.strip())
            if item is None:
                return False
            if attr not in item:
                return False
            return core.normalize(item[attr]) == expected
        raise AssertionError(f"Unsupported condition atom: {atom}")

    parts = [p.strip() for p in expr.split(" AND ")]
    return all(eval_atom(p) for p in parts)


def _apply_update(item: dict, expr: str, names: dict | None, values: dict | None) -> dict:
    assert expr.startswith("SET "), f"Unexpected UpdateExpression: {expr}"
    names = names or {}
    values = values or {}
    deser = _FakeDeser()
    out = copy.deepcopy(item)
    for clause in expr[4:].split(","):
        lhs, rhs = clause.strip().split("=", 1)
        attr = names.get(lhs.strip(), lhs.strip())
        rhs = rhs.strip()
        if "+" in rhs:
            base, add_tok = [x.strip() for x in rhs.split("+", 1)]
            base_attr = names.get(base, base)
            out[attr] = core.normalize(out.get(base_attr, 0)) + core.normalize(deser.deserialize(values[add_tok]))
        else:
            out[attr] = core.normalize(deser.deserialize(values[rhs]))
    return out


class FakeDDB:
    """Thread-safe in-memory DynamoDB mock supporting TransactWriteItems atomicity."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.tables: dict[str, dict[tuple, dict]] = {
            "units": {},
            "requests": {},
            "events": {},
        }
        self.key_attrs = {
            "units": ("unit_id",),
            "requests": ("request_id",),
            "events": ("unit_id", "event_sk"),
        }
        self.tx_log: list[list[dict]] = []
        self.op_order: list[str] = []
        self.before_transact = None
        self.omit_cancellation_reasons = False

    def _key(self, table: str, item: dict) -> tuple:
        return tuple(item[k] for k in self.key_attrs[table])

    def get_item(self, TableName, Key, ConsistentRead=False):
        with self.lock:
            k = self._key(TableName, _ddb_to_py(Key))
            it = self.tables[TableName].get(k)
            return {"Item": _py_to_ddb(it)} if it is not None else {}

    def scan(self, TableName, ConsistentRead=False, ExclusiveStartKey=None):
        with self.lock:
            return {"Items": [_py_to_ddb(it) for it in self.tables[TableName].values()]}

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, IndexName=None, ConsistentRead=False, ScanIndexForward=True, Limit=None):
        with self.lock:
            items = list(self.tables[TableName].values())
            if IndexName == "feed-index":
                g = _FakeDeser().deserialize(ExpressionAttributeValues[":global"])
                items = [it for it in items if it.get("feed_pk") == g]
                items.sort(key=lambda it: it["event_sk"], reverse=not ScanIndexForward)
            else:
                sys_val = _FakeDeser().deserialize(ExpressionAttributeValues[":sys"])
                items = [it for it in items if it.get("unit_id") == sys_val]
                items.sort(key=lambda it: it["event_sk"], reverse=not ScanIndexForward)
            if Limit is not None:
                items = items[:Limit]
            return {"Items": [_py_to_ddb(it) for it in items]}

    def delete_item(self, TableName, Key):
        with self.lock:
            self.op_order.append(f"delete:{TableName}")
            k = self._key(TableName, _ddb_to_py(Key))
            self.tables[TableName].pop(k, None)
            return {}

    def batch_write_item(self, RequestItems):
        with self.lock:
            for table, reqs in RequestItems.items():
                for req in reqs:
                    if "DeleteRequest" in req:
                        self.op_order.append(f"batch_delete:{table}")
                        k = self._key(table, _ddb_to_py(req["DeleteRequest"]["Key"]))
                        self.tables[table].pop(k, None)
            return {}

    def transact_write_items(self, TransactItems):
        if self.before_transact is not None:
            self.before_transact(TransactItems)
        with self.lock:
            # Verify no duplicate target keys within one transaction.
            seen_targets: set[tuple] = set()
            reasons: list[dict] = []
            failed = False
            staged: list[tuple[str, str, tuple, dict | None]] = []

            for op in TransactItems:
                kind = next(iter(op.keys()))
                body = op[kind]
                table = body["TableName"]
                if kind == "Put":
                    item = _ddb_to_py(body["Item"])
                    k = self._key(table, item)
                else:
                    k = self._key(table, _ddb_to_py(body["Key"]))
                    item = None
                target = (table, k)
                if target in seen_targets:
                    raise AssertionError(f"Duplicate item target in transaction: {target}")
                seen_targets.add(target)

                existing = self.tables[table].get(k)
                cond = body.get("ConditionExpression")
                ok = _eval_condition(
                    existing,
                    cond,
                    body.get("ExpressionAttributeNames"),
                    body.get("ExpressionAttributeValues"),
                )
                if not ok:
                    failed = True
                    reasons.append({"Code": "ConditionalCheckFailed"})
                    continue
                reasons.append({"Code": "None"})
                if kind == "ConditionCheck":
                    staged.append(("cc", table, k, None))
                elif kind == "Put":
                    staged.append(("put", table, k, item))
                elif kind == "Update":
                    new_item = _apply_update(
                        existing or {},
                        body["UpdateExpression"],
                        body.get("ExpressionAttributeNames"),
                        body.get("ExpressionAttributeValues"),
                    )
                    staged.append(("put", table, k, new_item))
                elif kind == "Delete":
                    staged.append(("del", table, k, None))

            if failed:
                raise FakeClientError(
                    "TransactionCanceledException",
                    "Transaction cancelled",
                    reasons=None if self.omit_cancellation_reasons else reasons,
                )

            self.tx_log.append(copy.deepcopy(TransactItems))
            for action, table, k, val in staged:
                if action == "put":
                    self.tables[table][k] = copy.deepcopy(val)
                elif action == "del":
                    self.tables[table].pop(k, None)
            return {}


class FakeSFN:
    def __init__(self, ddb: FakeDDB | None = None) -> None:
        self.ddb = ddb
        self.executions: dict[str, dict] = {}
        self.started: list[dict] = []
        self.stopped: list[str] = []
        self.start_error: Exception | None = None

    def start_execution(self, stateMachineArn, name, input):
        if self.ddb is not None:
            # Verify unit was already written IN_TRANSIT before start_execution was called.
            payload = json.loads(input)
            u = self.ddb.tables["units"][(payload["unit_id"],)]
            assert u["status"] == "IN_TRANSIT", "Unit must be IN_TRANSIT before start_execution"
        if self.start_error is not None:
            err = self.start_error
            self.start_error = None
            raise err
        arn = stateMachineArn.replace(":stateMachine:", ":execution:", 1) + f":{name}"
        self.executions[arn] = {"executionArn": arn, "status": "RUNNING", "input": json.loads(input)}
        self.started.append(self.executions[arn])
        return {"executionArn": arn}

    def list_executions(self, stateMachineArn, statusFilter="RUNNING", nextToken=None):
        execs = [ex for ex in self.executions.values() if ex["status"] == statusFilter]
        return {"executions": execs}

    def describe_execution(self, executionArn):
        ex = self.executions.get(executionArn)
        if not ex:
            raise FakeClientError("ExecutionDoesNotExist", executionArn)
        return dict(ex)

    def stop_execution(self, executionArn, cause=""):
        ex = self.executions.get(executionArn)
        if not ex:
            raise FakeClientError("ExecutionDoesNotExist", executionArn)
        if self.ddb is not None:
            self.ddb.op_order.append(f"stop:{executionArn}")
        ex["status"] = "ABORTED"
        self.stopped.append(executionArn)
        return {}


class BaseFakeAWSTest(unittest.TestCase):
    SM_ARN = "arn:aws:states:ap-south-1:123456789012:stateMachine:bloodchain-custody-sla"

    def setUp(self) -> None:
        self.ddb = FakeDDB()
        self.sfn = FakeSFN(self.ddb)
        self.env_patch = mock.patch.dict(os.environ, {
            "UNITS_TABLE": "units",
            "REQUESTS_TABLE": "requests",
            "EVENTS_TABLE": "events",
            "STATE_MACHINE_ARN": self.SM_ARN,
            "AWS_REGION_NAME": "ap-south-1",
        })
        self.env_patch.start()
        self.clients_patch = mock.patch.object(core, "clients", return_value=(self.ddb, self.sfn))
        self.api_clients_patch = mock.patch.object(api_handler, "clients", return_value=(self.ddb, self.sfn))
        self.ser_patch = mock.patch.object(core, "_serializers", return_value=(_FakeSer(), _FakeDeser()))
        self.clients_patch.start()
        self.api_clients_patch.start()
        self.ser_patch.start()

    def tearDown(self) -> None:
        self.ser_patch.stop()
        self.api_clients_patch.stop()
        self.clients_patch.stop()
        self.env_patch.stop()

    def _call_api(self, method: str, path: str, body: dict | str | None = None, b64: bool = False) -> tuple[int, dict]:
        raw = json.dumps(body) if isinstance(body, dict) else body
        if raw is not None and b64:
            raw = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        ev = {
            "requestContext": {"http": {"method": method, "path": path}},
            "rawPath": path,
            "body": raw,
            "isBase64Encoded": b64,
        }
        resp = api_handler.handler(ev, None)
        return resp["statusCode"], json.loads(resp["body"])

    def _seed(self) -> None:
        code, data = self._call_api("POST", "/api/reset", {})
        self.assertEqual(code, 200)
        self.assertEqual(data, {"status": "RESET_COMPLETE", "units_seeded": 8, "requests_seeded": 3})


class TestThermalPhysics(unittest.TestCase):
    def test_initial_and_normal_arrivals(self) -> None:
        prbc = constants.COMPONENT_SPECS["PRBC"]
        plt = constants.COMPONENT_SPECS["PLATELET"]

        self.assertEqual(core.compute_holdover_min(4.0, 22.0, 2.0, 6.0, 600.0), 70.67)
        self.assertEqual(core.compute_holdover_min(22.0, 4.0, 20.0, 24.0, 600.0), 70.67)

        # Simulate 10 / 20 / 30 / 38 min without intermediate rounding.
        t_p, t_l = 4.0, 22.0
        for dt in (10.0, 10.0, 10.0, 8.0):
            t_p = core.advance_box_temp(t_p, prbc["default_ambient_c"], dt, prbc["tau_min"])
            t_l = core.advance_box_temp(t_l, plt["default_ambient_c"], dt, plt["tau_min"])
        self.assertEqual(round(t_p, 2), 5.10)
        self.assertEqual(round(t_l, 2), 20.90)

        t_p10 = core.advance_box_temp(4.0, 22.0, 10.0, 600.0)
        t_l10 = core.advance_box_temp(22.0, 4.0, 10.0, 600.0)
        self.assertEqual(round(t_p10, 4), 4.2975)
        self.assertEqual(round(t_l10, 4), 21.7025)
        self.assertEqual(core.compute_holdover_min(t_p10, 22.0, 2.0, 6.0, 600.0), 60.67)
        self.assertEqual(core.compute_holdover_min(t_l10, 4.0, 20.0, 24.0, 600.0), 60.67)

    def test_chaos_holdovers_and_edge_values(self) -> None:
        t_p10 = round(core.advance_box_temp(4.0, 22.0, 10.0, 600.0), 4)
        t_l10 = round(core.advance_box_temp(22.0, 4.0, 10.0, 600.0), 4)

        self.assertEqual(core.compute_holdover_min(t_p10, 34.0, 2.0, 6.0, 600.0), 35.42)
        self.assertEqual(core.compute_holdover_min(t_l10, 34.0, 20.0, 24.0, 600.0), 124.09)
        self.assertEqual(core.compute_holdover_min(t_l10, -10.0, 20.0, 24.0, 600.0), 33.12)
        self.assertEqual(core.compute_holdover_min(t_p10, -10.0, 2.0, 6.0, 600.0), 105.11)

        # Out-of-band -> 0.0, safe ambient -> 999.0
        self.assertEqual(core.compute_holdover_min(1.9, 22.0, 2.0, 6.0, 600.0), 0.0)
        self.assertEqual(core.compute_holdover_min(6.1, 22.0, 2.0, 6.0, 600.0), 0.0)
        self.assertEqual(core.compute_holdover_min(4.0, 4.5, 2.0, 6.0, 600.0), 999.0)


class TestClinicalPolicyAndSLA(unittest.TestCase):
    def test_all_64_pairs_per_component(self) -> None:
        for donor in ALL_GROUPS:
            for recipient in ALL_GROUPS:
                self.assertEqual(
                    core.compatible("PRBC", donor, recipient),
                    recipient in EXPECTED_PRBC_COMPAT[donor],
                    f"PRBC mismatch {donor}->{recipient}",
                )
                self.assertEqual(
                    core.compatible("PLATELET", donor, recipient),
                    recipient in EXPECTED_PLATELET_COMPAT[donor],
                    f"PLATELET mismatch {donor}->{recipient}",
                )

    def test_platelet_202_initial_vs_backup_policy(self) -> None:
        now = 1_766_238_000
        units, reqs = constants.seed_rows(now)
        req_plt = next(r for r in reqs if r["request_id"] == "REQ-THAL-02")
        u201 = next(u for u in units if u["unit_id"] == "UNIT-PLT-201")
        u202 = next(u for u in units if u["unit_id"] == "UNIT-PLT-202")
        # Confirm 202 (B+) is compatible with O+ under matrix for initial matching.
        self.assertTrue(core.compatible("PLATELET", "B+", "O+"))
        self.assertEqual(core.find_compatible_unit([u202], req_plt, now, mode="sweep")["unit_id"], "UNIT-PLT-202")
        # Backup policy requires exact group match for platelets.
        self.assertIsNone(core.find_compatible_unit([u202], req_plt, now, mode="backup", failed=u201))

    def test_decide_sla_branches_and_priorities(self) -> None:
        base = {
            "unit_id": "U1",
            "bank_id": "BANK-A",
            "origin_bank_id": "BANK-A",
            "destination_bank_id": "BANK-C",
            "component_type": "PRBC",
            "seal_status": "INTACT",
            "box_temp_c": 4.3,
            "holdover_remaining_min": 60.67,
            "eta_remaining_min": 28.0,
            "tick_count": 1,
        }
        # Exact buffer equality passes (28 + 10 == 38).
        u_eq = {**base, "holdover_remaining_min": 38.0}
        self.assertEqual(core.decide_sla(u_eq, 1000.0)["decision"], "WAIT_AND_CONTINUE")

        # Broken seal wins even at arrival (eta=0).
        u_broken = {**base, "seal_status": "BROKEN", "eta_remaining_min": 0.0}
        self.assertEqual(core.decide_sla(u_broken, 1000.0)["breach_reason"], "SEAL_BROKEN")

        # Out of band quarantines.
        u_oob = {**base, "box_temp_c": 6.5}
        self.assertEqual(core.decide_sla(u_oob, 1000.0)["breach_reason"], "THERMAL_OUT_OF_BAND")

        # Fog delay -> salvage divert to BANK-D (14m).
        u_fog = {**base, "eta_remaining_min": 103.0}
        d_fog = core.decide_sla(u_fog, 1000.0)
        self.assertEqual((d_fog["decision"], d_fog["salvage_bank_id"], d_fog["salvage_eta_min"]), ("SALVAGE_DIVERT", "BANK-D", 14))

        # Expiry shortage -> EXPIRY_EXCEEDED divert if reachable.
        d_exp = core.decide_sla(base, 20.0)
        self.assertEqual((d_exp["decision"], d_exp["breach_reason"], d_exp["salvage_bank_id"]), ("SALVAGE_DIVERT", "EXPIRY_EXCEEDED", "BANK-D"))

        # No reachable salvage hub -> quarantine.
        u_nohub = {**base, "holdover_remaining_min": 15.0}
        self.assertEqual(core.decide_sla(u_nohub, 1000.0)["breach_reason"], "NO_REACHABLE_SALVAGE_HUB")

        # BANK-D origin excludes origin and destination; picks shorter hub.
        hub_d = core.find_salvage_hub({**base, "origin_bank_id": "BANK-D", "destination_bank_id": "BANK-B"}, 1000.0)
        self.assertEqual(hub_d, ("BANK-C", 20))

        # Zero ETA -> DELIVER.
        self.assertEqual(core.decide_sla({**base, "eta_remaining_min": 0.0}, 1000.0)["decision"], "DELIVER")

        # Max ticks -> QUARANTINE.
        self.assertEqual(core.decide_sla({**base, "tick_count": 20}, 1000.0)["breach_reason"], "MAX_TRANSIT_TICKS_EXCEEDED")


class TestSerializationAndHash(unittest.TestCase):
    def test_decimal_normalize_and_hash_roundtrip(self) -> None:
        self.assertEqual(core.to_dec(4.123456), Decimal("4.1235"))
        self.assertEqual(core.json_default(Decimal("5.0")), 5)
        self.assertIs(type(core.json_default(Decimal("5.0"))), int)
        self.assertEqual(core.json_default(Decimal("5.25")), 5.25)
        self.assertIs(core.normalize(True), True)
        self.assertIs(core.normalize(False), False)

        ev1 = {
            "unit_id": "UNIT-1",
            "prev_hash": "GENESIS",
            "details": {"flag": True, "empty": None, "n": 1.0, "temp": 4.2975},
        }
        ev2 = {
            "details": {"temp": Decimal("4.2975"), "n": Decimal("1"), "empty": None, "flag": True},
            "prev_hash": "GENESIS",
            "unit_id": "UNIT-1",
            "event_hash": "ignored",
        }
        self.assertEqual(core.event_hash(ev1), core.event_hash(ev2))
        ev3 = {**ev1, "prev_hash": "OTHER"}
        self.assertNotEqual(core.event_hash(ev1), core.event_hash(ev3))


class TestInventoryAndWorkflow(BaseFakeAWSTest):
    def test_seed_sweep_idempotence_and_lease_release(self) -> None:
        self._seed()
        code, st = self._call_api("GET", "/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(st["summary"]["total_units"], 8)
        self.assertEqual(st["summary"]["open_requests"], 3)
        self.assertEqual(st["summary"]["at_risk_count"], 3)
        for u in st["units"]:
            self.assertEqual(set(u.keys()), EXPECTED_UNIT_KEYS)
        for r in st["requests"]:
            self.assertEqual(set(r.keys()), EXPECTED_REQUEST_KEYS)
        for e in st["events"]:
            self.assertEqual(set(e.keys()), EXPECTED_EVENT_KEYS)

        # First sweep matches THAL-01->101, THAL-02->201, TRAUMA-01->106.
        sw1 = sweeper_handler.run_sweep("api")
        pairs = {x["request_id"]: x["unit_id"] for x in sw1["auto_locked"]}
        self.assertEqual(pairs, {
            "REQ-THAL-01": "UNIT-PRBC-101",
            "REQ-THAL-02": "UNIT-PLT-201",
            "REQ-TRAUMA-01": "UNIT-PRBC-106",
        })
        tx_count = len(self.ddb.tx_log)

        # Repeat sweep performs zero writes.
        sw2 = sweeper_handler.run_sweep("eventbridge")
        self.assertEqual(sw2["auto_locked"], [])
        self.assertEqual(sw2["expired_locks_released"], 0)
        self.assertEqual(sw2["flagged_at_risk"], 0)
        self.assertEqual(len(self.ddb.tx_log), tx_count)

        # Reserved race units stay AVAILABLE.
        self.assertEqual(self.ddb.tables["units"][("UNIT-PRBC-102",)]["status"], "AVAILABLE")
        self.assertEqual(self.ddb.tables["units"][("UNIT-PRBC-103",)]["status"], "AVAILABLE")

        # Expired lease releases unit and reopens linked request.
        self.ddb.tables["units"][("UNIT-PRBC-106",)]["lock_expires_at_epoch"] = 1
        sw3 = sweeper_handler.run_sweep("eventbridge")
        self.assertEqual(sw3["expired_locks_released"], 1)
        self.assertEqual(self.ddb.tables["requests"][("REQ-TRAUMA-01",)]["status"], "MATCHED")
        self.assertEqual(self.ddb.tables["requests"][("REQ-TRAUMA-01",)]["assigned_unit_id"], "UNIT-PRBC-106")

    def test_manual_lock_reserved_and_malformed_requests(self) -> None:
        self._seed()
        code, data = self._call_api("POST", "/api/lock", {
            "unit_id": "UNIT-PRBC-102",
            "request_id": "REQ-THAL-01",
            "hospital_id": "BANK-C",
        })
        self.assertEqual(code, 409)
        self.assertEqual(data["code"], "RESERVED_UNIT")

        code, _ = self._call_api("POST", "/api/lock", "{bad json")
        self.assertEqual(code, 400)
        code, _ = self._call_api("POST", "/api/lock", '{"x": NaN}')
        self.assertEqual(code, 400)
        code, _ = self._call_api("POST", "/api/lock", '["not-obj"]')
        self.assertEqual(code, 400)
        code, _ = self._call_api("GET", "/api/does-not-exist")
        self.assertEqual(code, 404)

    def test_race_demo_real_contention_and_iam_propagation(self) -> None:
        self._seed()
        seen_expected_versions: list[int] = []
        orig_lock = core.lock_unit_atomic

        def spy_lock(*args, **kwargs):
            if args and args[0] == "UNIT-PRBC-102":
                seen_expected_versions.append(kwargs["expected_version"])
            return orig_lock(*args, **kwargs)

        with mock.patch.object(api_handler, "lock_unit_atomic", side_effect=spy_lock):
            code, res = self._call_api("POST", "/api/race-demo", {}, b64=True)
        self.assertEqual(code, 200)
        self.assertEqual(seen_expected_versions, [1, 1])
        self.assertEqual(res["fallback_unit_id"], "UNIT-PRBC-103")
        outcomes = {a["outcome"] for a in res["attempts"]}
        self.assertEqual(outcomes, {"LOCKED", "CONFLICT_409"})
        self.assertNotEqual(res["winner_hospital"], res["loser_hospital"])

        # Replay fails 409.
        code2, _ = self._call_api("POST", "/api/race-demo", {})
        self.assertEqual(code2, 409)

        # Transient IAM error propagates as 502 (never swallowed as a conflict).
        self._seed()
        self.ddb.before_transact = lambda _items: (_ for _ in ()).throw(FakeClientError("AccessDeniedException", "denied"))
        code3, err3 = self._call_api("POST", "/api/race-demo", {})
        self.assertEqual(code3, 502)
        self.assertEqual(err3["code"], "AWS_ERROR")

    def test_full_fog_salvage_and_platelet_seal_break_and_reset_order(self) -> None:
        self._seed()
        self._call_api("POST", "/api/sweep", {})

        # Start UNIT-PRBC-101.
        code, st1 = self._call_api("POST", "/api/transfers/start", {"unit_id": "UNIT-PRBC-101", "seal_code": "SEAL-4821"})
        self.assertEqual(code, 200)
        arn1 = st1["execution_arn"]
        # INIT twice produces only one PICKUP_SEALED.
        ctx = custody_worker.handler({"action": "INIT", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1, "context": {"seal_code": "SEAL-4821"}}, None)
        custody_worker.handler({"action": "INIT", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1, "context": ctx}, None)
        pickups = [e for e in self.ddb.tables["events"].values() if e["unit_id"] == "UNIT-PRBC-101" and e["action"] == "PICKUP_SEALED"]
        self.assertEqual(len(pickups), 1)

        # Stale ARN rejected.
        with self.assertRaises(RuntimeError):
            custody_worker.handler({"action": "EVALUATE", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1 + "-stale", "context": ctx}, None)

        # Tick 1 normal (10 min elapsed, 28 remaining, holdover 60.67).
        ctx = custody_worker.handler({"action": "EVALUATE", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1, "context": ctx}, None)
        self.assertEqual(ctx["decision"], "WAIT_AND_CONTINUE")

        # Inject FOG_DELAY (+75m) -> immediate dt=0 evaluation diverts to BANK-D.
        c_code, _ = self._call_api("POST", "/api/transfers/chaos", {"unit_id": "UNIT-PRBC-101", "type": "FOG_DELAY", "value": 75})
        self.assertEqual(c_code, 200)
        ctx = custody_worker.handler({"action": "EVALUATE", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1, "context": ctx}, None)
        self.assertEqual(ctx["decision"], "SALVAGE_DIVERT")
        self.assertEqual(ctx["salvage_bank_id"], "BANK-D")
        self.assertEqual(self.ddb.tables["units"][("UNIT-PRBC-101",)]["eta_remaining_min"], 103)

        # Chaos after terminal decision is blocked.
        c_late, _ = self._call_api("POST", "/api/transfers/chaos", {"unit_id": "UNIT-PRBC-101", "type": "BREAK_SEAL"})
        self.assertEqual(c_late, 400)

        # Divert -> LockBackup -> CompleteSalvage.
        ctx = custody_worker.handler({"action": "DIVERT", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1, "context": ctx}, None)
        ctx = custody_worker.handler({"action": "LOCK_BACKUP", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1, "context": ctx}, None)
        self.assertEqual(ctx["backup_unit_id"], "UNIT-PRBC-105")
        custody_worker.handler({"action": "COMPLETE_SALVAGE", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn1, "context": ctx}, None)

        u101 = self.ddb.tables["units"][("UNIT-PRBC-101",)]
        req1 = self.ddb.tables["requests"][("REQ-THAL-01",)]
        self.assertEqual(u101["status"], "DELIVERED_SALVAGE")
        self.assertEqual(u101["bank_id"], "BANK-D")
        # Salvage never marks original request FULFILLED.
        self.assertEqual(req1["status"], "BACKUP_LOCKED")
        self.assertEqual(req1["assigned_unit_id"], "UNIT-PRBC-105")

        # Platelet UNIT-PLT-201: chaos BEFORE INIT is preserved, then quarantine escalates with NO_BACKUP_AVAILABLE.
        code2, st2 = self._call_api("POST", "/api/transfers/start", {"unit_id": "UNIT-PLT-201"})
        self.assertEqual(code2, 200)
        arn2 = st2["execution_arn"]
        self._call_api("POST", "/api/transfers/chaos", {"unit_id": "UNIT-PLT-201", "type": "BREAK_SEAL"})
        ctx2 = custody_worker.handler({"action": "INIT", "unit_id": "UNIT-PLT-201", "wait_seconds": 5, "execution_arn": arn2, "context": {}}, None)
        self.assertEqual(self.ddb.tables["units"][("UNIT-PLT-201",)]["seal_status"], "BROKEN")
        ctx2 = custody_worker.handler({"action": "EVALUATE", "unit_id": "UNIT-PLT-201", "wait_seconds": 5, "execution_arn": arn2, "context": ctx2}, None)
        self.assertEqual(ctx2["decision"], "QUARANTINE")
        ctx2 = custody_worker.handler({"action": "QUARANTINE", "unit_id": "UNIT-PLT-201", "wait_seconds": 5, "execution_arn": arn2, "context": ctx2}, None)
        self.assertIsNone(ctx2["backup_unit_id"])
        self.assertEqual(self.ddb.tables["units"][("UNIT-PLT-201",)]["status"], "QUARANTINED")
        self.assertEqual(self.ddb.tables["requests"][("REQ-THAL-02",)]["status"], "ESCALATED_NO_BACKUP")

        # Internal fields stripped from GET /api/state.
        _, state = self._call_api("GET", "/api/state")
        for u in state["units"]:
            self.assertNotIn("chaos_pending", u)
            self.assertNotIn("dispatch_epoch", u)
            self.assertNotIn("last_decision", u)

        # Reset stops running executions BEFORE deleting tables/seed.
        self.ddb.op_order.clear()
        self._call_api("POST", "/api/reset", {})
        stop_indices = [i for i, op in enumerate(self.ddb.op_order) if op.startswith("stop:")]
        del_indices = [i for i, op in enumerate(self.ddb.op_order) if op.startswith("delete:") or op.startswith("batch_delete:")]
        self.assertTrue(stop_indices and del_indices)
        self.assertLess(max(stop_indices), min(del_indices))

    def test_happy_path_deliver_and_no_double_tick(self) -> None:
        self._seed()
        self._call_api("POST", "/api/sweep", {})
        code, st = self._call_api("POST", "/api/transfers/start", {"unit_id": "UNIT-PRBC-101"})
        self.assertEqual(code, 200)
        arn = st["execution_arn"]
        ctx = custody_worker.handler({"action": "INIT", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn, "context": {}}, None)
        prior_ctx = dict(ctx)
        # 4 evaluations: 10, 20, 30, 38 min -> DELIVER.
        for expected in ("WAIT_AND_CONTINUE", "WAIT_AND_CONTINUE", "WAIT_AND_CONTINUE", "DELIVER"):
            ctx = custody_worker.handler({"action": "EVALUATE", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn, "context": ctx}, None)
            self.assertEqual(ctx["decision"], expected)
        # Replaying tick 1 with stale prior_ctx does NOT increment tick_count past 4.
        replay = custody_worker.handler({"action": "EVALUATE", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn, "context": prior_ctx}, None)
        self.assertEqual(replay["tick_count"], 4)
        self.assertEqual(round(self.ddb.tables["units"][("UNIT-PRBC-101",)]["box_temp_c"], 2), 5.10)
        custody_worker.handler({"action": "COMPLETE", "unit_id": "UNIT-PRBC-101", "wait_seconds": 5, "execution_arn": arn, "context": ctx}, None)
        self.assertEqual(self.ddb.tables["units"][("UNIT-PRBC-101",)]["status"], "DELIVERED")
        self.assertEqual(self.ddb.tables["requests"][("REQ-THAL-01",)]["status"], "FULFILLED")

    def test_start_rejection_rolls_back_and_lock_conflict_409(self) -> None:
        self._seed()
        self._call_api("POST", "/api/sweep", {})
        self.sfn.start_error = FakeClientError("InvalidExecutionInput", "bad")
        code, err = self._call_api("POST", "/api/transfers/start", {"unit_id": "UNIT-PRBC-101"})
        self.assertEqual(code, 502)
        self.assertEqual(err["code"], "SFN_START_FAILED")
        # Restored cleanly to LOCKED with monotonic version.
        u101 = self.ddb.tables["units"][("UNIT-PRBC-101",)]
        self.assertEqual(u101["status"], "LOCKED")
        self.assertEqual(u101["version"], 4)
        self.assertEqual(self.ddb.tables["requests"][("REQ-THAL-01",)]["status"], "MATCHED")

        # Real 409 lock contention on already-locked unit.
        self.ddb.tables["requests"][("REQ-EXTRA",)] = {
            "request_id": "REQ-EXTRA",
            "hospital_id": "BANK-C",
            "patient_label": "Extra O+",
            "component_type": "PRBC",
            "blood_group": "O+",
            "priority": "NORMAL",
            "status": "OPEN",
            "assigned_unit_id": None,
            "previous_unit_id": None,
            "attempt_count": 0,
            "created_at": "2026-12-20T00:00:00.000Z",
            "updated_at": "2026-12-20T00:00:00.000Z",
        }
        code_ok, _ = self._call_api("POST", "/api/lock", {"unit_id": "UNIT-PRBC-105", "request_id": "REQ-EXTRA", "hospital_id": "BANK-C"})
        self.assertEqual(code_ok, 200)
        # Re-attempt with stale version -> 409 LOCK_CONFLICT.
        orig_get = api_handler.get
        def stale_get(table, key):
            item = orig_get(table, key)
            if table == "units" and key["unit_id"] == "UNIT-PRBC-105" and item:
                return {**item, "status": "AVAILABLE", "version": 1, "last_event_hash": "GENESIS"}
            if table == "requests" and key["request_id"] == "REQ-EXTRA" and item:
                return {**item, "status": "OPEN"}
            return item
        with mock.patch.object(api_handler, "get", side_effect=stale_get):
            code_409, err_409 = self._call_api("POST", "/api/lock", {"unit_id": "UNIT-PRBC-105", "request_id": "REQ-EXTRA", "hospital_id": "BANK-C"})
        self.assertEqual(code_409, 409)
        self.assertEqual(err_409["code"], "LOCK_CONFLICT")
        self.assertEqual(err_409["conflict_reason"], "ConditionalCheckFailed")


class TestTemplateAndASL(unittest.TestCase):
    def test_template_and_asl(self) -> None:
        tpl_path = REPO_ROOT / "backend" / "template.yaml"
        asl_path = REPO_ROOT / "backend" / "statemachine" / "bloodchain_custody.asl.json"
        tpl = json.loads(tpl_path.read_text(encoding="utf-8"))
        asl = json.loads(asl_path.read_text(encoding="utf-8"))

        # Exact 10 states and transitions.
        expected_states = {
            "InitializeCustody",
            "EvaluateThermalSLA",
            "SLADecision",
            "WaitTransitTick",
            "CompleteCustody",
            "ExecuteSalvageDivert",
            "LockBackupUnit",
            "WaitSalvageArrival",
            "DeliverSalvagedUnit",
            "QuarantineUnit",
        }
        states = asl["States"]
        self.assertEqual(set(states.keys()), expected_states)
        self.assertEqual(asl["StartAt"], "InitializeCustody")

        # BFS reachability from StartAt.
        seen: set[str] = set()
        queue = [asl["StartAt"]]
        while queue:
            cur = queue.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            st = states[cur]
            if st["Type"] == "Choice":
                self.assertEqual(len(st["Choices"]), 3)
                choices = {c["StringEquals"]: c["Next"] for c in st["Choices"]}
                self.assertEqual(choices, {
                    "DELIVER": "CompleteCustody",
                    "SALVAGE_DIVERT": "ExecuteSalvageDivert",
                    "QUARANTINE": "QuarantineUnit",
                })
                self.assertEqual(st["Default"], "WaitTransitTick")
                queue.extend(choices.values())
                queue.append(st["Default"])
            else:
                has_next = "Next" in st
                has_end = st.get("End") is True
                self.assertNotEqual(has_next, has_end, f"State {cur} must have Next XOR End")
                if has_next:
                    queue.append(st["Next"])
            if st["Type"] == "Task":
                self.assertEqual(st["Resource"], "${WorkerArn}")
                self.assertEqual(st["ResultPath"], "$")
                params = st["Parameters"]
                self.assertIn("action", params)
                self.assertEqual(params["unit_id.$"], "$.unit_id")
                self.assertEqual(params["wait_seconds.$"], "$.wait_seconds")
                self.assertEqual(params["execution_arn.$"], "$$.Execution.Id")
                self.assertEqual(params["context.$"], "$")
                self.assertNotIn("Payload", params)
        self.assertEqual(seen, expected_states)
        self.assertEqual(states["WaitTransitTick"]["SecondsPath"], "$.wait_seconds")
        self.assertEqual(states["WaitSalvageArrival"]["Seconds"], 3)

        # SAM template checks.
        res = tpl["Resources"]
        for tname, expected_table in (
            ("UnitsTable", "bloodchain-units"),
            ("RequestsTable", "bloodchain-requests"),
            ("EventsTable", "bloodchain-custody-events"),
        ):
            props = res[tname]["Properties"]
            self.assertEqual(props["TableName"], expected_table)
            self.assertEqual(props["BillingMode"], "PAY_PER_REQUEST")
            self.assertNotIn("TimeToLiveSpecification", props)
        self.assertEqual(res["EventsTable"]["Properties"]["GlobalSecondaryIndexes"][0]["IndexName"], "feed-index")

        sm_props = res["CustodyStateMachine"]["Properties"]
        self.assertEqual(sm_props["Type"], "STANDARD")
        self.assertIn("WorkerArn", sm_props["DefinitionSubstitutions"])

        # Schedule and CORS checks.
        sched = res["SweeperFunction"]["Properties"]["Events"]["ExpirySweepSchedule"]["Properties"]
        self.assertEqual(sched["Name"], "bloodchain-expiry-sweep-schedule")
        self.assertEqual(sched["Schedule"], "rate(5 minutes)")
        self.assertTrue(sched["Enabled"])
        cors = res["HttpApi"]["Properties"]["CorsConfiguration"]
        self.assertEqual(cors["AllowOrigins"], ["*"])

        # 7 exact HTTP routes and no fictitious IAM action.
        api_events = res["ApiFunction"]["Properties"]["Events"]
        routes = {(e["Properties"]["Method"], e["Properties"]["Path"]) for e in api_events.values()}
        self.assertEqual(routes, {
            ("GET", "/api/state"),
            ("POST", "/api/sweep"),
            ("POST", "/api/lock"),
            ("POST", "/api/race-demo"),
            ("POST", "/api/transfers/start"),
            ("POST", "/api/transfers/chaos"),
            ("POST", "/api/reset"),
        })
        tpl_text = tpl_path.read_text(encoding="utf-8")
        self.assertNotIn("dynamodb:TransactWriteItems", tpl_text)


if __name__ == "__main__":
    unittest.main()
