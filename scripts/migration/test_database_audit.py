"""Fictional responses only. verify_projection exercises the actual SQL guard."""

from collections import Counter
from hashlib import sha256
import unittest

from client_evidence import ClientEvidence
from client_example import client_example
from database_audit import audit
from examples import example
from isolated import capture
from snapshot import FIELDS, digest, encode, identity
from source_map import CLIENTS
from test_schema_reference import reference_example


class FictionalRestore(unittest.TestCase):
    def setUp(self):
        fixture = example(interrupted=True)
        self.controls = fixture["controls"]
        self.sources = {k: v for k, v in fixture["sources"].items()
                        if k not in CLIENTS and k != "schema_baselines"}
        self.sources["schema_migrations"]["count"] = 1
        self.manifest = dict(format_version=1, backup_id="fixture", archive_verified=True, sha256=fixture["database_sha256"],
                             snapshot_started_at=fixture["captured_at"],
                             row_counts={"public." + k: v["count"] for k, v in self.sources.items()})
        self.ledger = [["setup.sql", True, digest("setup")]]
        self.reviewed = {"setup.sql": [digest("setup")]}
        self.calls = Counter()

    def probe(self):
        records = [dict(server_version=180000, read_only=True, isolation="repeatable read")]
        records.extend(dict(source=k, key=v["key"], definition_sha256=v["definition_sha256"], count=v["count"])
                       for k, v in self.sources.items())
        records.append(dict(relations=len(self.sources)))
        return "\n".join(map(encode, records))

    def read(self, sql):
        if "json_agg(json_build_array(migration_id" in sql:
            kind, data = "history", encode(self.ledger)
        elif "bv_archive_rows_v1" in sql:
            kind = "archive"
            data = "\n".join(encode([k, v["count"], digest([k, v.get("rows")]) if v["count"]
                                     else sha256(b"").hexdigest(), 0, None]) for k, v in self.sources.items())
        elif "REPEATABLE READ" in sql:
            kind, data = "probe", self.probe()
        elif "row_to_json(item)" in sql:
            kind = sql.split("FROM public.")[1].split()[0]
            data = "\n".join(map(encode, self.sources[kind]["rows"]))
        else:
            self.assertIn("'lot_cost_and_price'", sql)
            kind, data = "controls", encode(self.controls)
        self.calls[kind] += 1
        return digest("observer") + "\n" + data + "\nbv_audit_complete"


