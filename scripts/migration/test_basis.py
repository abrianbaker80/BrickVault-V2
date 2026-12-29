"""Fictional cost and paid-value controls for nonposting openings."""

from copy import deepcopy
from decimal import Decimal, localcontext
import unittest

from basis import opening_basis
from examples import example, uid
from snapshot import encode, rehearse


def stock_case(quantity, counts, *, cost="0.3333", paid="0.01"):
    lot = dict(source=uid(1), quantity=quantity, bl_inventory_id="500",
               money=dict(cost_per_unit=cost, price_paid=paid, price_currency="CAD", cost_currency=None,
                          cost_basis="unknown" if cost is None else "legacy_possibly_weighted"))
    positions = [dict(source=uid(10 + i), lot=lot["source"], quantity=n) for i, n in enumerate(counts)]
    return dict(stock=dict(lots=[lot], placements=positions))


class OpeningBasisTests(unittest.TestCase):
    def balanced(self, logical):
        before = deepcopy(logical)
        layers = opening_basis(logical)
        self.assertEqual(logical, before)
        self.assertEqual([row["lot"] for row in layers], sorted(r["source"] for r in logical["stock"]["lots"]))
        for row in layers:
            self.assertEqual(sum(p["quantity"] for p in row["splits"]), row["quantity"])
            self.assertTrue(all(p["quantity"] > 0 for p in row["splits"]))
            for unit, total in (("unit_cost", "extended_cost"), ("paid_unit", "paid_value")):
                if row[unit] is None:
                    self.assertIsNone(row[total])
                    self.assertTrue(all(p[total] is None for p in row["splits"]))
                else:
                    expected = Decimal(row[unit]) * row["quantity"]
                    self.assertEqual(Decimal(row[total]), expected)
                    self.assertEqual(sum(Decimal(p[total]) for p in row["splits"]), expected)
        return layers

    def test_rehearsals_keep_holds_and_packing_out_of_opening_cost(self):
        reports = [rehearse(encode(example(interrupted=i)).encode()) for i in (False, True)]
        ordinary, interrupted = [r["logical"] for r in reports]
        layers = self.balanced(ordinary)
        self.assertEqual(layers, self.balanced(interrupted))
        self.assertEqual(sum(r["quantity"] for r in layers if r["cost_basis"] == "unknown"), 2)
        self.assertTrue(all(row["cost_currency"] is None for row in layers))
        weighted, = [r for r in layers if r["cost_basis"] == "legacy_possibly_weighted"]
        self.assertEqual((weighted["quantity"], weighted["unit_cost"], weighted["extended_cost"]),
                         (3, "1.2320", "3.6960"))
        self.assertEqual((weighted["paid_unit"], weighted["paid_value"], weighted["paid_currency"]),
                         ("1.23", "3.69", "CAD"))
        self.assertCountEqual([p["extended_cost"] for p in weighted["splits"]], ["2.4640", "1.2320"])
        ordinary["stock"]["lots"].reverse()
        ordinary["stock"]["placements"].reverse()
        self.assertEqual(layers, self.balanced(ordinary))

    def test_split_below_one_cent_keeps_all_four_places(self):
        row, = self.balanced(stock_case(3, [1, 2, 0], cost="0.0015"))
        self.assertEqual(row["placement_state"], "balanced")
        self.assertEqual(row["extended_cost"], "0.0045")
        self.assertEqual(row["splits"], [
            dict(placement=uid(10), quantity=1, extended_cost="0.0015", paid_value="0.01"),
            dict(placement=uid(11), quantity=2, extended_cost="0.0030", paid_value="0.02"),
        ])

    def test_paid_currency_does_not_supply_missing_cost(self):
        row, = self.balanced(stock_case(2, [2], cost=None, paid="2"))
        self.assertEqual((row["paid_currency"], row["paid_value"]), ("CAD", "4.00"))
        self.assertEqual(row["cost_basis"], "unknown")
        self.assertIsNone(row["cost_currency"])
        row, = self.balanced(stock_case(2, [2], cost="0", paid=None))
        self.assertEqual((row["unit_cost"], row["extended_cost"]), ("0", "0.0000"))
        self.assertEqual(row["cost_basis"], "legacy_possibly_weighted")
        self.assertIsNone(row["paid_value"])

    def test_zero_binding_never_fabricates_a_position(self):
        for counts, state in (([], "balanced"), ([0], "balanced"), ([9], "overplaced")):
            row, = self.balanced(stock_case(0, counts))
            self.assertEqual((row["lot"], row["placement_state"], row["splits"]), (uid(1), state, []))
            self.assertEqual((row["extended_cost"], row["paid_value"]), ("0.0000", "0.00"))

    def test_missing_placement_preserves_exact_unassigned_amount(self):
        row, = self.balanced(stock_case(5, [2]))
        self.assertEqual(row["placement_state"], "unlocated")
        self.assertEqual(row["splits"], [
            dict(placement=uid(10), quantity=2, extended_cost="0.6666", paid_value="0.02"),
            dict(placement=None, quantity=3, extended_cost="0.9999", paid_value="0.03"),
        ])
        row, = self.balanced(stock_case(5, [], cost=None))
        self.assertEqual(row["placement_state"], "unlocated")
        self.assertEqual(row["splits"], [dict(placement=None, quantity=5, extended_cost=None, paid_value="0.05")])

    def test_conflicting_bins_never_force_an_arbitrary_reduction(self):
        row, = self.balanced(stock_case(3, [3, 2]))
        self.assertEqual(row["placement_state"], "overplaced")
        self.assertEqual(row["splits"], [dict(placement=None, quantity=3, extended_cost="0.9999", paid_value="0.03")])

    def test_largest_values_do_not_depend_on_decimal_context_or_fit_in_int64(self):
        logical = stock_case(2147483647, [2147483646, 1], cost="999999.9999", paid="9999999999.99")
        row, = self.balanced(logical)
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(opening_basis(logical), [row])
        self.assertEqual(row["paid_value"], "21474836469978525163.53")
        self.assertEqual(row["splits"][1]["extended_cost"], "999999.9999")

    def test_duplicate_or_orphan_rows_and_invalid_quantities_are_rejected(self):
        for action in (
            lambda s: s["lots"].append(dict(s["lots"][0])),
            lambda s: s["placements"].append(dict(s["placements"][0])),
            lambda s: s["placements"][0].update(lot=uid(90)),
            lambda s: s["lots"][0].update(quantity=True),
            lambda s: s["placements"][0].update(quantity=-1),
        ):
            logical = stock_case(2, [2])
            action(logical["stock"])
            with self.assertRaises(ValueError):
                opening_basis(logical)

    def test_invalid_amounts_and_unsupported_provenance_cannot_be_rounded_or_inferred(self):
        for change in (dict(cost_per_unit="0.00001"), dict(price_paid="0.015"), dict(cost_per_unit=1.2),
                       dict(price_paid="1e3"), dict(price_paid="-1"), dict(cost_currency="CAD"),
                       dict(cost_basis="unknown"), dict(price_currency="ZZ"), dict(price_paid="10000000000")):
            logical = stock_case(2, [2])
            logical["stock"]["lots"][0]["money"].update(change)
            with self.assertRaises(ValueError):
                opening_basis(logical)
