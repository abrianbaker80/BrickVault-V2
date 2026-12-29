"""Explicit owner costs must never rewrite source amounts or follow a later receipt."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from examples import delta_example, example, history_and_pending, uid
from opening import opening_plan
from opening_costs import OpeningDecision, cost_report, proposed_decision
from reconciliation import reconciliation_report
from rehearse import main
from snapshot import decode, digest, encode, identity
from test_delta import raw, updated


def pinned(data):
    return OpeningDecision(data=data, expected_sha256=sha256(data).hexdigest())


def declare(plan, scope="all_listed", rate="0.003"):
    return pinned(proposed_decision(plan, scope=scope, unit_cost=rate))


class OpeningCostTests(TestCase):
    def test_one_rate_per_opening_unit_across_claims_missing_zero_and_recorded_costs(self):
        bundle = example(interrupted=True)
        bundle["sources"]["inventory_items"]["rows"][1]["cost_per_unit"] = "0.0000"
        data = raw(updated(bundle, "inventory_items"))
        plan = opening_plan(data)
        before = deepcopy(plan)
        decision = declare(plan, rate="0.001")
        report = cost_report(plan, decision)
        self.assertEqual(plan, before)
        self.assertEqual(cost_report(opening_plan(data), decision), report)
        self.assertEqual(report["controls"]["declared_amount"], "0.005")
        self.assertEqual(report["controls"]["declared_units"], 5)
        self.assertEqual(report["controls"]["legacy_units"], {"recorded": 4, "unknown": 1})
        self.assertEqual(report["controls"]["unknown_units"], 0)
        self.assertEqual(report["currency"], "USD")
        self.assertEqual(sorted(r["extended_cost"] for r in report["positions"]), ["0.001"] * 3 + ["0.002"])
        self.assertEqual({r["legacy_unit_cost"] for r in report["positions"]}, {"1.2320", "0.0000", None})
        self.assertTrue(all(r["unit_cost"] == "0.001" for r in report["positions"]))
        self.assertEqual(len(plan["claims"]), 2)
        self.assertFalse(any(v for k, v in report.items() if k.endswith("_allowed")))
        self.assertFalse(report["live_visibility_verified"])
        self.assertNotIn("Fiction-1", encode(report))
        self.assertNotIn("CAD", encode(report))

    def test_parts_only_leaves_other_stock_separate(self):
        plan = opening_plan(raw(example()))
        result = cost_report(plan, declare(plan, scope="parts"))
        self.assertEqual(result["controls"]["declared_amount"], "0.009")
        self.assertEqual(result["controls"]["unknown_units"], 2)
        self.assertEqual(result["controls"]["excluded_units"], {"other_item_type": 2})
        unpriced = [r for r in result["positions"] if r["basis"] == "source_only"]
        self.assertEqual(len(unpriced), 2)
        self.assertTrue(all(r["unit_cost"] is None and r["extended_cost"] is None for r in unpriced))

    def test_ambiguous_and_unbound_lots_cannot_inherit_a_declaration(self):
        bundle = example()
        lots = bundle["sources"]["inventory_items"]["rows"]
        lots[2]["bl_inventory_id"] = lots[1]["bl_inventory_id"]
        plan = opening_plan(raw(updated(bundle, "inventory_items")))
        result = cost_report(plan, declare(plan))
        self.assertEqual(result["controls"]["excluded_units"], {"ambiguous_binding": 2})
        self.assertEqual(result["controls"]["declared_units"], 3)
        lots[1]["bl_inventory_id"] = None
        plan = opening_plan(raw(updated(bundle, "inventory_items")))
        result = cost_report(plan, declare(plan))
        self.assertEqual(result["controls"]["excluded_units"], {"unbound": 1})
        self.assertEqual(result["controls"]["declared_units"], 4)
        lots[0]["bl_inventory_id"] = None
        with self.assertRaises(ValueError):
            declare(opening_plan(raw(updated(bundle, "inventory_items"))), scope="parts")

    def test_cache_is_observation_only_and_zero_lots_do_not_gain_units(self):
        bundle = example()
        for name, entries in history_and_pending().items():
            bundle["sources"][name].update(rows=entries, count=len(entries), checksum=digest(entries))
        lots = bundle["sources"]["inventory_items"]["rows"]
        lots[2]["quantity"] = 0
        bundle["sources"]["inventory_locations"]["rows"][-1]["quantity"] = 0
        plan = opening_plan(raw(updated(bundle, "inventory_items", "inventory_locations")))
        result = cost_report(plan, declare(plan))
        self.assertEqual(result["controls"]["declared_lots"], 2)
        self.assertEqual(result["controls"]["declared_units"], 4)
        self.assertEqual(result["controls"]["cache_comparison_units"], {"different": 3, "same": 1})
        self.assertNotIn(identity(uid(100))("inventory_items", 13), encode(result))

    def test_later_cache_observation_cannot_corroborate_the_opening(self):
        bundle = example()
        stream = "bricklink_store_inventory_cache"
        entries = history_and_pending()[stream]
        for row in entries:
            row.update(last_refreshed_at="2030-01-01T00:00:00Z", quantity=3 if row["bl_inventory_id"] == 999 else 1)
        bundle["sources"][stream].update(rows=entries, count=len(entries), checksum=digest(entries))
        plan = opening_plan(raw(bundle))
        result = cost_report(plan, declare(plan))
        self.assertEqual(result["controls"]["cache_comparison_units"], {"after_capture": 5})
        self.assertEqual(result["controls"]["declared_amount"], "0.015")

    def test_unlocated_units_keep_value_without_establishing_a_bin(self):
        bundle = example()
        bundle["sources"]["inventory_locations"]["rows"][1]["quantity"] = 0
        plan = opening_plan(raw(updated(bundle, "inventory_locations")))
        result = cost_report(plan, declare(plan))
        self.assertEqual(result["controls"]["declared_amount"], "0.015")
        unlocated, = [p for p in result["positions"] if p["placement"] is None]
        self.assertIsNone(unlocated["location_id"])
        self.assertEqual(unlocated["quantity"], result["controls"]["unresolved_placement_units"])

    def test_reject_stale_capture_changed_quantity_or_later_placement_at_same_listing(self):
        first = example()
        decision = declare(opening_plan(raw(first)))
        changed = deepcopy(first)
        changed["sources"]["inventory_items"]["rows"][0]["quantity"] += 1
        moved = deepcopy(first)
        for i, units in enumerate((1, 2)):
            moved["sources"]["inventory_locations"]["rows"][i]["quantity"] = units
        for other in (delta_example(), updated(changed, "inventory_items"), updated(moved, "inventory_locations")):
            later = opening_plan(raw(other))
            with self.assertRaises(ValueError):
                cost_report(later, decision)
        plan = opening_plan(raw(first))
        plan["positions"][0]["quantity"] = 99
        with self.assertRaises(ValueError):
            cost_report(plan, decision)

    def test_digest_and_exact_scope_are_required(self):
        plan = opening_plan(raw(example()))
        valid = declare(plan)
        for value in (0.001, 1, None, False, "1.0001", "0.000", "1", " 0.001", "0.1", "-0.001"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                declare(plan, rate=value)
        for key, value in (("currency", "CAD"), ("declared_units", True), ("scope", "future"),
                           ("installation", uid(999)), ("input_sha256", "a" * 64), ("eligible_sha256", "b" * 64),
                           ("declared_amount", "0.016"), ("extra", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                cost_report(plan, pinned(raw(valid.read() | {key: value})))
        with self.assertRaises(ValueError):
            cost_report(plan, OpeningDecision(data=valid.data, expected_sha256="0" * 64))
        with self.assertRaises(ValueError):
            cost_report(plan, pinned(valid.data + b"\n"))

    def test_operator_report_only_prices_the_approved_later_opening(self):
        a, b = raw(example()), raw(delta_example())
        baseline = reconciliation_report(a, b)
        result = reconciliation_report(a, b, opening_cost=declare(opening_plan(b)))
        summary = result["later"].pop("opening_cost")
        self.assertEqual(result, baseline)
        self.assertEqual(summary["controls"]["declared_amount"], "0.012")
        self.assertNotIn("positions", summary)
        with self.assertRaises(ValueError):
            reconciliation_report(a, b, opening_cost=declare(opening_plan(a)))

    def test_command_requires_separate_pin_and_preserves_original_output(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            source, candidate, target, bad = (Path(tmp) / x for x in ("input", "terms", "positions", "bad"))
            source.write_bytes(raw(example()))
            self.assertEqual(main(["cost-proposal", str(source), str(candidate),
                                   "--scope", "all_listed", "--unit-cost", "0.003"]), 2)
            base = ["cost-schedule", str(source), "--opening-decision", str(candidate)]
            self.assertEqual(main(base + [str(bad)]), 1)
            self.assertEqual(main(base + [str(bad), "--decision-sha256", "0" * 64]), 1)
            self.assertFalse(bad.exists())
            args = base + [str(target), "--decision-sha256", sha256(candidate.read_bytes()).hexdigest()]
            self.assertEqual(main(args), 2)
            saved = target.read_bytes()
            self.assertEqual(decode(saved)["controls"]["declared_amount"], "0.015")
            self.assertEqual(main(args), 1)
            self.assertEqual(target.read_bytes(), saved)
