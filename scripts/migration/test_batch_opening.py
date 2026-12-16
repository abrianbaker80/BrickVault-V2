"""The installed catch-up comparison must reject errors hidden by aggregate totals."""

from copy import deepcopy
from unittest import TestCase

from batch_opening import match_claims


class BatchOpeningTests(TestCase):
    def setUp(self):
        self.expected = [[str(80000+i), str(90000+i), f"Training-{i}", f"B-{i:04d}", 16, 2] for i in range(41, 101)]

    def test_order_independent_but_no_missing_or_repeated_order(self):
        match_claims(self.expected, list(reversed(self.expected)))
        for actual in (self.expected[1:], self.expected[:-1] + self.expected[:1]):
            with self.assertRaises(ValueError):
                match_claims(self.expected, actual)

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
