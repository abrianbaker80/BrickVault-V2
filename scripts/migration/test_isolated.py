"""Check the restricted restore boundary without external data or credentials."""

from hashlib import sha256
from unittest import TestCase

from client_evidence import ClientEvidence
from client_example import client_example
from examples import example
from isolated import _project
from probe import IndividualHistory, read_probe
from snapshot import LEGACY_RESTORED, FIELDS, digest, encode, rehearse
from source_map import CLIENTS
from test_schema_reference import reference_example
from test_snapshot import rows, update


class RestoreTests(TestCase):
    def test_individual_migrations_require_complete_reviewed_history(self):
        sha = digest("reviewed SQL")
        reviewed = {"one.sql": [sha], "two.sql": [sha]}
        valid = [["one.sql", True, sha], ["two.sql", True, sha]]
        history = IndividualHistory(valid, reviewed)
        self.assertEqual(history.checksum, IndividualHistory(valid[::-1], reviewed).checksum)
        for records in ([], valid[:1], [valid[0], valid[0]], [valid[0], ["two.sql", False, sha]],
                        [valid[0], ["two.sql", True, digest("changed")]],
                        [valid[0], ["other.sql", True, sha]]):
            with self.assertRaises(ValueError):
                IndividualHistory(records, reviewed)

    def test_a_missing_fresh_install_baseline_needs_a_matching_ledger_and_probe(self):
        bundle = example()
        sources = bundle["sources"]
        del sources["schema_baselines"]
        sha = digest("example")
        reviewed = {"one.sql": [sha]}
        history = IndividualHistory([["one.sql", True, sha]], reviewed)
        sources["schema_migrations"].update(count=1, checksum=history.checksum)
        bundle.update(format=LEGACY_RESTORED, migration_sha256=history.checksum)
        inputs = client_example(bundle)

        def attach_clients():
            clients = ClientEvidence(**inputs)
            coverage, journals = clients.projection(bundle)
            sources.update(journals)
            bundle["client_sha256"] = digest(coverage)
            return clients

        clients = attach_clients()
        bundle["schema_sha256"] = digest({k: v["definition_sha256"] for k, v in sources.items()})
        records = [dict(source=k, key=r["key"], definition_sha256=r["definition_sha256"], count=r["count"])
                   for k, r in sources.items() if k not in CLIENTS]
        probe = "\n".join(map(encode, [
            dict(server_version=180000, read_only=True, isolation="repeatable read"),
            *records, dict(relations=len(records)),
        ])).encode()
        with self.assertRaises(ValueError):
            read_probe(probe)
        reference = reference_example(sources, reviewed)
        bundle["reference_sha256"] = reference.checksum
        bundle["probe_sha256"] = sha256(probe).hexdigest()
        args = dict(history=history, probe_data=probe, clients=clients, capture_sha256=digest(bundle),
                    reference=reference)
        ok = rehearse(encode(bundle).encode(), **args)
        self.assertIn("schema_baselines", ok["evidence"]["absent"])
        for bad in (None, "2026-01-02T12:00:00", "2026-01-05T09:00:00Z"):
            sources["client_inventory"]["observed_at"] = bad
            with self.assertRaises(ValueError):
                rehearse(encode(bundle).encode(), **(args | dict(capture_sha256=digest(bundle))))
        inputs["receipt"]["profiles"][0]["after_at"] = "2026-01-02T10:00:25Z"
        args["clients"] = attach_clients()
        args["capture_sha256"] = digest(bundle)
        later = rehearse(encode(bundle).encode(), **args)
        self.assertNotEqual(later["input_sha256"], ok["input_sha256"])
        self.assertEqual(later["logical_sha256"], ok["logical_sha256"])
        for change in (dict(probe_data=None), dict(history=None), dict(approved_schema=sha),
                       dict(clients=None), dict(clients=clients), dict(reference=None),
                       dict(reference=reference.schema_sha256)):
            with self.assertRaises(ValueError):
                rehearse(encode(bundle).encode(), **(args | change))
        sources["schema_migrations"]["checksum"] = sha
        args["capture_sha256"] = digest(bundle)
        with self.assertRaises(ValueError):
            rehearse(encode(bundle).encode(), **args)

    def test_closed_projection_omits_sensitive_columns(self):
        queries = []
        for name in FIELDS.keys() - CLIENTS:
            _project(lambda sql: queries.append(sql) or "", name)
        text = " ".join(queries)
        for marker in ("buyer_email", "buyer_name", "tracking_number", "notes", "remarks",
                       "bricklink_description", "request_payload AS", "response_payload AS", "SELECT *"):
            self.assertNotIn(marker, text)
        with self.assertRaises(ValueError):
            _project(lambda _: "", "other")

    def test_empty_archived_placement_is_preserved_without_overstating_exposure(self):
        source = example()
        rows(source, "locations").append(dict(rows(source, "locations")[0],
                                               location_id=23, is_archived=True, location_code="RETIRED"))
        rows(source, "inventory_locations").append(dict(rows(source, "inventory_locations")[0],
                                                        inventory_location_id=35, location_id=23,
                                                        is_primary=False, quantity=0))
        for stream in ("locations", "inventory_locations"):
            update(source, stream)
        result = rehearse(encode(source).encode())["logical"]
        self.assertEqual(len(result["stock"]["placements"]), 5)
        self.assertEqual(result["exceptions"], [])
        rows(source, "inventory_locations")[-1]["quantity"] = 1
        update(source, "inventory_locations")
        source["controls"]["stock"]["placed_units"] += 1
        flagged = rehearse(encode(source).encode())["logical"]["exceptions"]
        self.assertIn("unavailable_location", {issue["reason"] for issue in flagged})
