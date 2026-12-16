"""Fictional archived listing rates are evidence only. No live store access."""

from hashlib import sha256
from unittest import TestCase

from controls import source_controls
from examples import example, uid
from history import CACHE
from listing_costs import listing_cost_report
from snapshot import decode, digest, encode, identity


def sample(*, cost=None, listing=999, duplicate=False):
    bundle = example()
    inventory = bundle["sources"]["inventory_items"]
    inventory["rows"][0].update(cost_per_unit=cost, bl_inventory_id=listing)
    if duplicate:
        inventory["rows"][1]["bl_inventory_id"] = listing
    inventory["checksum"] = digest(inventory["rows"])
    bundle["controls"] = source_controls({k: v["rows"] for k, v in bundle["sources"].items() if "rows" in v})
    item = dict(listing=999, item_type="PART", item_no="Fiction-1", color_id=2, condition="U", quantity=3)
    register = dict(format="listing-costs-1", installation=bundle["installation"], input_sha256=digest(bundle),
                    archive_sha256=bundle["archive_sha256"], prior_archive_sha256=digest("earlier archive"),
                    response_sha256=digest("inventory response"), prior_at="2025-12-30T10:00:00Z",
                    observed_at="2026-01-02T08:00:00Z", prior=[dict(item, unit_cost="0.001")],
                    observed=[dict(item, unit_cost="0.0010")])
    return encode(bundle).encode(), register


def report(data, register):
    raw = encode(register).encode()
    return listing_cost_report(data, register=raw, expected_sha256=sha256(raw).hexdigest())


class ListingCostTests(TestCase):
    def test_equal_rates_keep_original_precision_without_posting_or_exposing_identifiers(self):
        data, register = sample()
        result = report(data, register)
        self.assertEqual(encode(result), encode(report(data, register)))
        row, = result["rows"]
        identify = identity(register["installation"])
        self.assertEqual(row["lot"], identify("inventory_items", 11))
        self.assertEqual(row["listing"], identify(CACHE, 999))
        self.assertEqual(row["outcome"], "agree")
        self.assertEqual(row["prior"], dict(quantity=3, unit_cost="0.001"))
        self.assertEqual(row["observed"], dict(quantity=3, unit_cost="0.0010"))
        for flag in ("posting_allowed", "promotion_allowed", "publish_allowed"):
            self.assertIs(result[flag], False)
        self.assertNotIn("Fiction-1", encode(result))
        self.assertNotIn(uid(100), encode(result))
        for known in ("0.0000", "0.0099"):
            self.assertEqual(report(*sample(cost=known))["rows"], [])

    def test_unzoned_prior_dump_date_must_be_wholly_before_the_observation(self):
        data, register = sample()
        result = report(data, dict(register, prior_at="2025-12-30"))
        self.assertEqual(result["controls"], dict(unknown_units=5, excluded_nonpart_units=2, outcomes={"agree": 1}))
        for date in ("2026-01-01", "2025-02-29", "2026-01-03", "2025-12-30T00:00:00"):
            with self.subTest(date=date), self.assertRaises(ValueError):
                report(data, dict(register, prior_at=date))

    def test_missing_observation_and_an_empty_listing_remain_distinct(self):
        data, register = sample()
        absent, = report(data, dict(register, observed=[]))["rows"]
        self.assertEqual(absent["outcome"], "prior_only")
        self.assertIsNone(absent["observed"])
        register["observed"][0].update(quantity=0)
        empty, = report(data, register)["rows"]
        self.assertIn("observed_empty", empty["reasons"])
        self.assertEqual(empty["observed"], dict(quantity=0, unit_cost="0.0010"))

    def test_rates_and_quantities_stay_distinct(self):
        for prior, observed, outcome in (("0.0011", "0.0010", "conflict"), (None, "0.0000", "zero"),
                                         (None, "0.0057", "listing_only"), ("0.001", None, "prior_only"),
                                         (None, None, "unknown")):
            with self.subTest(outcome=outcome):
                data, register = sample()
                register["prior"][0].update(unit_cost=prior, quantity=0)
                register["observed"][0].update(unit_cost=observed, quantity=4)
                row, = report(data, register)["rows"]
                self.assertEqual(row["outcome"], outcome)
                self.assertIn("prior_empty", row["reasons"])
                self.assertIn("observed_quantity_changed", row["reasons"])
        register["prior"][0]["quantity"] = 2
        self.assertIn("prior_quantity_changed", report(data, register)["rows"][0]["reasons"])

    def test_binding_ambiguity_or_changed_identity_cannot_supply_a_rate(self):
        for options, outcome in ((dict(listing=None), "unbound"), (dict(duplicate=True), "duplicate_binding")):
            row, = report(*sample(**options))["rows"]
            self.assertEqual(row["outcome"], outcome)
            self.assertIsNone(row["prior"])
            self.assertIsNone(row["observed"])
        for side in ("prior", "observed"):
            for change in (dict(item_no="Fiction-2"), dict(color_id=9), dict(condition="N")):
                with self.subTest(side=side, change=change):
                    data, register = sample()
                    register[side][0].update(change)
                    row, = report(data, register)["rows"]
                    self.assertEqual(row["outcome"], "identity_mismatch")
                    self.assertIsNone(row[side])

    def test_unresolved_catalog_keys_block_both_rates(self):
        for name, reason in (("parts", "unresolved_part_number"), ("colors", "unresolved_stock_color")):
            with self.subTest(name=name):
                data, register = sample()
                bundle = decode(data)
                source = bundle["sources"][name]
                if name == "parts":
                    source["rows"][0]["part_num"] = "DifferentPart"
                else:
                    source["rows"].clear()
                source.update(checksum=digest(source["rows"]), count=len(source["rows"]))
                register["input_sha256"] = digest(bundle)
                row, = report(encode(bundle).encode(), register)["rows"]
                self.assertEqual(row["outcome"], "identity_mismatch")
                self.assertIn(reason, row["reasons"])
                self.assertIsNone(row["observed"])
                self.assertIsNone(row["prior"])

    def test_register_is_pinned_to_the_snapshot_and_strictly_validated(self):
        data, register = sample()
        raw = encode(register).encode()
        with self.assertRaises(ValueError):
            listing_cost_report(data, register=raw, expected_sha256=digest("different"))
        for change in (dict(input_sha256=digest("other")), dict(installation=uid(200)), dict(extra=True),
                       dict(archive_sha256=digest("other")), dict(prior_archive_sha256=""), dict(response_sha256=None),
                       dict(prior_at=register["observed_at"]), dict(observed_at="2026-01-02T10:00:01Z")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                report(data, dict(register, **change))
        for side in ("prior", "observed"):
            for change in (dict(quantity=True), dict(listing=False), dict(unit_cost=1), dict(unit_cost="0.00001"),
                           dict(unit_cost="-0.001"), dict(remarks="private"), None):
                with self.subTest(side=side, change=change), self.assertRaises(ValueError):
                    rows = register[side]
                    report(data, dict(register, **{side: rows * 2 if change is None else [dict(rows[0], **change)]}))
