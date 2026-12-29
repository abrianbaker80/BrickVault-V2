"""Fictional Flutter preference containers and saved commands."""

import json
from unittest import TestCase

from client_preferences import read_profile
from effects import FIELDS, stage_effects
from examples import uid
from snapshot import identity

SITE = "https://a.invalid"
OTHER = "https://b.invalid"
INVENTORY = "inventory-mutation.pending.v1.aHR0cHM6Ly9hLmludmFsaWQ="
WORKBENCH = "workbench.pending.v1.aHR0cHM6Ly9hLmludmFsaWQ="
OPTIONS = dict(installation=uid(100), profile=uid(101), backends=[SITE, OTHER])
SAVE = dict(request_id=uid(1), method="POST", path=SITE + "/api/inventory/items",
            body={"notes": "hidden note", "price": 1.25}, receipt_protocol_version=1)
BULK = dict(request_id=uid(4), operation="move", inventory_ids=[2, 4],
            parameters={"location": "hidden location"}, requested_by="hidden operator")


def raw(prefs):
    return json.dumps(prefs).encode()


def read(prefs, **overrides):
    return read_profile(raw(prefs), **(OPTIONS | overrides))


class PreferenceTests(TestCase):
    def test_complete_inventory_includes_empty_scopes_without_placeholder_commands(self):
        self.assertEqual(read({"flutter.scale": 0.01, "label.pending.size": "small",
                               "flutter.label.pending.v1.hidden": 1}), {SITE: {}, OTHER: {}})
        prefs = {"flutter." + INVENTORY: json.dumps(SAVE), WORKBENCH: json.dumps(BULK), "theme": 1.5}
        slots = read(prefs)
        self.assertEqual(slots[OTHER], {})
        first = slots[SITE]
        self.assertEqual(set(first), {"client_inventory", "client_workbench"})
        self.assertEqual(first["client_inventory"]["request_id"], uid(1))
        self.assertEqual(first["client_inventory"]["receipt_protocol_version"], 1)
        self.assertEqual(first["client_workbench"]["request_id"], uid(4))
        for stream, row in first.items():
            self.assertEqual(set(row), set(FIELDS[stream]))
        for marker in (SITE, "hidden", "pending", "/api", "inventory_ids"):
            self.assertNotIn(marker, json.dumps(first))

    def test_inventory_identity_uses_command_and_slot_but_excludes_receipt_metadata(self):
        saved = read({INVENTORY: json.dumps(SAVE)})[SITE]["client_inventory"]
        legacy = dict(SAVE)
        del legacy["receipt_protocol_version"]
        original = read({"flutter." + INVENTORY: json.dumps(legacy, sort_keys=True)})[SITE]["client_inventory"]
        self.assertEqual(original, dict(saved, receipt_protocol_version=None))
        for args in (dict(profile=uid(102)), dict(installation=uid(103))):
            changed = read({INVENTORY: json.dumps(SAVE)}, **args)[SITE]["client_inventory"]
            self.assertNotEqual(saved["journal_id"], changed["journal_id"])
        for change in (dict(method="PUT"), dict(path="/api/inventory/items"),
                       dict(request_id=uid(2)), dict(body={"price": 1.25})):
            changed = read({INVENTORY: json.dumps(SAVE | change)})[SITE]["client_inventory"]
            self.assertEqual(changed["request_id"], change.get("request_id", uid(1)))
            self.assertNotEqual(saved["journal_id"], changed["journal_id"])

    def test_equal_request_ids_in_distinct_slots_stay_separate_and_fenced(self):
        same = json.dumps(dict(BULK, request_id=uid(1)))
        second = WORKBENCH.replace("Ly9h", "Ly9i")
        sources = read({INVENTORY: json.dumps(SAVE), WORKBENCH: same, second: same})
        rows = [row for slots in sources.values() for row in slots.values()]
        self.assertEqual(len({row["journal_id"] for row in rows}), 3)
        inputs = {stream: [slots[stream] for slots in sources.values() if stream in slots]
                  for stream in sources[SITE]}
        result = stage_effects(inputs, identity(uid(100)))
        self.assertEqual(result["counts"]["fenced"], 3)
        self.assertEqual({r["reason"] for r in result["rows"]}, {"duplicate_client_request"})

    def test_exact_numbers_and_other_types_cannot_collapse_into_one_identity(self):
        commands = [json.dumps(SAVE).replace("1.25", value) for value in
                    ("1.25000000000000001", "1.25000000000000002", "1.25", '"d1.25"', "1", "1.0")]
        rows = [read({INVENTORY: cmd})[SITE]["client_inventory"] for cmd in commands]
        self.assertEqual({row["request_id"] for row in rows}, {uid(1)})
        self.assertEqual(len({row["journal_id"] for row in rows}), len(rows))

    def test_unsafe_or_ambiguous_coverage_fails_without_exposing_inputs(self):
        key = json.dumps(INVENTORY)
        invalid = [b"[]", b"\xff", b'{"hidden":NaN}', b'{"hidden":1,"hidden":2}',
                   ('{' + key + ':1,' + key + ':2}').encode(),
                   raw({INVENTORY: "hidden", "flutter." + INVENTORY: "hidden"})]
        invalid += [raw({k: "hidden"}) for k in (
            INVENTORY[:-1], INVENTORY + "=", "flutter.flutter." + INVENTORY,
            INVENTORY.replace("v1", "v2"), "workbench.pending", "workbench.pending.v1.?",
            "inventory-mutation.pending.v1.aHR0cHM6Ly9jLmludmFsaWQ=", "WORKBENCH.pending.v1.hidden")]
        for payload in invalid:
            with self.assertRaises(ValueError) as caught:
                read_profile(payload, **OPTIONS)
            self.assertEqual(str(caught.exception), "Invalid workstation preference evidence")
            self.assertIsNone(caught.exception.__context__)
        for args in (dict(installation=uid(0)), dict(profile="hidden"), dict(profile=uid(0)),
                     dict(backends=[]), dict(backends=[SITE, SITE]), dict(backends=[None]),
                     dict(backends=[SITE + " "]), dict(backends=SITE)):
            with self.assertRaises(ValueError):
                read({}, **args)

    def test_unreadable_slot_retains_its_own_fence_without_exposing_payload(self):
        bad = [None, 1, {}, "hidden", "[]", '{"request_id":"hidden"}',
               json.dumps(SAVE).replace('"price": 1.25', '"price":1,"price":2')]
        bad += [json.dumps(SAVE | change) for change in (
            dict(request_id=uid(0)), dict(receipt_protocol_version=True), dict(method="GET"),
            dict(path=OTHER + "/api/inventory/items"), dict(body=[]), dict(extra="hidden"))]
        rows = [read({INVENTORY: value})[SITE]["client_inventory"] for value in bad]
        self.assertEqual(len({r["journal_id"] for r in rows}), len(rows))
        self.assertTrue(all(r["request_id"] is r["receipt_protocol_version"] is None for r in rows))
        self.assertNotIn("hidden", json.dumps(rows))
        result = stage_effects({"client_inventory": rows}, identity(uid(100)))
        self.assertEqual(result["counts"]["fenced"], len(rows))
        self.assertEqual({r["reason"] for r in result["rows"]}, {"unidentified_client_request"})

    def test_workbench_projection_checks_the_complete_saved_payload(self):
        for change in (dict(request_id="invalid"), dict(parameters=[]), dict(requested_by=""),
                       dict(operation="  "), dict(inventory_ids=[True]), dict(inventory_ids=[]),
                       dict(inventory_ids=[1, 1]), dict(inventory_ids=[3, 1]), dict(inventory_ids=[0])):
            result = read({WORKBENCH: json.dumps(BULK | change)})[SITE]["client_workbench"]
            self.assertIsNone(result["request_id"])
        ids = {read({WORKBENCH: json.dumps(BULK | change)})[SITE]["client_workbench"]["journal_id"]
               for change in ({}, dict(requested_by="other"), dict(parameters={}), dict(inventory_ids=[1]))}
        self.assertEqual(len(ids), 4)
