"""Verify the reviewed reload evidence on both private order-line views."""

from copy import deepcopy
from unittest import TestCase

from delta import compare_snapshots
from examples import reloaded_shipments, uid
from history import CACHE
from opening import opening_plan
from qualification_sheet import _decisions
from reconciliation import reconciliation_report
from review_register import _capture_cases, _shipment_evidence, review_register
from review_sheet import review_sheet
from snapshot import decode, digest, encode, identity
from test_case_decisions import evaluate, reviewed
from test_qualification_sheet import inputs
from test_review_register import saved
from test_shipment_links import approved, serialized


def reviewed_pair(proof):
    first, _ = reloaded_shipments()
    last = dict(first, snapshot=uid(203), captured_at="2026-01-03T10:00:00Z")
    pair = serialized(first), serialized(last)
    settings = dict(shipment_review=approved(proof))
    options = dict(earlier_options=settings, later_options=settings)
    options["comparison"] = saved(compare_snapshots(*pair, **options))
    options["report"] = saved(reconciliation_report(*pair, **options))
    return pair, options


class ReviewedShipmentCards(TestCase):
    @classmethod
    def setUpClass(cls):
        first, cls.proof = reloaded_shipments()
        cls.identify = staticmethod(identity(first["installation"]))
        cls.pair, cls.options = reviewed_pair(cls.proof)
        cls.register = review_register(*cls.pair, **cls.options)

    def test_historical_links_keep_refs_and_flags_without_changing_opening_balances(self):
        register = self.register
        self.assertEqual(register["counts"]["line"], 4)
        self.assertEqual(register["outcome"], "hold")
        self.assertFalse(register["publish_allowed"])
        self.assertEqual(register, review_register(*self.pair, **self.options))
        for side, data in zip(("earlier", "later"), self.pair, strict=True):
            plan = opening_plan(data, **self.options[side + "_options"])
            previous = opening_plan(data)
            for table in ("claims", "lots", "positions"):
                self.assertEqual(previous[table], plan[table])
            rows = {r["source"]: r for r in register["cases"] if r["side"] == side and r["kind"] == "line"}
            for entry in self.proof["entries"]:
                line = rows[self.identify("order_items", entry["order_item_id"])]
                link = line["shipment_link"]
                old = entry["original"]
                dest = entry["destination_id"]
                self.assertEqual(link["resolution"], "matched" if dest else "history_only")
                self.assertEqual(link["reported_lot"], self.identify("inventory_items", old["inventory_id"]))
                self.assertEqual(line["lot"], self.identify("inventory_items", dest) if dest else None)
                self.assertEqual(link["archive_sha256"], self.proof["archive_sha256"])
                self.assertEqual(link["audit_sha256"], self.proof["audit_sha256"])
                self.assertEqual(link["review_sha256"], digest(self.proof))
                self.assertEqual(link["entry_sha256"], digest(entry))
                self.assertEqual(line["shipment"], dict(
                    picked=1, packed=1, listing=self.identify(CACHE, old["bl_inventory_id"]),
                    replacement_listing=self.identify(CACHE, entry["replacement"]["bl_inventory_id"])))
                self.assertFalse(any(line[k] for k in ("reserved", "picked", "historical", "bridge", "uncovered")))
                self.assertEqual(line["status"], "pending")
                self.assertEqual(line["reasons"], plan["lines"][line["index"]]["reasons"])
                self.assertIn("verify_historical_deduction", line["reasons"])

    def test_private_cards_distinguish_both_outcomes_and_historical_quantities(self):
        for page in (review_sheet(*self.pair, **self.options).decode(), _decisions(inputs(self.register))):
            self.assertEqual(page.count("The original listing matches lot"), 2)
            self.assertEqual(page.count("The original listing is absent"), 2)
            self.assertNotIn("Unknown lot", page)
            for label, count in (("V1 picked", 1), ("V1 packed", 1), ("Active picks", 0), ("Active reservations", 0)):
                self.assertEqual(page.count(f"<dt>{label}</dt><dd><bdi>{count}</bdi>"), 4)
            self.assertEqual(page.count("Do not deduct these units again."), 4)
            for case in self.register["cases"]:
                if case["kind"] != "line":
                    continue
                card = next(t for t in page.split("</article>") if case["case_id"] in t)
                for field, ref in case["shipment_link"].items():
                    if field != "resolution":
                        self.assertIn(ref, card)
                for key in ("listing", "replacement_listing"):
                    self.assertIn(case["shipment"][key], card)
                self.assertIn("Verify historical deduction", card)
                if case["lot"]:
                    self.assertIn(case["lot"], card)
            for private in ("original_key", "Fiction-1", "Sample-2", "bl_inventory_id", uid(100)):
                self.assertNotIn(private, page)
                self.assertNotIn(private, encode(self.register))

    def test_partial_review_never_infers_a_link_for_an_omitted_line(self):
        pair, options = reviewed_pair(dict(self.proof, entries=self.proof["entries"][:1]))
        register = review_register(*pair, **options)
        omitted = [r for r in register["cases"] if r["kind"] == "line" and
                   r["source"] == self.identify("order_items", 63)]
        self.assertEqual(len(omitted), 2)
        for row in omitted:
            self.assertNotIn("shipment_link", row)
            self.assertNotIn("shipment", row)
            self.assertIn("verify_historical_deduction", row["reasons"])
        self.assertNotIn("The original listing is absent", _decisions(inputs(register)))

    def test_unbound_evidence_or_changed_target_cannot_succeed(self):
        other = dict(shipment_review=approved(dict(self.proof, audit_sha256=digest("different audit"))))
        with self.assertRaises(ValueError):
            review_sheet(*self.pair, **dict(self.options, earlier_options=other, later_options=other))
        plan = opening_plan(self.pair[0], **self.options["earlier_options"])
        summary = decode(self.options["report"])["earlier"]
        fact = next(r["fact"] for r in plan["sources"] if "shipment_link" in r["fact"])
        fact["shipment_link"]["entry_sha256"] = digest("different entry")
        with self.assertRaises(ValueError):
            _capture_cases(plan, summary, "earlier")

    def test_reviewed_reference_must_agree_with_the_line_and_stock(self):
        for change in ("review", "target", "resolution", "order", "picked"):
            plan = opening_plan(self.pair[0], **self.options["earlier_options"])
            sources = {r["source"]: r for r in plan["sources"]}
            line = sources[self.identify("order_items", 62)]["fact"]
            opening = next(r for r in plan["lines"] if r["line_id"] == line["source"])
            if change == "review":
                line["shipment_link"]["review_sha256"] = digest("other")
            elif change == "target":
                sources[line["lot"]]["fact"]["color"] = None
            elif change == "resolution":
                line["shipment_link"]["resolution"] = "history_only"
            elif change == "order":
                line["order"] = self.identify("orders", 15)
            else:
                line["picked"] = 0
            with self.subTest(change=change), self.assertRaises(ValueError):
                _shipment_evidence(opening, sources, plan["runs"][0])

    def test_earlier_cards_without_link_evidence_remain_readable_and_decisions_stay_separate(self):
        # Reproduce the original case schema. Its IDs still bind the old evidence.
        old = deepcopy(self.register)
        for i, case in enumerate(old["cases"]):
            if case["kind"] != "line":
                continue
            case.pop("shipment_link")
            case.pop("shipment")
            fields = {k: v for k, v in case.items() if k not in ("case_id", "status", "owner", "reviewer",
                      "impact", "containment", "evidence", "follow_up")}
            case["case_id"] = digest(["migration-review-v1", old["scope"], fields])
            self.assertNotEqual(case["case_id"], self.register["cases"][i]["case_id"])
        old_index = next(i for i, r in enumerate(old["cases"]) if r["kind"] == "line")
        decision = reviewed(old, old_index)
        html = _decisions(inputs(old, decision))
        self.assertEqual(html.count("Unknown lot"), 2)
        self.assertNotIn("Historical shipment", html)
        with self.assertRaises(ValueError):
            evaluate(self.register, [decision])
        edited = deepcopy(self.register)
        edited["cases"][old_index]["shipment"]["packed"] += 1
        with self.assertRaises(ValueError):
            evaluate(edited, [])
