"""Exercise the offline case register using only fictional command outputs."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import rehearse
from snapshot import decode, encode


class RegisterCommandTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="private-register-")))
        self.first, self.later, self.comparison, self.report, self.target = (
            self.root / name for name in ("first", "later", "comparison", "report", "register"))
        self.command(0, "example", self.first)
        self.command(0, "example", "--wrong-bin", self.later)
        self.command(2, "compare", self.first, self.later, self.comparison)
        self.command(2, "reconcile", self.first, self.later, self.report, "--comparison", self.comparison)
        self.inputs = ("review-register", self.first, self.later, self.target)
        self.evidence = ("--comparison", self.comparison, "--report", self.report)

    def command(self, status, *args):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(rehearse.main([str(arg) for arg in args]), status)
        console = output.getvalue() + errors.getvalue()
        for private in (str(self.root), self.root.name, "private-marker", "Fiction-1"):
            self.assertNotIn(private, console)
        if status == 1:
            self.assertEqual(output.getvalue(), "")
            self.assertTrue(errors.getvalue())
        else:
            self.assertEqual(errors.getvalue(), "")
        return console

    def files(self):
        return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def rejected(self, *args):
        before = self.files()
        self.command(1, *args)
        self.assertEqual(self.files(), before)

    def test_new_queue_key_requires_review_even_when_stock_reconciles(self):
        from examples import example, delta_example
        from test_delta import updated
        earlier, later, comparison, report, sheet = (
            self.root / name for name in ("without-operation", "with-operation", "new-pair", "controls", "private.html"))
        source = example()
        source["sources"]["sync_queue"]["rows"].clear()
        earlier.write_bytes(encode(updated(source, "sync_queue")).encode())
        later.write_bytes(encode(delta_example()).encode())
        self.assertIn("needs review", self.command(2, "compare", earlier, later, comparison))
        result = decode(comparison.read_bytes())
        self.assertEqual(result["review"], {})
        self.assertEqual(result["presence"]["controls"]["total"], 1)
        self.command(2, "reconcile", earlier, later, report, "--comparison", comparison)
        options = ("--comparison", comparison, "--report", report)
        self.command(2, "review-register", earlier, later, self.target, *options)
        self.command(2, "review-register", earlier, later, sheet, *options, "--html")
        row, = decode(self.target.read_bytes())["cases"]
        self.assertEqual((row["kind"], row["transition"], row["status"]), ("presence", "added", "pending"))
        self.assertIsNone(row["before"])
        self.assertEqual(row["after"]["queued_action"], "UPDATE")
        document = sheet.read_text(encoding="utf-8")
        for term in ("Later only · Sync queue", "Recorded retry count", "Absent", row["source"], row["case_id"]):
            self.assertIn(term, document)
        # Dropping an entire section must not permit a previously clear report to pass.
        result.pop("presence")
        incomplete = self.root / "missing-keys"
        incomplete.write_bytes((encode(result) + "\n").encode())
        self.rejected("reconcile", earlier, later, self.root / "wrong", "--comparison", incomplete)

    def test_changed_operation_survives_both_saved_register_formats(self):
        from examples import delta_example
        from test_delta import updated
        later, comparison, report, sheet = (self.root / name for name in ("changed", "pair", "summary", "view"))
        second = delta_example()
        second["sources"]["sync_queue"]["rows"][0].update(operation="DELETE", attempt_operation="DELETE")
        later.write_bytes(encode(updated(second, "sync_queue")).encode())
        self.command(2, "compare", self.first, later, comparison)
        self.command(2, "reconcile", self.first, later, report, "--comparison", comparison)
        options = ("--comparison", comparison, "--report", report)
        self.command(2, "review-register", self.first, later, self.target, *options)
        self.command(2, "review-register", self.first, later, sheet, *options, "--html")
        row, = decode(self.target.read_bytes())["cases"]
        self.assertEqual((row["kind"], row["status"]), ("operation", "pending"))
        self.assertEqual((row["before"]["action"], row["after"]["action"]), ("UPDATE", "DELETE"))
        self.assertIn(row["case_id"], sheet.read_text(encoding="utf-8"))

    def test_wrong_bin_register_stays_pending_and_cannot_overwrite_evidence(self):
        before = self.files()
        console = self.command(2, *self.inputs, *self.evidence)
        saved = self.target.read_bytes()
        self.assertEqual(self.files(), {**before, self.target: saved})
        register = decode(saved)
        self.assertEqual(saved, (encode(register) + "\n").encode())
        self.assertEqual(register["mode"], "offline_review_register")
        self.assertIs(register["review"], True)
        self.assertEqual(register["outcome"], "hold")
        for flag in ("opening_allowed", "posting_allowed", "promotion_allowed", "publish_allowed", "replay_allowed"):
            self.assertIs(register[flag], False)
        for name, path in (("report_sha256", self.report), ("comparison_sha256", self.comparison)):
            self.assertEqual(register["scope"][name], sha256(before[path]).hexdigest())
        cases = register["cases"]
        self.assertEqual(sum(case["kind"] == "placement" for case in cases), 2)
        self.assertEqual({case["status"] for case in cases}, {"pending"})
        self.assertEqual(len({case["case_id"] for case in cases}), len(cases))
        self.assertEqual(console, "Offline register saved. Review pending. Replay and publication disabled.\n")
        for existing in (*before, self.target):
            with self.subTest(target=existing.name):
                self.rejected(*self.inputs[:-1], existing, *self.evidence)

    def test_html_sheet_requires_exact_evidence_and_writes_one_new_file(self):
        altered = self.root / "altered"
        altered.write_bytes(self.report.read_bytes().removesuffix(b"\n"))
        self.rejected(*self.inputs, *self.evidence[:-1], altered, "--html")
        before = self.files()
        console = self.command(2, *self.inputs, *self.evidence, "--html")
        saved = self.target.read_bytes()
        self.assertEqual(self.files(), {**before, self.target: saved})
        sheet = saved.decode("utf-8")
        self.assertIn("<html", sheet.lower())
        for code in ("A-01", "A-02"):
            self.assertIn(code, sheet)
            self.assertNotIn(code, console)
        self.assertEqual(console, "Offline register saved. Review pending. Replay and publication disabled.\n")
        self.rejected(*self.inputs, *self.evidence, "--html")

    def test_both_saved_files_must_match_the_pair_byte_for_byte(self):
        other, comparison, report = (self.root / name for name in ("shipped", "other-comparison", "other-report"))
        self.command(0, "example", "--shipped", other)
        self.command(0, "compare", self.first, other, comparison)
        self.command(2, "reconcile", self.first, other, report, "--comparison", comparison)
        for index, original, different in ((1, self.comparison, comparison), (3, self.report, report)):
            raw = original.read_bytes()
            for label, data in (("other-pair", different.read_bytes()), ("no-newline", raw[:-1]),
                                ("extra", raw + b"private-marker"), ("missing", None)):
                with self.subTest(source=original.name, fault=label):
                    path = self.root / (original.name + "-" + label)
                    if data is not None:
                        path.write_bytes(data)
                    args = list(self.evidence)
                    args[index] = path
                    self.rejected(*self.inputs, *args)

    def test_all_evidence_paths_are_checked_before_reading_any_input(self):
        from unittest.mock import patch

        args = [*self.inputs, *self.evidence]
        with patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected read")):
            for index in (1, 2, 5, 7):
                self.command(1, *args[:index], self.root, *args[index + 1:])

    def test_required_arguments_and_external_file_boundaries(self):
        for flags in ((), self.evidence[:2], self.evidence[2:], self.evidence[:-1],
                      (*self.evidence, "--private-marker=" + str(self.first))):
            self.rejected(*self.inputs, *flags)
        checkout = self.root / "checkout"
        (checkout / ".git").mkdir(parents=True)
        args = [*self.inputs, *self.evidence]
        for index in (1, 2, 3, 5, 7):
            with self.subTest(index=index):
                source = args[index]
                restricted = checkout / source.name
                if source != self.target:
                    restricted.write_bytes(source.read_bytes())
                self.rejected(*args[:index], restricted, *args[index + 1:])

    def test_cost_declaration_requires_matching_report_and_pin(self):
        decision, priced = self.root / "decision", self.root / "priced"
        self.command(2, "cost-proposal", self.later, decision, "--scope", "all_listed", "--unit-cost", "0.001")
        pin = sha256(decision.read_bytes()).hexdigest()
        cost = ("--opening-decision", decision, "--decision-sha256", pin)
        self.command(2, "reconcile", self.first, self.later, priced, "--comparison", self.comparison, *cost)
        args = (*self.inputs, "--comparison", self.comparison, "--report", priced)
        self.rejected(*self.inputs, *self.evidence, *cost)
        for invalid in ((), cost[:2], cost[2:], (*cost[:-1], "0" * 64)):
            self.rejected(*args, *invalid)
        before = self.files()
        self.assertNotIn(pin, self.command(2, *args, *cost))
        self.assertEqual(self.files(), {**before, self.target: self.target.read_bytes()})
