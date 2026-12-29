"""Offline return of a buyer obligation against translated opening stock."""

from copy import deepcopy
from unittest import TestCase

from controls import source_controls
from opening_return import project, verify_return
from snapshot import FIELDS, digest, encode
from verify_volume import fixture


BIN = "B-0041"


def seal(bundle):
    rows = {name: bundle["sources"].get(name, {}).get("rows", []) for name in FIELDS}
    bundle.update(database_sha256=digest(rows), archive_sha256=digest(["synthetic", rows]),
                  controls=source_controls(rows))
    for name, source in bundle["sources"].items():
        if "rows" in source:
            source.update(count=len(rows[name]), checksum=digest(rows[name]))


class ReturnTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.volume = fixture(later=True)
        # Two historical orders and two active ones, with their original IDs.
        cls.small = deepcopy(cls.volume)
        for source in cls.small["sources"].values():
            if source.get("rows"):
                source["rows"] = [r for r in source["rows"] if r[source["key"][0]] in (1, 2, 41, 42)]
        seal(cls.small)

    def setUp(self):
        self.seed = deepcopy(self.small)
        self.line = dict(inventory_id=90041, item={"type": "PART", "no": "Training-41"},
                         color_id=2, new_or_used="U", quantity=3, unit_price="1.2500", currency_code="USD")
        self.header = dict(order_id=80102, status="PAID", date_ordered="2026-01-05T10:00:00-06:00",
                           payment=dict(status="Received", currency_code="USD", date_paid="2026-01-05T16:05:00Z"),
                           unique_count=1, total_count=3, cost=dict(
                               currency_code="USD", subtotal="3.7500", shipping="0.0000", grand_total="3.7500"))

    def test_return_full_opening(self):
        before = digest(self.volume)
        rows = project(self.volume, self.header, self.line, bin_code=BIN)
        self.assertEqual(digest(self.volume), before)
        controls = verify_return(self.volume, rows, self.header, self.line, bin_code=BIN)
        self.assertRegex(controls.pop("reimport_sha256"), "^[0-9a-f]{64}$")
        self.assertEqual(controls, dict(on_hand=31920, reserved=123, shipped=80, sellable=31797, orders=101))
        self.assertEqual(rows["orders"][-1]["date_ordered"], "2026-01-05T16:00:00")
        self.assertEqual(rows["orders"][-1]["total_amount"], "3.75")
        self.assertEqual(rows["order_item_allocations"][-1]["inventory_location_id"], 41)
        for name in FIELDS:
            prior = self.volume["sources"].get(name, {}).get("rows", [])
            changed = name in ("orders", "order_items", "order_item_allocations")
            self.assertEqual(len(rows[name]), len(prior) + int(changed))
            self.assertEqual(encode(rows[name][:len(prior)]), encode(prior))

    def test_cannot_move_or_rewrite_an_existing_or_returned_fact(self):
        rows = project(self.seed, self.header, self.line, bin_code=BIN)
        for name, index, changes in (
                ("order_item_allocations", -1, dict(inventory_location_id=42)),
                ("order_items", -1, dict(inventory_id=42)),
                ("orders", -1, dict(order_status="shipped")),
                ("orders", -1, dict(total_amount="0.00")),
                ("orders", 0, dict(drive_thru_sent=False)),
                ("inventory_items", 0, dict(cost_per_unit="0.1111")),
                ("inventory_locations", 0, dict(is_primary=1)),
                ("sync_queue", 0, dict(status="PENDING"))):
            altered = deepcopy(rows)
            altered[name][index].update(changes)
            with self.subTest(name=name, changes=changes), self.assertRaises(ValueError):
                verify_return(self.seed, altered, self.header, self.line, bin_code=BIN)
        rows["inventory_items"][0]["quantity"] = 0
        self.assertEqual(self.seed["sources"]["inventory_items"]["rows"][0]["quantity"], 14)

    def test_reject_unsupported_or_unconfirmed_sales(self):
        for fields, changes in (
                ("header", dict(status="SHIPPED")), ("header", dict(unique_count=True)),
                ("header", dict(order_id=80041)), ("header", dict(total_count=2)),
                ("header", dict(date_ordered=self.seed["captured_at"])),
                ("payment", dict(status="Pending")), ("payment", dict(currency_code="CAD")),
                ("payment", dict(date_paid="2026-01-05T15:00:00Z")),
                ("cost", dict(grand_total=None)), ("cost", dict(grand_total="3.7501", shipping="0.0001")),
                ("cost", dict(coupon="1.00")), ("cost", dict(grand_total="3.00")),
                ("line", dict(item=dict(type="SET", no="Training-41"))), ("line", dict(quantity=True)),
                ("line", dict(inventory_id=90042)), ("line", dict(currency_code="EUR")),
                ("line", dict(color_id=1)), ("line", dict(new_or_used="N")),
                ("line", dict(item=dict(type="PART", no="Training-42")))):
            header, line = deepcopy(self.header), deepcopy(self.line)
            dict(header=header, payment=header["payment"], cost=header["cost"], line=line)[fields].update(changes)
            with self.subTest(fields=fields, changes=changes), self.assertRaises(ValueError):
                project(self.seed, header, line, bin_code=BIN)
        del self.header["cost"]["grand_total"]
        with self.assertRaises(ValueError):
            project(self.seed, self.header, self.line, bin_code=BIN)

    def test_reject_wrong_legacy_price_bin_or_listing(self):
        for code in ("B-0042", "B-9999"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                project(self.seed, self.header, self.line, bin_code=code)
        for index, change in ((2, dict(price_per_unit="1.2000")), (3, dict(bl_inventory_id=90041))):
            altered = deepcopy(self.seed)
            altered["sources"]["inventory_items"]["rows"][index].update(change)
            seal(altered)
            with self.subTest(change=change), self.assertRaises(ValueError):
                project(altered, self.header, self.line, bin_code=BIN)
        self.seed["sources"]["sync_queue"]["rows"].clear()
        with self.assertRaises(ValueError):
            project(self.seed, self.header, self.line, bin_code=BIN)

    def test_existing_claims_limit_new_reservation(self):
        self.header["total_count"] = self.line["quantity"] = 15
        self.header["cost"].update(subtotal="18.7500", grand_total="18.7500")
        with self.assertRaises(ValueError):
            project(self.seed, self.header, self.line, bin_code=BIN)
        self.header["total_count"] = self.line["quantity"] = 14
        self.header["cost"].update(subtotal="17.5000", grand_total="17.5000")
        rows = project(self.seed, self.header, self.line, bin_code=BIN)
        first = verify_return(self.seed, rows, self.header, self.line, bin_code=BIN)
        self.assertEqual(first, verify_return(self.seed, rows, self.header, self.line, bin_code=BIN))
        self.assertEqual(first["reserved"], 18)

        # One build hold makes that same order too large. It cannot be released
        # implicitly, even when the post-return stock would balance overall.
        sources = self.seed["sources"]
        sources["build_projects"]["rows"].append(dict(build_project_id=2))
        sources["reserved_inventory"]["rows"].append(dict(
            reservation_id=81, build_project_id=2, inventory_id=41, inventory_location_id=41, part_id=41,
            color_id=2, quantity_reserved=1, reservation_type="BORROWED", resolution=None,
            resolved_at=None, returned_at=None))
        seal(self.seed)
        with self.assertRaises(ValueError):
            project(self.seed, self.header, self.line, bin_code=BIN)
        self.header["total_count"] = self.line["quantity"] = 13
        self.header["cost"].update(subtotal="16.2500", grand_total="16.2500")
        smaller = project(self.seed, self.header, self.line, bin_code=BIN)
        result = verify_return(self.seed, smaller, self.header, self.line, bin_code=BIN)
        self.assertEqual(result["reserved"], 17)
        self.assertEqual(result["sellable"], first["sellable"])
        self.assertEqual(smaller["reserved_inventory"], sources["reserved_inventory"]["rows"])