class DatabaseAuditTests(FictionalRestore):
    def evidence(self, read=None):
        return audit(read or self.read, manifest=self.manifest, reviewed=self.reviewed)

    def test_database_evidence_does_not_authorize_an_opening(self):
        report = self.evidence()
        self.assertEqual(report["mode"], "database_only")
        for key in ("opening_allowed", "promotion_allowed", "publish_allowed", "schema_approved"):
            self.assertIs(report[key], False)
        self.assertEqual(report["missing_journals"], sorted(CLIENTS))
        self.assertEqual(report["counts"], {k: v["count"] for k, v in self.sources.items()})
        self.assertEqual(report["projected_sha256"],
                         {k: v["checksum"] for k, v in self.sources.items() if k in FIELDS})
        self.assertEqual(report["migration_sha256"], digest(self.ledger))
        self.assertEqual(report["money_sha256"], digest(self.controls["money"]))
        self.assertEqual(report["stock"], self.controls["stock"])
        self.assertEqual(report["custody"], self.controls["custody"])
        for private in ("Fiction-1", "Sample-2", "1.2320", "setup.sql", "total_and_shipping"):
            self.assertNotIn(private, encode(report))
        self.assertEqual(self.calls["probe"], 2)
        self.assertEqual(self.calls["history"], 2)
        self.assertEqual(self.calls["archive"], 2)

    def test_balancing_lot_discrepancies_do_not_cancel(self):
        places = self.sources["inventory_locations"]["rows"]
        self.assertEqual(self.evidence()["placements"], dict(unplaced_units=0, excess_units=0, orphan_lots=0))
        places[1]["inventory_id"] = 12
        report = self.evidence()
        self.assertEqual(report["stock"]["placed_units"], report["stock"]["recorded_units"])
        self.assertEqual(report["placements"], dict(unplaced_units=1, excess_units=1, orphan_lots=0))
        places[1]["inventory_id"] = 99
        self.assertEqual(self.evidence()["placements"], dict(unplaced_units=1, excess_units=0, orphan_lots=1))

    def test_full_capture_rejects_unknown_schema_before_reading_rows(self):
        fixture = example(interrupted=True)
        fixture["snapshot"] = identity(fixture["installation"])("snapshot", self.manifest["backup_id"])
        clients = ClientEvidence(**client_example(fixture, interrupted=True))
        reference = reference_example(self.sources, self.reviewed)
        self.sources["inventory_items"]["definition_sha256"] = digest("changed column")
        with self.assertRaises(ValueError):
            capture(self.read, installation=fixture["installation"], archive_sha256=fixture["archive_sha256"],
                    manifest=self.manifest, reviewed=self.reviewed, clients=clients, reference=reference)
        self.assertEqual(self.calls, {"probe": 1, "history": 1})

    def test_denied_or_truncated_session(self):
        for bad in ("", digest("observer"), digest("observer") + "\n" + encode(self.ledger)):
            with self.assertRaises(ValueError):
                self.evidence(lambda sql: bad)

    def test_changed_connection(self):
        def switched(sql):
            output = self.read(sql)
            if self.calls["probe"]:
                output = output.replace(digest("observer"), digest("different observer"))
            return output
        with self.assertRaises(ValueError):
            self.evidence(switched)
        self.assertEqual(sum(self.calls.values()), 2)

    def test_disallow_unverified_archives_and_inexact_counts(self):
        self.manifest["archive_verified"] = 1
        with self.assertRaises(ValueError):
            self.evidence()
        self.assertFalse(self.calls)
        self.manifest["archive_verified"] = True
        self.manifest["row_counts"]["public.schema_migrations"] = True
        with self.assertRaises(ValueError):
            self.evidence()
        self.manifest["row_counts"].pop("public.schema_migrations")
        with self.assertRaises(ValueError):
            self.evidence()

    def test_require_exact_independent_migration_checksums(self):
        self.reviewed = {"setup.sql": [digest("other")]}
        with self.assertRaises(ValueError):
            self.evidence()
        self.reviewed = {"setup.sql": "prefix" + digest("setup")}
        with self.assertRaises(ValueError):
            self.evidence()
        self.assertFalse(self.calls["probe"])

    def test_reject_truncated_or_duplicate_projections(self):
        rows = self.sources["inventory_items"]["rows"]
        rows.pop()
        with self.assertRaises(ValueError):
            self.evidence()
        rows.append(rows[0])
        with self.assertRaises(ValueError):
            self.evidence()

    def test_money_stock_and_custody_require_independent_agreement(self):
        for group, key in (("money", "line_price"), ("stock", "recorded_units"), ("custody", "picked")):
            values = self.controls[group]
            original = values[key]
            values[key] = {"61": "8.0000", "62": "0.0000"} if group == "money" else 0
            with self.subTest(group=group), self.assertRaises(ValueError):
                self.evidence()
            values[key] = original

    def test_same_row_count_does_not_mask_drift(self):
        self.reviewed["setup.sql"].append(digest("alternate"))
        for kind, old, new in (("parts", "Fiction-1", "changed"),
                               ("history", digest("setup"), digest("alternate")),
                               ("probe", self.sources["parts"]["definition_sha256"], digest("changed"))):
            self.calls.clear()

            def changed(sql):
                output = self.read(sql)
                return output.replace(old, new) if self.calls[kind] == 2 else output

            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.evidence(changed)
