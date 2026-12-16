"""Order and custody windows for the two fictional recovery branches."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import test_backout as fixture
from backout_projection import exercise_target, project, verify_rows


FROZEN = "2026-01-02T11:30:00Z"


class RecoveryTimingTests(TestCase):
    def setUp(self):
        case = fixture.BackoutTests()
        case.setUp()
        self.seed, self.proof = case.seed, case.proof
        self.market = case.observe()
        self.rows = project(self.seed, self.market, self.proof)

    def test_catch_up_requires_an_order_between_baseline_and_freeze(self):
        header, items = fixture.sale(fixture.FIRST)
        inventory = deepcopy(self.market["inventory"])
        sold, = [row for row in inventory if row["inventory_id"] == fixture.READBACK_SOLD_LOT]
        sold["quantity"] += 2
        market = dict(orders=[dict(order=header["data"], line=items["data"][0][0])], inventory=inventory)
        rows = project(self.seed, market, None)
        verify_rows(self.seed, rows, market, None, fixture.START, fixture.END, frozen_at=FROZEN)
        for start, freeze, finish in (
                ("2026-01-02T10:00:00.000001Z", FROZEN, fixture.END),
                (fixture.START, "2026-01-02T10:00:00Z", fixture.END),
                (fixture.START, "2026-01-02T09:59:59Z", fixture.END),
                (fixture.START, FROZEN, "2026-01-02T11:29:59Z"),
                (fixture.START, None, "2026-01-02T09:59:59Z")):
            with self.subTest(start=start, freeze=freeze, finish=finish), self.assertRaises(ValueError):
                verify_rows(self.seed, rows, market, None, start, finish, frozen_at=freeze)

    def test_preserved_sale_and_new_buyer_are_checked_by_id_and_instant(self):
        self.market["orders"].reverse()
        # The handoff is at 11:03 UTC and the later sale is at 12:00 UTC.
        verify_rows(self.seed, self.rows, self.market, self.proof, fixture.START,
                    "2026-01-02T07:00:00-05:00", frozen_at="2026-01-02T12:03:00+01:00")
        for start, freeze, finish in (
                ("2026-01-02T10:01:00Z", FROZEN, fixture.END),
                (fixture.START, "2026-01-02T11:02:59.999999Z", fixture.END),
                (fixture.START, "2026-01-02T12:00:00Z", fixture.END),
                (fixture.START, "2026-01-02T12:15:00Z", fixture.END),
                (fixture.START, FROZEN, "2026-01-02T11:59:59.999999Z"),
                (fixture.START, None, "2026-01-02T11:04:00Z"),
                (fixture.START, "2026-01-02T11:30:00", fixture.END)):
            with self.subTest(start=start, freeze=freeze, finish=finish), self.assertRaises(ValueError):
                verify_rows(self.seed, self.rows, self.market, self.proof, start, finish, frozen_at=freeze)

    def test_reimport_rechecks_pick_time_and_rejects_missing_offsets(self):
        pick = self.proof["custody"]["events"][-1]
        for instant in ("2026-01-02T09:59:59Z", "2026-01-02T11:02:01Z", "2026-01-02T11:01:00"):
            with self.subTest(instant=instant), patch.dict(pick, recordedAt=instant), self.assertRaises(ValueError):
                verify_rows(self.seed, self.rows, self.market, self.proof, fixture.START, fixture.END, frozen_at=FROZEN)
        buyer = self.market["orders"][1]["order"]
        with patch.dict(buyer, date_ordered="2026-01-02T12:00:00"), self.assertRaises(ValueError):
            project(self.seed, self.market, self.proof)

    def test_freeze_evidence_is_checked_before_target_write(self):
        def micros(instant):
            return int(instant.timestamp()) * 1_000_000

        # Simulate a stale observation that places the later buyer at the freeze.
        boundary = dict(baseline_us=micros(fixture.FIRST) - 1, frozen_us=micros(fixture.SECOND))
        with patch("backout_target.read", return_value=(self.seed, None)), patch("backout_target.apply") as apply:
            with self.assertRaises(ValueError):
                exercise_target(None, self.market, self.proof, boundary)
            apply.assert_not_called()
