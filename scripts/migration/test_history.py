"""Fictional source evidence for historical changes, recommendations and cache."""

from copy import deepcopy
import json
from unittest import TestCase
from uuid import NAMESPACE_URL, uuid5

from history import CACHE, CHANGES, FIELDS, RECOMMENDATIONS, stage_history

WHEN = "2025-02-01T09:00:00"
REMOTE = 2**63 - 1
CHANGE = dict(price_history_id=31, inventory_id=1, old_price=None,
              new_price="2.0010", changed_at=WHEN)
RECOMMENDATION = dict(
    smart_pricing_history_id=41, item_type="PART", item_no="Fiction-1", color_id=0, condition="U",
    currency_code="CAD", classification="ANCHOR", recommended_price="3.0000",
    previous_recommended_price="0.0000", recorded_at=WHEN, review_required=False,
    review_status="pending", reviewed_at=None,
)
OBSERVATION = dict(bl_inventory_id=REMOTE, quantity=4, last_refreshed_at=WHEN + "+01:00")
LOT = dict(inventory_id=1, item_type="PART", item_no="Fiction-1", color_id=0,
           condition="U", quantity=4, bl_inventory_id=REMOTE, price_currency="EUR")


def identify(name, value):
    return str(uuid5(NAMESPACE_URL, f"example/{name}/{value}"))


def sample():
    return deepcopy({"inventory_items": [LOT], CHANGES: [CHANGE],
                     RECOMMENDATIONS: [RECOMMENDATION], CACHE: [OBSERVATION]})


def flags(result):
    return {item["reason"] for item in result["exceptions"]}


