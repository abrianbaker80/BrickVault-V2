"""Use fictional workstation copies and a separate simulated database observer."""

from copy import deepcopy
from hashlib import sha256
import json
from unittest.mock import patch

from client_evidence import ClientEvidence, roster_digest
from client_example import INVENTORY, WORKBENCH, client_example
from delta import compare_snapshots
import effects
from examples import example, uid
from isolated import capture
from snapshot import decode, digest, encode, identity, rehearse
from source_map import CLIENTS
from test_database_audit import FictionalRestore
from test_schema_reference import reference_example


def replace_file(inputs, index, preferences):
    data = encode(preferences).encode()
    inputs["copies"][index].update(before=data, after=data)
    inputs["receipt"]["profiles"][index]["sha256"] = sha256(data).hexdigest()


class ClientTests(FictionalRestore):
    def setUp(self):
        super().setUp()
        self.header = example(interrupted=True)
        self.header["snapshot"] = identity(self.header["installation"])("snapshot", self.manifest["backup_id"])
        self.inputs = client_example(self.header, interrupted=True)
        self.reference = reference_example(self.sources, self.reviewed)

    def capture(self, clients):
        return capture(self.read, installation=self.header["installation"], archive_sha256=self.header["archive_sha256"],
                       manifest=self.manifest, reviewed=self.reviewed, reference=self.reference, clients=clients)

    def reject(self, inputs):
        with self.assertRaises(ValueError) as caught:
            ClientEvidence(**inputs)
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual(str(caught.exception), "invalid workstation evidence")

    def test_roster_receipt_and_files_must_independently_cover_the_same_profiles(self):
        for i in range(3):
            for change in (lambda a: a.clear(), lambda a: a.pop(), lambda a: a.append(a[0]),
                           lambda a: a[0].update(profile=uid(400))):
                inputs = deepcopy(self.inputs)
                change([inputs["roster"], inputs["receipt"]["profiles"], inputs["copies"]][i])
                self.reject(inputs)
        for names in ([], ["hidden"], ["hidden", "hidden"], [None], "hidden"):
            inputs = deepcopy(self.inputs)
            inputs["roster"][1]["backends"] = names
            self.reject(inputs)
        for change in (dict(writers_excluded=1), dict(writers_excluded=False), dict(roster_sha256=digest("other")),
                       dict(finished_at="2026-01-02T09:59:59Z"), dict(extra="hidden")):
            self.reject(self.inputs | dict(receipt=self.inputs["receipt"] | change))

    def test_digest_helper_never_echoes_bad_installation_or_profile_ids(self):
        invalid = "j" * 32
        for installation, profile in ((invalid, uid(200)), (uid(100), invalid)):
            with self.assertRaises(ValueError) as caught:
                roster_digest(installation, [dict(profile=profile, backends=["https://example.invalid"])])
            self.assertNotIn(invalid, str(caught.exception))
            self.assertIsNone(caught.exception.__context__)

    def test_each_copy_matches_the_receipt_and_brackets_the_whole_freeze_in_utc(self):
        for which in ("before", "after"):
            for raw in (None, b"", b"{}", self.inputs["copies"][0][which].replace(b"1.25", b"1.26")):
                inputs = deepcopy(self.inputs)
                inputs["copies"][0][which] = raw
                self.reject(inputs)
        for change in (dict(before_at="2026-01-02T10:00:01Z"), dict(after_at="2026-01-02T10:00:14Z"),
                       dict(after_at="2026-01-02T10:00:20+01:00"), dict(before_at="2026-01-02T09:59:30"),
                       dict(sha256=digest("different"))):
            inputs = deepcopy(self.inputs)
            inputs["receipt"]["profiles"][1].update(change)
            self.reject(inputs)

    def test_crossed_snapshot_and_caller_supplied_rows_fail_before_any_query(self):
        with self.assertRaises(ValueError):
            self.capture({k: dict(rows=[], observed_at=self.header["captured_at"]) for k in CLIENTS})
        for change in (dict(snapshot=uid(500)), dict(archive_sha256=digest("other")),
                       dict(database_sha256=digest("other")), dict(installation=uid(200)),
                       dict(captured_at="2026-01-02T10:00:01Z")):
            with self.assertRaises(ValueError):
                self.capture(ClientEvidence(**client_example(self.header | change)))
        self.assertFalse(self.calls)

    def test_full_reader_requires_the_pinned_policy_and_correct_postgresql_major(self):
        clients = ClientEvidence(**self.inputs)
        original = self.reference
        for invalid in (None, original.schema_sha256, original.checksum):
            self.reference = invalid
            with self.assertRaises(ValueError):
                self.capture(clients)
        self.reference = original
        self.reviewed["setup.sql"].append(digest("additional variant"))
        with self.assertRaises(ValueError):
            self.capture(clients)
        self.assertFalse(self.calls)
        self.reviewed["setup.sql"].pop()
        self.reference = reference_example(self.sources, self.reviewed, version=170012)
        with self.assertRaises(ValueError):
            self.capture(clients)
        self.assertEqual(self.calls, {"probe": 1, "history": 1})

    def test_repeat_translation_pins_reference_even_when_schema_and_ledger_are_unchanged(self):
        clients = ClientEvidence(**self.inputs)
        data, options = self.capture(clients)
        self.assertEqual(decode(data)["reference_sha256"], self.reference.checksum)
        self.reviewed["setup.sql"].append(digest("alternate historical digest"))
        self.reference = reference_example(self.sources, self.reviewed)
        replacement, other = self.capture(clients)
        self.assertEqual(options["history"].checksum, other["history"].checksum)
        self.assertEqual(options["reference"].schema_sha256, other["reference"].schema_sha256)
        self.assertNotEqual(data, replacement)
        with self.assertRaises(ValueError):
            rehearse(data, **(options | {"reference": other["reference"], "history": other["history"]}))
        with self.assertRaises(ValueError):
            rehearse(data, **(options | {"history": other["history"]}))
        self.manifest.update(backup_id="later", snapshot_started_at="2026-01-04T10:00:00Z")
        later = self.header | dict(snapshot=identity(self.header["installation"])("snapshot", "later"),
                                   captured_at=self.manifest["snapshot_started_at"])
        after, second = self.capture(ClientEvidence(**client_example(later, interrupted=True)))
        with self.assertRaises(ValueError):
            compare_snapshots(data, after, earlier_options=options, later_options=second)
        compare_snapshots(replacement, after, earlier_options=other, later_options=second)

    def test_observed_probe_cannot_change_under_the_same_capture_fingerprint(self):
        clients = ClientEvidence(**self.inputs)
        data, options = self.capture(clients)
        original = options["probe_data"]
        self.assertEqual(decode(data)["probe_sha256"], sha256(original).hexdigest())
        changed = original.replace(b"180000", b"180007")
        self.assertNotEqual(original, changed)
        for swapped in (changed, original + b"\n", bytearray(original)):
            with self.assertRaises(ValueError):
                rehearse(data, **(options | dict(probe_data=swapped)))
        # A different patch release is allowed on its own genuine capture.
        with patch.object(self, "probe", lambda: changed.decode()):
            later, second = self.capture(clients)
        self.assertNotEqual(data, later)
        self.assertEqual(rehearse(later, **second)["probe"]["server_version"], 180007)
        with self.assertRaises(ValueError):
            rehearse(later, **(second | dict(probe_data=original)))

    def test_immutable_proof_covers_empty_slots_and_is_independent_of_enumeration_order(self):
        clients = ClientEvidence(**self.inputs)
        data, options = self.capture(clients)
        self.inputs["copies"].reverse()
        self.inputs["receipt"]["profiles"].reverse()
        self.inputs["roster"][0]["backends"].reverse()
        self.inputs["roster"].reverse()
        self.assertEqual(data, self.capture(ClientEvidence(**self.inputs))[0])
        coverage, sources = clients.projection(self.header)
        self.assertEqual([len(profile["slots"]) for profile in coverage["profiles"]], [2, 1])
        self.assertEqual(coverage["counts"], {k: 1 for k in CLIENTS})
        for key in ("opening_allowed", "promotion_allowed", "publish_allowed", "replay_allowed"):
            self.assertIs(coverage[key], False)
        slots = [s for p in coverage["profiles"] for s in p["slots"].values()]
        self.assertEqual(slots.count({k: None for k in CLIENTS}), 2)
        self.assertEqual({r["observed_at"] for r in sources.values()}, {"2026-01-02T10:00:21+00:00"})
        sources["client_inventory"]["rows"].clear()
        coverage.clear()
        self.inputs.clear()
        report = rehearse(data, **options)
        self.assertEqual(report["evidence"]["workstations"]["counts"], {k: 1 for k in CLIENTS})
        for value in ("private-example", "example.invalid", "fictional-operator", ".pending.", "/api/inventory"):
            self.assertNotIn(value, repr(clients) + encode(report) + data.decode())

    def test_resealed_projection_cannot_erase_or_reassign_verified_commands(self):
        data, options = self.capture(ClientEvidence(**self.inputs))
        for stream in CLIENTS:
            for erase in (False, True):
                bundle = decode(data)
                entry = bundle["sources"][stream]
                if erase:
                    entry["rows"].clear()
                else:
                    entry["rows"][0]["request_id"] = uid(501)
                entry.update(count=len(entry["rows"]), checksum=digest(entry["rows"]))
                with self.assertRaises(ValueError):
                    rehearse(encode(bundle).encode(), **(options | dict(capture_sha256=digest(bundle))))
        for change in (dict(archive_sha256=digest("other")), dict(client_sha256=digest("other")),
                       dict(format="brickvault-isolated-individual-history-v1")):
            bundle = decode(data) | change
            with self.assertRaises(ValueError):
                rehearse(encode(bundle).encode(), **(options | dict(capture_sha256=digest(bundle))))

    def test_original_capture_fingerprint_pins_server_receipts_and_exact_bytes(self):
        data, options = self.capture(ClientEvidence(**self.inputs))
        self.assertEqual(options["capture_sha256"], sha256(data).hexdigest())
        for stream, key in (("inventory_mutation_requests", "request_id"),
                            ("inventory_workbench_operations", "operation_id")):
            bundle = decode(data)
            entry = bundle["sources"][stream]
            entry["rows"][0][key] = uid(501)
            entry["checksum"] = digest(entry["rows"])
            with self.assertRaises(ValueError):
                rehearse(encode(bundle).encode(), **options)
        with self.assertRaises(ValueError):
            rehearse(data + b" ", **options)
        del options["capture_sha256"]
        with self.assertRaises(ValueError):
            rehearse(data, **options)

    def test_independent_control_rejects_mapper_drift_even_with_unchanged_row_count(self):
        data, options = self.capture(ClientEvidence(**self.inputs))
        original = effects.stage_effects

        def drift(*args):
            result = original(*args)
            row = next(r for r in result["rows"] if r["stream"] == "client_inventory")
            corrupt(row, result)
            return result

        for corrupt in (lambda r, _: r.update(request=uid(900)), lambda r, _: r.pop("candidate_receipt"),
                        lambda r, _: r.update(candidate_receipt=uid(900)), lambda r, _: r.update(receipt_protocol_v1=1),
                        lambda r, _: r.update(disposition="historical"), lambda r, _: r.update(reason="unknown"),
                        lambda r, p: p["exceptions"].clear(), lambda r, p: p["counts"].update(fenced=0)):
            with patch.object(effects, "stage_effects", drift), self.assertRaises(ValueError):
                rehearse(data, **options)

    def test_corrupt_and_repeated_commands_are_counted_and_fenced_individually(self):
        original = json.loads(self.inputs["copies"][0]["before"])
        replace_file(self.inputs, 1, {INVENTORY: original[INVENTORY], WORKBENCH: "unreadable-example"})
        data, options = self.capture(ClientEvidence(**self.inputs))
        report = rehearse(data, **options)
        pending = [r for r in report["logical"]["effects"]["rows"] if r["stream"] in CLIENTS]
        self.assertEqual(len({row["source"] for row in pending}), 4)
        self.assertEqual([r["disposition"] for r in pending], ["fenced"] * 4)
        self.assertCountEqual([r["reason"] for r in pending], ["duplicate_client_request"] * 2 +
                              ["unidentified_client_request", "pending_client_request"])
        self.assertNotIn("unreadable-example", data.decode() + encode(report))

    def test_pair_reports_dropped_empty_scopes_and_replaced_commands(self):
        before, first = self.capture(ClientEvidence(**self.inputs))
        self.manifest.update(backup_id="later", snapshot_started_at="2026-01-03T10:00:00Z")
        header = self.header | dict(snapshot=identity(self.header["installation"])("snapshot", "later"),
                                    captured_at=self.manifest["snapshot_started_at"])
        inputs = client_example(header, interrupted=True)
        inputs["roster"][0]["backends"].pop()
        inputs["receipt"]["roster_sha256"] = roster_digest(header["installation"], inputs["roster"])
        preferences = json.loads(inputs["copies"][0]["before"])
        preferences[INVENTORY] = preferences[INVENTORY].replace("1.25", "1.26")
        replace_file(inputs, 0, preferences)
        after, second = self.capture(ClientEvidence(**inputs))
        result = compare_snapshots(before, after, earlier_options=first, later_options=second)
        self.assertEqual(result["review"]["client_scope_changed"], 1)
        self.assertEqual(result["streams"]["client_inventory"], dict(removed=1, added=1, retained=0, changed=0))
        self.assertEqual(result["streams"]["client_workbench"], dict(removed=0, added=0, retained=1, changed=0))
