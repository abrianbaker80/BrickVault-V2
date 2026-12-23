"""The installed catch-up comparison must reject errors hidden by aggregate totals."""

from copy import deepcopy
from unittest import TestCase

from batch_opening import match_claims, match_cost_layers


class BatchOpeningTests(TestCase):
    def setUp(self):
        self.expected = [[str(80000+i), str(90000+i), f"Training-{i}", f"B-{i:04d}", 16, 2] for i in range(41, 101)]

    def test_order_independent_but_no_missing_or_repeated_order(self):
        match_claims(self.expected, list(reversed(self.expected)))
        for actual in (self.expected[1:], self.expected[:-1] + self.expected[:1]):
            with self.assertRaises(ValueError):
                match_claims(self.expected, actual)

    def test_shipment_preserves_fractional_cost_and_reservations_do_not_double_count(self):
        layers = [dict(position_id=i, lot=i, placement=i, location_id="bin", quantity=3,
                       basis="owner_declared", unit_cost="0.001", extended_cost="0.003") for i in (1, 2)]
        rows = [[2, 2, 2, "bin", 3, 0, 2], [1, 1, 1, "bin", 2, 1, 1]]
        self.assertEqual(match_cost_layers(layers, rows),
                         dict(units=6, shipped=1, remaining=5, reserved=3, opening_cost="0.006",
                              remaining_cost="0.005", shipped_cost="0.001", reserved_cost="0.003"))
        for field, value in enumerate((1, 1, 1, "other", 4, 1, 4)):
            changed = deepcopy(rows)
            changed[0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                match_cost_layers(layers, changed)
        rows[0][4], rows[1][4] = 2, 3
        with self.assertRaises(ValueError):
            match_cost_layers(layers, rows)

    def test_balanced_claim_changes_still_fail(self):
        for field in range(6):
            actual = deepcopy(self.expected)
            first, last = actual[0], actual[-1]
            if field < 4:
                first[field], last[field] = last[field], first[field]
            else:
                first[field] -= 1
                last[field] += 1
            with self.subTest(field=field), self.assertRaises(ValueError):
                match_claims(self.expected, actual)
