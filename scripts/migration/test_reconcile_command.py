"""Check operator report files, status and rejection without leaking source data."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import rehearse
from snapshot import decode


class ReconcileCommandTests(TestCase):
    def test_both_reports_require_review_and_preserve_existing_files(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            first = str(Path(directory) / "first.json")
            self.assertEqual(rehearse.main(["example", first]), 0)
            for option in ("--shipped", "--wrong-bin"):
                later = first + option
                self.assertEqual(rehearse.main(["example", option, later]), 0)
                destination = Path(later + ".report")
                args = ["reconcile", first, later, str(destination)]
                self.assertEqual(rehearse.main(args), 2)
                saved = destination.read_bytes()
                report = decode(saved)
                for flag in ("opening_allowed", "promotion_allowed", "publish_allowed"):
                    self.assertIs(report[flag], False)
                self.assertTrue(report["review"])
                for source in (first, later):
                    self.assertIn(sha256(Path(source).read_bytes()).hexdigest().encode(), saved)
                self.assertEqual(rehearse.main(args), 1)
                self.assertEqual(destination.read_bytes(), saved)
                self.assertNotIn(directory, output.getvalue())
                self.assertNotIn("Fiction-1", output.getvalue())

    def test_argument_errors_cannot_signal_a_saved_report_or_repeat_private_paths(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            private = str(Path(directory) / "private-source")
            target = str(Path(directory) / "report")
            for args in (["reconcile", private, private], ["reconcile", private, private, target, private],
                         ["reconcile", "--private=" + private, private, private, target], [private]):
                self.assertEqual(rehearse.main(args), 1)
            self.assertFalse(Path(target).exists())
            self.assertNotIn(directory, output.getvalue() + errors.getvalue())
            self.assertIn("--help", errors.getvalue())
            with self.assertRaises(SystemExit) as help_result:
                rehearse.main(["reconcile", "--help"])
            self.assertEqual(help_result.exception.code, 0)

    def test_reversed_inputs_and_non_sources_leave_no_output(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            first, second, result = (str(Path(directory) / name) for name in ("a", "b", "out"))
            self.assertEqual(rehearse.main(["example", first]), 0)
            self.assertEqual(rehearse.main(["example", "--shipped", second]), 0)
            self.assertEqual(rehearse.main(["reconcile", second, first, result]), 1)
            self.assertFalse(Path(result).exists())
            self.assertEqual(rehearse.main(["reconcile", first, second, result]), 2)
            self.assertEqual(rehearse.main(["reconcile", first, result, result + ".new"]), 1)
            self.assertFalse(Path(result + ".new").exists())
