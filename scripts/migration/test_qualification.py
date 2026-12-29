"""Independent operator and storage controls for paired migration evidence."""

from copy import deepcopy
from unittest import TestCase

from examples import delta_example, example
from fulfillment_basis import check_basis, expected_basis
from opening import opening_plan, receipt
from opening_custody import check_custody, expected_custody
from qualification import _bytes, _capture, _match
from reconciliation import reconciliation_report
from snapshot import encode


class LedgerReconciliationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        left, right = encode(example()).encode(), encode(delta_example(wrong_bin=True)).encode()
        cls.plan = plan = opening_plan(right)
        cls.side = reconciliation_report(left, right)["later"]
        positions = expected_custody(plan)
        custody = check_custody(plan, None, positions)
        custody["fulfillment_basis"] = check_basis(plan, positions, expected_basis(plan, positions))
        cls.readback = dict(receipt(plan), independent_databases=2, verified_retry=True, position_custody=custody)
        cls.data = right

    def test_no_fictional_input_or_unverified_capture(self):
        from hashlib import sha256
        for options in ({}, dict(capture_sha256=sha256(self.data).hexdigest())):
            with self.assertRaises(ValueError):
                _capture(self.data, options)

    def test_verified_storage_and_operator_controls_must_both_match(self):
        index = _match(self.plan, self.side, self.readback)
        self.assertEqual(len(index), sum(sum(c.values()) for c in self.side["effects"].values() if c))
        self.assertEqual(len({row["source"] for row in index}), len(index))
        for key, value in (("independent_databases", 1), ("verified_retry", 1), ("publish_allowed", True),
                           ("fenced_lines", False), ("plan_sha256", "0"*64), ("custody", {})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                _match(self.plan, self.side, dict(self.readback, **{key: value}))
        wrong = deepcopy(self.readback)
        wrong["position_custody"]["fulfillment_basis"]["reserved_units"] += 1
        with self.assertRaises(ValueError):
            _match(self.plan, self.side, wrong)
        wrong = deepcopy(self.side)
        wrong["stock"]["recorded_units"] += 1
        with self.assertRaises(ValueError):
            _match(self.plan, wrong, self.readback)
        wrong = deepcopy(self.side)
        stream = next(name for name, counts in wrong["effects"].items() if counts and sum(counts.values()))
        wrong["effects"][stream] = None
        with self.assertRaises(ValueError):
            _match(self.plan, wrong, self.readback)

    def test_nested_counts_reject_booleans_floats_and_missing_effect_streams(self):
        for cast in (bool, float):
            changed = deepcopy(self.readback)
            basis = changed["position_custody"]["fulfillment_basis"]
            basis["reserved_units"] = cast(basis["reserved_units"])
            with self.assertRaises(ValueError):
                _match(self.plan, self.side, changed)
            changed = deepcopy(self.side)
            counts = next(c for c in changed["effects"].values() if c and c["fenced"] in (0, 1))
            counts["fenced"] = cast(counts["fenced"])
            with self.assertRaises(ValueError):
                _match(self.plan, changed, self.readback)
            changed = deepcopy(self.side)
            totals = changed["order_dispositions"]
            key = next(iter(totals))
            totals[key] = cast(totals[key])
            with self.assertRaises(ValueError):
                _match(self.plan, changed, self.readback)
        with self.assertRaises(ValueError):
            _match(self.plan, dict(self.side, effects={}), self.readback)

    def test_repeated_reasons_match_only_exact_original_details_in_register_order(self):
        from qualification_sheet import _pairs
        example = dict(kind="exception", side="earlier", index=1, source="sample", reason="check_custody")
        later = dict(example, side="later", index=2, case_id="different")
        self.assertEqual(_pairs([example, later]), {1: 2})
        self.assertEqual(_pairs([example, example, later]), {1: 3})
        self.assertEqual(_pairs([later, example, later, later, example]), {2: 1, 5: 3})
        for change in (dict(source="other"), dict(reason="another_issue"), dict(kind="line"),
                       dict(side="pair"), dict(side="physical"), dict(extra=None)):
            with self.subTest(change=change):
                self.assertEqual(_pairs([example, dict(later, **change)]), {})
        # An equal-looking value with a different JSON type still changes the evidence.
        self.assertEqual(_pairs([dict(example, flags=[1]), dict(later, flags=[True])]), {})

    def test_operator_files_include_one_line_ending(self):
        self.assertEqual(_bytes({"b": 1, "a": 0}), b'{"a":0,"b":1}\n')
