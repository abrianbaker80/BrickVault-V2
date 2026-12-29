"""Fictional received-order indexes only. No service, provider or file access."""

from copy import deepcopy
from hashlib import sha256
from unittest import TestCase

from received_review import review_received
from snapshot import decode, encode


AS_OF = "2026-04-02T10:05:00Z"


def order(number, status="PAID"):
    return dict(order_id=number, status=status)


def raw(doc):
    return encode(doc).encode()


class ReceivedReviewTests(TestCase):
    def setUp(self):
        self.docs = [dict(start=f"2026-04-02T10:0{m}:00Z", end=f"2026-04-02T10:0{m+1}:00Z",
                          unfiled=[], filed=[]) for m in (0, 2, 4)]

    def review(self, data=None, **updates):
        if data is None:
            data = [raw(doc) for doc in self.docs]
        options = {name + "_sha256": sha256(value).hexdigest()
                   for name, value in zip(("baseline", "first", "second"), data, strict=True)}
        options.update(as_of=AS_OF)
        options.update(updates)
        return review_received(*data, **options)

    def test_empty_scopes_do_not_confer_authority(self):
        report = self.review()
        self.assertTrue(report["recent_reads_agree"])
        self.assertFalse(report["changes_need_review"])
        self.assertEqual(report["review_order_ids"], [])
        self.assertEqual(report["outcome"], "hold")
        for flag in ("opening", "posting", "promotion", "cutover", "replay", "deduct", "publish", "notice"):
            self.assertIs(report[flag + "_allowed"], False)
        self.assertEqual(report, decode(encode(report)))

    def test_same_totals_and_stable_recent_passes_do_not_hide_substituted_orders(self):
        self.docs[0]["filed"] = [order(21), order(6)]
        self.docs[1]["filed"] = [order(21), order(3)]
        self.docs[2]["filed"] = [order(3), order(21)]
        report = self.review()
        self.assertTrue(report["recent_reads_agree"])
        self.assertTrue(report["changes_need_review"])
        self.assertEqual(report["review_order_ids"], [3, 6])
        self.assertEqual(report["inputs"]["first"], dict(start=self.docs[1]["start"], end=self.docs[1]["end"],
                         sha256=sha256(raw(self.docs[1])).hexdigest(), unfiled=0, filed=2, total=2))
        expected = dict(scope="filed", status="PAID")
        for pair in ("baseline_to_first", "baseline_to_second"):
            self.assertEqual(report["comparisons"][pair], dict(
                before_total=2, after_total=2, added=1, missing=1, unchanged=1, status_changed=0, filing_changed=0,
                rows=[dict(order_id=3, before=None, after=expected, changes=["added"]),
                      dict(order_id=6, before=expected, after=None, changes=["missing"])]))
        self.assertEqual(report["comparisons"]["first_to_second"]["unchanged"], 2)

    def test_moves_and_status_changes_count_separately_with_one_row_per_identity(self):
        last = 2**63 - 1
        base, first, second = self.docs
        base["unfiled"], base["filed"] = [order(last), order(1)], [order(2)]
        for doc in (first, second):
            doc["unfiled"], doc["filed"] = [order(2), order(1, "PACKED")], [order(last, "SHIPPED")]
        pair = self.review()["comparisons"]["baseline_to_second"]
        self.assertEqual((pair["status_changed"], pair["filing_changed"], pair["added"], pair["missing"]),
                         (2, 2, 0, 0))
        self.assertEqual(pair["rows"], [
            dict(order_id=1, before=dict(scope="unfiled", status="PAID"),
                 after=dict(scope="unfiled", status="PACKED"), changes=["status_changed"]),
            dict(order_id=2, before=dict(scope="filed", status="PAID"),
                 after=dict(scope="unfiled", status="PAID"), changes=["filing_changed"]),
            dict(order_id=last, before=dict(scope="unfiled", status="PAID"),
                 after=dict(scope="filed", status="SHIPPED"), changes=["status_changed", "filing_changed"])])

    def test_transient_changes_survive_a_return_to_baseline(self):
        self.docs[0]["filed"] = self.docs[2]["filed"] = [order(18)]
        self.docs[1]["unfiled"] = [order(17), order(18, "NEW")]
        report = self.review()
        self.assertFalse(report["recent_reads_agree"])
        self.assertTrue(report["changes_need_review"])
        self.assertEqual(report["review_order_ids"], [17, 18])
        self.assertEqual(report["comparisons"]["baseline_to_second"]["rows"], [])
        self.assertEqual(report["comparisons"]["baseline_to_first"]["added"], 1)
        self.assertEqual(report["comparisons"]["first_to_second"]["missing"], 1)
        self.assertEqual(report["comparisons"]["first_to_second"]["filing_changed"], 1)

    def test_duplicate_ids_missing_scopes_and_unexpected_fields_are_rejected_in_every_pass(self):
        for i, doc in enumerate(self.docs):
            invalid = [dict(doc, extra=0), dict(doc, unfiled=None), dict(doc, filed={}),
                       dict(doc, unfiled=[order(1), order(1, "NEW")]),
                       dict(doc, filed=[order(1), order(1)]),
                       dict(doc, unfiled=[order(1)], filed=[order(1)])]
            for key in doc:
                invalid.append({k: v for k, v in doc.items() if k != key})
            for bad in invalid:
                data = [raw(row) for row in self.docs]
                data[i] = raw(bad)
                with self.subTest(index=i, bad=bad), self.assertRaises(ValueError):
                    self.review(data)

    def test_invalid_rows_and_noninteger_ids(self):
        bad_rows = [None, {}, {"order_id": 1}, {"status": "NEW"}, dict(order(1), action="send")]
        bad_rows.extend(order(key) for key in (True, False, 0, -1, 2**63, "1", 1.0, None))
        bad_rows.extend(order(1, status) for status in ("", " ", "PAID ", " NEW", "A\nB", True, 1, None, []))
        for row in bad_rows:
            self.docs[1]["filed"] = [row]
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.review()

    def test_dates_compare_instants_across_offsets_and_exclude_overlaps_and_future_reads(self):
        self.docs[1]["start"] = "2026-04-02T05:02:00-05:00"
        self.assertEqual(self.review()["inputs"]["first"]["start"], self.docs[1]["start"])
        for i, key, value in ((0, "start", "2026-04-02T10:02:00Z"), (1, "end", "2026-04-02T10:01:00Z"),
                              (2, "end", "2026-04-02T10:06:00Z"), (1, "start", "2026-04-02T05:01:00-05:00"),
                              (2, "start", "2026-04-02T12:02:59+02:00"), (0, "end", AS_OF[:-1]), (1, "start", None)):
            docs = deepcopy(self.docs)
            docs[i][key] = value
            with self.subTest(index=i, key=key, value=value), self.assertRaises(ValueError):
                self.review([raw(d) for d in docs])
        for value in (AS_OF[:-1], "2026-04-02T10:04:59.999999Z", "2026-02-30T12:00:00Z"):
            with self.subTest(as_of=value), self.assertRaises(ValueError):
                self.review(as_of=value)

    def test_each_pin_covers_original_bytes_and_invalid_input_stays_private(self):
        for index, name in enumerate(("baseline", "first", "second")):
            wrong = sha256(raw(self.docs[index]) + b"\n").hexdigest()
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.review(**{name + "_sha256": wrong})
        duplicate = raw(self.docs[1]).replace(b'"filed":[]', b'"filed":[],"filed":[]')
        utf16 = encode(self.docs[1]).encode("utf-16")
        for bad in (duplicate, utf16, b'{"private":', b"\xff\xff", b'{"private":NaN}', b"[]"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as failure:
                    self.review([raw(self.docs[0]), bad, raw(self.docs[2])])
                self.assertEqual(str(failure.exception), "Invalid received-order review input.")
