"""No customer data, database or network needed. See verify_archive_evidence for real SQL."""

from copy import deepcopy
from hashlib import sha256

from archive_evidence import _locator, scan, verify_record
from client_evidence import ClientEvidence
from client_example import client_example
from database_audit import audit
from delta import compare_snapshots
from examples import example
from isolated import capture
from reconciliation import reconciliation_report
from review_register import review_register
from review_sheet import review_sheet
from snapshot import LEGACY_RESTORED, RESTORED, decode, digest, encode, identity, rehearse
from source_map import CLIENTS
from test_database_audit import FictionalRestore
from test_schema_reference import reference_example


class ArchiveTests(FictionalRestore):
    def setUp(self):
        super().setUp()
        self.example = example(interrupted=True)
        self.reference = reference_example(self.sources, self.reviewed)
        for name in ("inventory_events", "app_settings", "pab_watchlist_market_state", "brickeconomy_cache"):
            self.sources[name]["count"] = self.manifest["row_counts"]["public." + name] = 1

    def capture(self, read=None):
        installation = self.example["installation"]
        header = dict(installation=installation, snapshot=identity(installation)("snapshot", self.manifest["backup_id"]),
                      captured_at=self.manifest["snapshot_started_at"], database_sha256=self.manifest["sha256"],
                      archive_sha256=self.example["archive_sha256"])
        return capture(read or self.read, installation=installation, manifest=self.manifest, reviewed=self.reviewed,
                       reference=self.reference, clients=ClientEvidence(**client_example(header, interrupted=True)),
                       archive_sha256=header["archive_sha256"])

    def test_capture_commits_every_database_source_and_omits_client_and_row_hashes_from_inventory(self):
        data, options = self.capture()
        bundle = decode(data)
        self.assertEqual(bundle["format"], RESTORED)
        roots = bundle["archive_roots"]
        self.assertEqual(roots.keys(), self.sources.keys())
        self.assertFalse(CLIENTS.intersection(roots))
        evidence = rehearse(data, **options)["evidence"]
        self.assertEqual(evidence["archive_inventory_sha256"], digest(roots))
        self.assertNotIn("archive_roots", evidence)
        self.assertFalse(any(value in encode(evidence) for value in roots.values()))
        observed = audit(self.read, manifest=self.manifest, reviewed=self.reviewed)
        self.assertEqual(observed["archive_inventory_sha256"], digest(roots))
        self.assertEqual(self.capture()[0], data)

    def test_unknown_stream_duplicate_result_wrong_count_or_unsolicited_record_blocks_scan(self):
        items = {"inventory_events": self.sources["inventory_events"], "app_settings": self.sources["app_settings"]}
        first, second = ([name, 1, digest(name), 0, None] for name in items)
        for rows in ([], [first], [first, first], [first, second, first],
                     [first, ["other", 1, digest("x"), 0, None]], [first, second[:4]],
                     [first, ["app_settings", True, digest("x"), 0, None]],
                     [first, ["app_settings", 2, digest("x"), 0, None]],
                     [first, ["app_settings", 1, "x", 0, None]],
                     [first, second[:3] + [1, digest("private")]]):
            with self.subTest(size=len(rows)), self.assertRaises(ValueError):
                scan(lambda _: "\n".join(map(encode, rows)), items)

    def test_locator_is_ordered_length_framed_and_untrusted_keys_never_enter_sql(self):
        source = "pab_watchlist_market_state"
        keys = [("ab", "c"), ("a", "bc"), ("bc", "a"), ("é", "ab"), ("ab", "é")]
        self.assertEqual(len(set(_locator(source, key) for key in keys)), len(keys))
        for key in (("a",), ["a", "b"], (1, "b"), ("a", "b\x00"), ("a", True), ("a", "\ud800")):
            with self.assertRaises(ValueError):
                _locator(source, key)
        secret = "no-output-please'\\copy\n"
        entry = self.sources[source]
        for hits, record in ((0, None), (True, digest(1)), (2, digest(1)), (1, "private")):
            def read(sql):
                self.assertNotIn(secret, sql)
                self.assertNotIn("no-output-please", sql)
                return encode([source, 1, digest("one"), hits, record])
            with self.assertRaises(ValueError):
                scan(read, {source: entry}, source=source, key=(secret, "A"))

    def test_malformed_or_unpinned_evidence_rejected_before_lookup(self):
        data, options = self.capture()
        original = decode(data)
        for change in (lambda r: r.pop("inventory_events"), lambda r: r.update(other=digest(0)),
                       lambda r: r.update(orders="no"), lambda r: r.update(app_settings=digest("changed"))):
            bundle = deepcopy(original)
            change(bundle["archive_roots"])
            changed = encode(bundle).encode()
            with self.assertRaises(ValueError):
                rehearse(changed, **(options | dict(capture_sha256=sha256(changed).hexdigest())))
        old = dict(original, format=LEGACY_RESTORED)
        old.pop("archive_roots")
        legacy = encode(old).encode()
        previous = options | dict(capture_sha256=sha256(legacy).hexdigest())
        self.assertNotIn("archive_inventory_sha256", rehearse(legacy, **previous)["evidence"])
        for raw, proof, name in ((legacy, previous, "parts"), (data + b" ", options, "orders"),
                                 (data, options, "schema_baselines"), (data, options, "client_inventory"),
                                 (data, options, "inventory_events;"), (data, options, "other")):
            with self.assertRaises(ValueError):
                verify_record(lambda _: self.fail("unexpected read"), raw, source=name, key=("1",), **proof)

    def test_unchanged_counts_and_valid_projection_do_not_hide_mutation_during_capture(self):
        def drift(sql):
            result = self.read(sql)
            if "bv_archive_rows_v1" in sql and self.calls["archive"] == 2:
                result = result.replace(digest(["inventory_events", None]), digest("another audit event"))
            return result
        with self.assertRaises(ValueError):
            self.capture(drift)

    def test_same_count_private_changes_are_distinct_from_business_movements(self):
        earlier, first = self.capture()
        self.manifest.update(backup_id="later", snapshot_started_at="2026-01-04T10:00:00Z")
        def change(sql):
            result = self.read(sql)
            if "bv_archive_rows_v1" in sql:
                for name in ("inventory_events", "app_settings", "brickeconomy_cache", "orders"):
                    result = result.replace(digest([name, self.sources[name].get("rows")]), digest(["new", name]))
            return result

        later, second = self.capture(change)
        report = reconciliation_report(earlier, later, earlier_options=first, later_options=second)
        changes = report["changes"]
        self.assertEqual(changes["archive_inventory"]["tables"], len(self.sources))
        self.assertEqual(changes["archive_inventory"]["changed"], [
            dict(stream=name, kind=kind, before=self.sources[name]["count"], after=self.sources[name]["count"])
            for name, kind in (("app_settings", "decision"), ("brickeconomy_cache", "exclude"),
                               ("inventory_events", "archive"), ("orders", "outside_projection"))])
        for key in ("changed_archive_tables", "changed_decision_tables", "changed_outside_projection_tables"):
            self.assertEqual(changes["review"][key], 1)
        self.assertNotIn("changed_exclude_tables", changes["review"])
        self.assertFalse(report["publish_allowed"] or report["replay_allowed"])
        self.assertEqual(changes["lots"]["before"], changes["lots"]["after"])
        self.assertNotIn(decode(earlier)["archive_roots"]["orders"], encode(report))

        options = dict(earlier_options=first, later_options=second)
        comparison = (encode(compare_snapshots(earlier, later, **options)) + "\n").encode()
        register = review_register(earlier, later, report=(encode(report) + "\n").encode(),
                                   comparison=comparison, **options)
        self.assertEqual(register["archive_tables_checked"], len(self.sources))
        self.assertEqual(register["counts"]["archive"], 4)
        self.assertEqual([(r["stream"], r["change"]) for r in register["cases"] if r["kind"] == "archive"],
                         [(r["stream"], r["kind"]) for r in changes["archive_inventory"]["changed"]])
        self.assertNotIn(decode(earlier)["archive_roots"]["orders"], encode(register))
        page = review_sheet(earlier, later, report=(encode(report) + "\n").encode(),
                            comparison=comparison, **options).decode()
        self.assertNotIn(decode(earlier)["archive_roots"]["orders"], page)
        self.assertNotIn("Archive not checked", page)
        self.assertIn("Outside projection", page)
        self.assertIn("inventory_events", page)