class HistoryTests(TestCase):
    def stage(self, tables):
        original = deepcopy(tables)
        result = stage_history(tables, identify)
        self.assertEqual(tables, original)
        self.assertEqual(result, json.loads(json.dumps(result)))
        self.assertCountEqual(
            [row["source"] for row in result["rows"]],
            [identify(name, row[fields[0]]) for name, fields in FIELDS.items() for row in tables[name]],
        )
        return result

    def test_three_kinds_of_evidence_retain_exact_and_distinct_values(self):
        result = self.stage(sample())
        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["controls"], dict(
            price_changes=1, recommendations=1, cache_observations=1, matched_cache_rows=1,
            bound_lots=1, missing_cache_positive=0, missing_cache_zero=0, fenced_rows=0))
        change, suggestion, observation = result["rows"]
        self.assertTrue(all(row["disposition"] == "historical" for row in result["rows"]))
        self.assertIsNone(change["old_price"])
        self.assertEqual(change["new_price"], "2.0010")
        self.assertIsNone(change["currency"])
        self.assertEqual(suggestion["currency_code"], "CAD")
        self.assertEqual(suggestion["recommended_price"], "3.0000")
        self.assertEqual(suggestion["previous_recommended_price"], "0.0000")
        self.assertNotIn("lot", suggestion)
        self.assertEqual(change["lot"], observation["lot"])
        self.assertEqual(observation["bl_inventory_id"], str(REMOTE))
        self.assertEqual(observation["last_refreshed_at"], WHEN + "+01:00")

    def test_unmatched_history_survives_without_a_binding(self):
        tables = sample()
        tables["inventory_items"].clear()
        result = self.stage(tables)
        self.assertEqual(flags(result), {"unmatched_price_change", "unmatched_price_recommendation",
                                         "unmatched_cached_binding"})
        self.assertEqual(result["controls"]["fenced_rows"], 3)
        self.assertIsNone(result["rows"][-1]["lot"])
        self.assertIsNone(result["rows"][-1]["recorded_quantity"])

    def test_item_scope_does_not_choose_between_lots(self):
        tables = sample()
        tables["inventory_items"].append(dict(LOT, inventory_id=2, bl_inventory_id=None))
        self.assertEqual(self.stage(tables)["rows"][1]["matching_lots"], 2)
        for key, value in [("item_type", "SET"), ("item_no", "different"), ("condition", "N"),
                           ("color_id", None)]:
            changed = deepcopy(tables)
            changed[RECOMMENDATIONS][0][key] = value
            self.assertEqual(flags(self.stage(changed)), {"unmatched_price_recommendation"})

    def test_review_must_have_consistent_evidence(self):
        for changes, expected in [
            (dict(review_required=True), {"pending_price_review"}),
            (dict(review_status="dismissed"), {"inconsistent_price_review"}),
            (dict(reviewed_at=WHEN), {"inconsistent_price_review"}),
            (dict(review_status="approved", reviewed_at="2025-01-31T23:59:59"), {"inconsistent_price_review"}),
            (dict(review_required=True, review_status="approved", reviewed_at=WHEN), set()),
            (dict(review_required=True, review_status="dismissed", reviewed_at=WHEN), set()),
        ]:
            tables = sample()
            tables[RECOMMENDATIONS][0].update(changes)
            self.assertEqual(flags(self.stage(tables)), expected)

    def test_cache_is_only_historical_evidence(self):
        tables = sample()
        tables[CACHE][0]["quantity"] = 0
        result = self.stage(tables)
        self.assertEqual(flags(result), {"cached_quantity_difference"})
        self.assertEqual(result["rows"][-1]["recorded_quantity"], 4)
        self.assertEqual(result["rows"][-1]["quantity"], 0)
        tables["inventory_items"].append(dict(LOT, inventory_id=2))
        result = self.stage(tables)
        self.assertEqual(flags(result), {"ambiguous_cached_binding"})
        self.assertIsNone(result["rows"][-1]["lot"])
        self.assertEqual(result["controls"]["matched_cache_rows"], 0)

    def test_empty_and_partial_coverage_are_distinct(self):
        tables = sample()
        tables["inventory_items"].extend([dict(LOT, inventory_id=2, bl_inventory_id=91, quantity=0),
                                           dict(LOT, inventory_id=3, bl_inventory_id=92)])
        result = self.stage(tables)
        self.assertCountEqual(result["exceptions"], [
            dict(source=identify("inventory_items", 2), reason="missing_cached_binding_zero"),
            dict(source=identify("inventory_items", 3), reason="missing_cached_binding_positive")])
        self.assertEqual(result["controls"]["missing_cache_positive"], 1)
        tables[CACHE].clear()
        result = self.stage(tables)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["controls"]["missing_cache_positive"], 2)
        self.assertEqual(result["controls"]["missing_cache_zero"], 1)
        self.assertEqual(result["controls"]["matched_cache_rows"], 0)

    def test_scrambled_order_retains_distinct_identical_recommendations(self):
        tables = sample()
        tables[CHANGES].append(dict(CHANGE, price_history_id=32, old_price="0.0000", new_price="0.5001"))
        tables[RECOMMENDATIONS].append(dict(RECOMMENDATION, smart_pricing_history_id=42,
                                            recommended_price="99999999.9999"))
        tables[CACHE].append(dict(OBSERVATION, bl_inventory_id=4))
        before = self.stage(tables)
        for rows in tables.values():
            rows.reverse()
        self.assertEqual(self.stage(tables), before)
        self.assertEqual(before["controls"]["recommendations"], 2)

    def test_bad_evidence_and_unprojected_fields_are_rejected(self):
        for name, change in [
            (CHANGES, dict(new_price=0.2)), (CHANGES, dict(new_price="1000000.0000")),
            (CHANGES, dict(inventory_id=True)), (CHANGES, dict(changed_at=WHEN + "Z")),
            (CHANGES, dict(changed_by="never-echo")),
            (RECOMMENDATIONS, dict(request_payload="never-echo")),
            (RECOMMENDATIONS, dict(review_note="never-echo")),
            (RECOMMENDATIONS, dict(recommended_price="0.00001")),
            (RECOMMENDATIONS, dict(previous_recommended_price="100000000.0000")),
            (RECOMMENDATIONS, dict(review_required=1)), (RECOMMENDATIONS, dict(review_status="other")),
            (RECOMMENDATIONS, dict(condition="unknown")), (RECOMMENDATIONS, dict(currency_code="CAD ")),
            (RECOMMENDATIONS, dict(color_id=False)), (CACHE, dict(bl_inventory_id=REMOTE + 1)),
            (CACHE, dict(quantity=-1)), (CACHE, dict(last_refreshed_at=WHEN)),
        ]:
            tables = sample()
            tables[name][0].update(change)
            with self.assertRaises(ValueError) as error:
                stage_history(tables, identify)
            self.assertNotIn("never-echo", str(error.exception))

    def test_reject_duplicate_and_missing_streams(self):
        for stream in FIELDS:
            tables = sample()
            tables[stream].append(dict(tables[stream][0]))
            with self.assertRaises(ValueError):
                stage_history(tables, identify)
            del tables[stream]
            with self.assertRaises(ValueError):
                stage_history(tables, identify)
