"""Checks for the sealed four-set opening used by the installed rehearsal."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "foundation"))
try:
    from backout_projection import seed_rows
    from fixture_archive import _Receipt
    from inventory_simulator import READBACK_LOTS, READBACK_SET
    from set_opening import _checked_lots, check_sweep, read_opening, recheck_opening
    from snapshot import digest
finally:
    sys.path.pop(0)


class SetOpeningTests(TestCase):
    def setUp(self):
        self.seed = seed_rows()
        data = b"PGDMP-test"
        self.archive = _Receipt(sha256(data).hexdigest(), data, digest(self.seed), "", "", 1)
        self.rows = [dict(archive=self.archive.sha256, item=str(10+i), placement=str(20+i), location=str(i),
                          code=f"READBACK-{lot.inventory_id}", number=READBACK_SET, listing=str(lot.inventory_id),
                          box=lot.includes_box, instructions=lot.includes_instructions, quantity=lot.quantity,
                          price=lot.unit_price) for i, lot in enumerate(READBACK_LOTS, 1)]

    def test_wrong_seed_or_corrupt_dump_fails_before_creating_database(self):
        instance = Mock()
        for archive in (None, replace(self.archive, _seed=digest({})), replace(self.archive, _archive=b"PGDMP-other")):
            with self.assertRaises(ValueError):
                read_opening(instance, self.seed, archive)
        self.seed["inventory_items"][0]["has_instructions"] = False
        with self.assertRaises(ValueError):
            read_opening(instance, self.seed, replace(self.archive, _seed=digest(self.seed)))
        self.assertFalse(instance.mock_calls)

    def test_restart_cannot_recreate_missing_evidence(self):
        instance = Mock()
        instance.sql.return_value = ""
        with self.assertRaises(ValueError):
            recheck_opening(instance, self.seed, self.archive)
        self.assertEqual(len(instance.mock_calls), 1)
        self.assertIn("READ ONLY", instance.sql.call_args.args[0])

    def test_balanced_changes_must_still_match_each_source(self):
        self.assertEqual(_checked_lots(self.rows, self.archive.sha256), READBACK_LOTS)
        for field in ("item", "placement", "location", "code", "listing", "box", "instructions", "quantity", "price"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                first, second, *others = self.rows
                changed = [{**first, field: second[field]}, {**second, field: first[field]}, *others]
                _checked_lots(changed, self.archive.sha256)

    def test_preflight_rejects_drift_in_last_listing_before_any_intake(self):
        rows = [dict(inventoryId=str(lot.inventory_id), itemType="SET", itemNumber=READBACK_SET,
                     description=lot.description, colorId=0, condition="U", completeness="C", scope="Y",
                     quantity=lot.quantity, unitPrice=lot.unit_price) for lot in READBACK_LOTS]
        page = dict(attempt=dict(id="scan", status="complete"), lots=rows)
        check_sweep(READBACK_LOTS, page, "scan")
        for change in (dict(description="No manual"), dict(unitPrice="0.0000"), dict(quantity=4),
                       dict(inventoryId=rows[0]["inventoryId"]), dict(condition="N"), dict(scope="S")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_sweep(READBACK_LOTS, dict(page, lots=rows[:-1]+[dict(rows[-1], **change)]), "scan")
        with self.assertRaises(ValueError):
            check_sweep(READBACK_LOTS, page, "old")

    def test_check_archive_completeness_and_strict_types(self):
        first, *others = self.rows
        for rows in (None, others, [self.rows[1], *others], [dict(first, number="OTHER"), *others],
                     [dict(first, box=1), *others], [dict(first, archive=digest([])), *others]):
            with self.assertRaises(ValueError):
                _checked_lots(rows, self.archive.sha256)
