"""Offline branch evidence. The catch-up rehearsal also exercises real SQL."""

from unittest import TestCase
from unittest.mock import Mock, patch

from effect_boundary import GATES, SCHEMA, SHIPMENT_DELTAS, TABLES, assess, capture, check_shipment
from snapshot import encode


def sample(timestamp):
    counts = {"schema_version": SCHEMA, "fulfillment_bin_revisions": 0, "purchases": 2,
              "opening_stock_admissions": 0, "opening_pick_events": 0, "opening_handoffs": 0,
              "opening_count_events": 0, "opening_recount_targets": 0, "opening_recount_resolutions": 0,
              "opening_reservations": 0}
    return {"captured_us": timestamp, "schema_ok": True, "lineage": "a" * 64,
            "purchases": {"sold": [4, "d" * 64], "other": [4, "e" * 64]}, "bin_revisions": [],
            "facts": {name: [counts.get(name, 1), "b" * 64] for name in TABLES},
            "gates": dict.fromkeys([*GATES, "publisher"], 0)}


class EffectBoundaryTests(TestCase):
    def check_preserved(self, before, after):
        result = assess(before, after)
        self.assertEqual(result["branch"], "preserve")
        self.assertFalse(result["publish_allowed"])
        self.assertTrue(result["reasons"])
        return result

    def test_clean_ordered_evidence_is_only_a_catch_up_rehearsal(self):
        before, after = sample(1), sample(2)
        result = assess(before, after)
        self.assertEqual(result["branch"], "catch_up")
        self.assertFalse(result["publish_allowed"])
        self.assertEqual(result["changed"], [])
        self.assertEqual(result["reasons"], [])
        self.check_preserved(before, before)
        self.check_preserved(after, before)
        after["lineage"] = "d" * 64
        self.check_preserved(before, after)

    def test_same_count_changes_include_reads_financial_decisions_and_custody(self):
        before, after = sample(1), sample(2)
        changed = ["sim_order_scans", "financial_settlement_entries", "fulfillment_movements",
                   "opening_claims", "deliveries", "sim_publication_events", "sim_marketplace_calls"]
        for name in changed:
            after["facts"][name][1] = "c" * 64
        self.assertEqual(self.check_preserved(before, after)["changed"], sorted(changed))

    def test_storage_rules_historical_identities_and_build_plans_are_business_records(self):
        for table in ("storage_policies", "storage_bins", "storage_items", "storage_catalog_history", "build_project_revisions", "project_custody", "project_custody_exceptions",
                      "project_consumptions", "project_consumption_inputs", "project_outputs", "project_output_transfers",
                      "project_output_inspections", "project_output_dispositions", "project_opening_links",
                      "project_opening_reservations", "project_opening_consumption_inputs", "finished_draft_events", "finished_ownership_events", "finished_shipments", "finished_returns",
                      "stock_build_holds", "stock_build_hold_releases", "sim_customer_demand_events"):
            with self.subTest(table=table):
                before, after = sample(1), sample(2)
                after["facts"][table][1] = "c" * 64
                result = self.check_preserved(before, after)
                self.assertEqual(result["reasons"], ["ledger_changed"])
                self.assertEqual(result["changed"], [table])

    def test_changed_cost_declaration_alone_requires_preserving_the_ledger(self):
        before, after = sample(1), sample(2)
        after["facts"]["opening_cost_declarations"][1] = "c" * 64
        result = self.check_preserved(before, after)
        self.assertEqual(result["reasons"], ["ledger_changed"])
        self.assertEqual(result["changed"], ["opening_cost_declarations"])

    def test_opening_stock_requires_zero_admissions_at_both_ends(self):
        self.check_zero_activity("opening_stock_admissions")

    def test_opening_stock_requires_zero_pick_events_at_both_ends(self):
        self.check_zero_activity("opening_pick_events")

    def test_opening_stock_requires_zero_handoffs_at_both_ends(self):
        self.check_zero_activity("opening_handoffs")

    def test_opening_stock_requires_zero_count_events_at_both_ends(self):
        self.check_zero_activity("opening_count_events")

    def test_opening_reservations_require_preservation(self):
        self.check_zero_activity("opening_reservations")

    def test_opening_recount_targets_and_resolutions_require_preservation(self):
        for name in ("opening_recount_targets", "opening_recount_resolutions"):
            with self.subTest(name=name):
                self.check_zero_activity(name)

    def check_zero_activity(self, name):
        before, after = sample(1), sample(2)
        after["facts"][name][0] = after["gates"][name] = 1
        self.assertEqual(self.check_preserved(before, after)["changed"], [name])
        before["facts"][name][0] = before["gates"][name] = 1
        matching = self.check_preserved(before, after)
        self.assertEqual(matching["changed"], [])
        self.assertEqual(matching["reasons"], ["baseline_not_clear", "current_not_clear"])
        self.assertEqual(self.check_preserved(before, sample(2))["changed"], [name])
        # Gate totals and the signed row counts have to agree.
        before["gates"][name] = after["gates"][name] = 0
        self.assertEqual(self.check_preserved(before, after)["reasons"], ["incomplete_or_unsupported_evidence"])

    def test_only_the_reconciled_shipment_fits_the_fictional_projection(self):
        before, after = sample(1), sample(2)
        after["gates"].update(dispatches=3, write_calls=3)
        proof = dict(source=dict(purchaseId="sold"), basis=dict(purchaseRevision=7),
                     custody=dict(events=[dict(id=key) for key in ("handoff", "pack", "pick")]))
        after["bin_revisions"] = [["sold", "pick", 5], ["sold", "pack", 6], ["sold", "handoff", 7]]
        after["purchases"]["sold"][0] = 7
        for name, count in dict(SHIPMENT_DELTAS, fulfillment_dispatch_events=12).items():
            after["facts"][name][0] += count
            after["facts"][name][1] = "f" * 64

        def verify():
            return check_shipment(before, after, proof)

        self.assertEqual(verify()["branch"], "preserve")
        for key, row in (("sold", [7, "a" * 64]), ("sold", [6, "d" * 64]), ("other", [5, "e" * 64])):
            with self.subTest(key=key), patch.dict(after["purchases"], {key: row}):
                with self.assertRaises(ValueError):
                    verify()
        with patch.dict(after, bin_revisions=list(reversed(after["bin_revisions"]))):
            with self.assertRaises(ValueError):
                verify()
        for name in ("financial_settlement_entries", "stock_loss_postings", "fulfillment_refund_reviews",
                     "sim_publication_intents", "deliveries", "placement_transfers", "opening_cost_declarations",
                     "opening_stock_admissions", "opening_pick_events", "opening_handoffs", "opening_count_events",
                     "opening_recount_targets", "opening_recount_resolutions", "opening_reservations"):
            with self.subTest(name=name), patch.dict(after["facts"], {name: [1, "f" * 64]}):
                with self.assertRaises(ValueError):
                    verify()
        for key in ("pending_dispatches", "pending_writes", "publisher"):
            with self.subTest(key=key), patch.dict(after["gates"], {key: 1}):
                with self.assertRaises(ValueError):
                    verify()
        for name in SHIPMENT_DELTAS:
            with self.subTest(name=name), patch.dict(after["facts"], {name: [99, "a" * 64]}):
                with self.assertRaises(ValueError):
                    verify()

    def test_no_in_flight_work_or_send_history_at_either_end(self):
        for gate in ("pending_writes", "write_calls", "pending_calls", "pending_dispatches",
                     "dispatches", "publications", "pricing_sends", "publisher", "active_jobs",
                     "station_jobs", "pending_orders", "pending_inventory"):
            with self.subTest(gate=gate):
                before, after = sample(1), sample(2)
                before["gates"][gate] = after["gates"][gate] = 1
                result = self.check_preserved(before, after)
                self.assertEqual(result["changed"], [])
                self.assertEqual(result["before"][gate], 1)
                self.check_preserved(before, sample(2))
                self.check_preserved(sample(1), after)

    def test_matching_outdated_or_future_schemas_require_preservation(self):
        for version in (*range(41, SCHEMA), SCHEMA + 1):
            with self.subTest(version=version):
                before, after = sample(1), sample(2)
                for data in (before, after):
                    data["facts"]["schema_version"] = [version, "e" * 64]
                self.check_preserved(before, after)

    def test_matching_incomplete_samples_do_not_count_as_agreement(self):
        for mutate in (
                lambda data: data.update(schema_ok=False),
                lambda data: data["facts"].pop("fulfillment_events"),
                lambda data: data["facts"].update(new_table=[0, "d" * 64]),
                lambda data: data["facts"].pop("opening_cost_declarations"),
                lambda data: data["facts"].pop("opening_stock_admissions"),
                lambda data: data["gates"].pop("opening_stock_admissions"),
                lambda data: data["facts"].pop("opening_pick_events"),
                lambda data: data["gates"].pop("opening_pick_events"),
                lambda data: data["facts"].pop("opening_handoffs"),
                lambda data: data["gates"].pop("opening_handoffs"),
                lambda data: data["facts"].pop("opening_count_events"),
                lambda data: data["gates"].pop("opening_count_events"),
                lambda data: data["facts"].pop("opening_recount_targets"),
                lambda data: data["gates"].pop("opening_recount_targets"),
                lambda data: data["facts"].pop("opening_recount_resolutions"),
                lambda data: data["gates"].pop("opening_recount_resolutions"),
                lambda data: data["facts"].pop("opening_reservations"),
                lambda data: data["gates"].pop("opening_reservations"),
                lambda data: data["facts"].update(offers=[1, "bad"]),
                lambda data: data["gates"].pop("pending_writes"),
                lambda data: data["gates"].update(write_calls=False)):
            before, after = sample(1), sample(2)
            mutate(before)
            mutate(after)
            self.check_preserved(before, after)
        self.check_preserved(None, sample(2))

    @patch("effect_boundary.publication_status", return_value={"status": "disabled"})
    @patch("effect_boundary.Instance")
    def test_capture_binds_workspace_and_database_without_disclosing_identifiers(self, reload_instance, status):
        lab = Mock(gateway_bind="127.0.0.1", port=20480, database="fictional", config={"id": "a" * 32})
        reload_instance.return_value = lab
        data = sample(1)
        del data["lineage"], data["gates"]["publisher"]
        data.update(database=lab.database, database_oid=42, relation_oids=list(range(1, len(TABLES) + 3)))
        lab.sql.return_value = encode(data)
        baseline = capture(lab)
        lab.sql.assert_called_once()
        self.assertEqual(lab.sql.call_args.kwargs, {"role": "bv_migrator"})
        self.assertIn("REPEATABLE READ READ ONLY", lab.sql.call_args.args[0])
        self.assertIn(f"generate_series(1,{SCHEMA})", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.project_outputs t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.project_output_transfers t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.project_output_inspections t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.project_output_dispositions t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.finished_draft_events t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.finished_ownership_events t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.finished_shipments t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.finished_returns t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.project_opening_links t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.project_opening_reservations t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.project_opening_consumption_inputs t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.sim_customer_demand_events t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.opening_cost_declarations t", lab.sql.call_args.args[0])
        self.assertNotIn("opening_cost_layers", TABLES)
        self.assertNotIn("opening_cost_balances", TABLES)
        self.assertNotIn("opening_claim_assignments", TABLES)
        self.assertNotIn("opening_position_custody", TABLES)
        self.assertNotIn("opening_fulfillment_sources", TABLES)
        self.assertNotIn("opening_fulfillment_basis", TABLES)
        self.assertIn("FROM brickvault.opening_stock_admissions t", lab.sql.call_args.args[0])
        self.assertNotIn("opening_stock_candidates", TABLES)
        self.assertNotIn("physical_stock_positions", TABLES)
        self.assertIn("FROM brickvault.opening_pick_events t", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.opening_count_events t", lab.sql.call_args.args[0])
        self.assertIn("'opening_count_events',(SELECT count(*) FROM brickvault.opening_count_events)", lab.sql.call_args.args[0])
        self.assertIn("FROM brickvault.opening_reservations t", lab.sql.call_args.args[0])
        self.assertIn("'opening_reservations',(SELECT count(*) FROM brickvault.opening_reservations)", lab.sql.call_args.args[0])
        self.assertNotIn("opening_reservation_evidence", TABLES)
        for view in ("opening_pick_sources", "opening_pick_balances", "opening_stock_scopes", "opening_pick_history",
                     "opening_count_history", "opening_count_state", "opening_count_shortages", "opening_demand_proof"):
            self.assertNotIn(view, TABLES)
        self.assertNotIn(lab.database, encode(baseline))
        self.assertNotIn(lab.config["id"], encode(baseline))
        lab.config["workspaceId"] = "c" * 32
        data.update(captured_us=2)
        lab.sql.return_value = encode(data)
        self.check_preserved(baseline, capture(lab))
        del lab.config["workspaceId"]
        data.update(database_oid=43)
        lab.sql.return_value = encode(data)
        self.check_preserved(baseline, capture(lab))
        lab.gateway_bind = "0.0.0.0"
        with self.assertRaises(ValueError):
            capture(lab)
        self.assertEqual(lab.sql.call_count, 3)
