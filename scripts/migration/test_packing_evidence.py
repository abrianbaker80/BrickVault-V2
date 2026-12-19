"""Fictional archive controls for split packing and completed deletion requests."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from delta import compare_snapshots
from examples import packing_example
from rehearse import main
from snapshot import decode, digest, encode, identity


def compare(edit):
    earlier, later = packing_example(), packing_example(later=True)
    sources = later["sources"]
    edit(sources["sync_queue"]["rows"], sources["inventory_items"]["rows"])
    for name in ("sync_queue", "inventory_items"):
        rows = sources[name]["rows"]
        sources[name].update(checksum=digest(rows), count=len(rows))
    return compare_snapshots(encode(earlier).encode(), encode(later).encode())


class PackingEvidenceTests(TestCase):
    def test_operator_example_counts_one_request_for_two_bins_without_resolving_it(self):
        with TemporaryDirectory() as name, redirect_stdout(StringIO()):
            a, b, detail, report = (str(Path(name) / k) for k in ("earlier", "later", "detail", "report"))
            self.assertEqual(main(["example", "--packing", a]), 0)
            self.assertEqual(main(["example", "--packing-later", b]), 0)
            self.assertEqual(main(["compare", a, b, detail]), 2)
            self.assertEqual(main(["reconcile", a, b, report]), 2)
            result = decode(Path(detail).read_bytes())
            operator = decode(Path(report).read_bytes())
            identify = identity(decode(Path(a).read_bytes())["installation"])
        history = result["packing_history"]
        controls = history["controls"]
        self.assertEqual(controls, operator["changes"]["packing_history"])
        self.assertEqual(controls["corroborated_minifig_color"], dict(allocations=1, units=1))
        self.assertEqual(controls["disputed"]["allocations"], 2)
        for side in ("earlier", "later"):
            self.assertEqual(controls["deletion_evidence"][side],
                             dict(requests=1, lines=1, allocations=2, units=5))
            self.assertEqual(operator[side]["fenced_lines"], 1)
            for row in history["rows"]:
                if row["classification"] == "disputed":
                    self.assertEqual(row[side]["recorded_deletions"], [identify("sync_queue", 11)])
                else:
                    self.assertNotIn("recorded_deletions", row[side])
        self.assertNotIn(identify("sync_queue", 11), encode(operator))
        self.assertEqual(result["review"]["unresolved_consumption"], 2)
        self.assertEqual(result["lots"], result["placements"])
        self.assertEqual(result["lots"]["new_packed_units"], 0)
        self.assertFalse(any(operator[k + "_allowed"] for k in ("replay", "posting", "promotion", "publish")))

    def test_neither_local_number_nor_remote_listing_alone_is_sufficient(self):
        for edit in (
            lambda q, lots: q[-1].update(attempt_inventory_id=1016),
            lambda q, lots: q[-1].update(inventory_id=14),
            lambda q, lots: q[-1].update(has_remote_result=False),
            lambda q, lots: q[-1].update(operation="UPDATE", attempt_operation="UPDATE"),
            lambda q, lots: q[-1].update(has_dispatch_attempt=False, attempt_operation=None),
            lambda q, lots: lots[1].update(bl_inventory_id=1015),
        ):
            with self.subTest(change=edit):
                result = compare(edit)
                counts = result["packing_history"]["controls"]["deletion_evidence"]
                self.assertEqual(counts["earlier"]["requests"], 1)
                self.assertEqual(counts["later"], dict(requests=0, lines=0, allocations=0, units=0))
                self.assertGreaterEqual(result["review"]["unresolved_consumption"], 2)
                self.assertEqual(result["lots"]["new_packed_units"], 0)

    def test_multiple_attempts_preserve_both_keys_without_multiplying_units(self):
        result = compare(lambda q, lots: q.append(dict(q[-1], queue_id=12)))
        history = result["packing_history"]
        self.assertEqual(history["controls"]["deletion_evidence"]["later"],
                         dict(requests=2, lines=1, allocations=2, units=5))
        for row in history["rows"]:
            if row["classification"] == "disputed":
                self.assertEqual(len(set(row["later"]["recorded_deletions"])), 2)
        self.assertEqual(result["review"]["unresolved_consumption"], 2)
