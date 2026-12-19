"""Fictional source directories and SQL members only."""

from hashlib import sha256
from unittest import TestCase

from package_audit import assess_package


class PackageAuditTests(TestCase):
    def setUp(self):
        self.setup = ("001_setup.sql", sha256(b"SELECT 1;\n").hexdigest())
        self.next = ("002_bins.sql", sha256(b"SELECT 2;\n").hexdigest())
        self.inputs = dict(archive_root="/srv/fiction", configured_root="/srv/fiction",
                           service_directory="/srv/fiction/backend", packaged=[self.next, self.setup],
                           reviewed=dict([self.setup, self.next]))

    def check(self, **changes):
        return assess_package(**(self.inputs | changes))

    def test_exact_match_gives_no_authority(self):
        self.assertEqual(self.check(), dict(issues=[], missing=0, additional=0, changed=0,
                                           opening_allowed=False, promotion_allowed=False, publish_allowed=False))

    def test_stale_tree_and_missing_migrations_are_both_reported(self):
        result = self.check(service_directory="/srv/fiction-new/backend", packaged=[self.setup])
        self.assertEqual(result["issues"], ["service_directory_mismatch", "missing_migrations"])
        self.assertEqual(result["missing"], 1)
        self.assertEqual(self.check(packaged=[])["missing"], 2)
        self.assertEqual(self.check(configured_root="/srv/old")["issues"], ["configured_root_mismatch"])
        self.assertEqual(self.check(service_directory="/srv/fiction/backend/tmp")["issues"],
                         ["service_directory_mismatch"])
        for private in ("fiction", self.next[0], self.setup[0], self.setup[1]):
            self.assertNotIn(private, str(result))

    def test_substitution_and_historical_digest_do_not_pass(self):
        stripped = sha256(b"SELECT 1;").hexdigest()
        result = self.check(packaged=[(self.setup[0], stripped), ("003_new.sql", self.next[1])])
        self.assertEqual(result["issues"], ["missing_migrations", "additional_migrations", "changed_migrations"])
        self.assertEqual((result["missing"], result["additional"], result["changed"]), (1, 1, 1))

    def test_reject_ambiguous_path_without_resolving_it(self):
        for field in ("archive_root", "configured_root", "service_directory"):
            for path in (None, "/", "srv/app", "//srv/app", "/srv/app/", "/srv//app",
                         "/srv/./app", "/srv/../app", "/srv/%i", "/srv/$APP", "/srv\\app", "/srv/app\n"):
                with self.subTest(field=field, path=path), self.assertRaises(ValueError):
                    self.check(**{field: path})

    def test_reject_malformed_or_duplicate_members_and_incomplete_review(self):
        name, checksum = self.setup
        for entries in ([self.setup, self.setup], [self.setup, (name, self.next[1])],
                        [(name,)], [(name, "abc")], [("dir/item.sql", checksum)],
                        [("../item.sql", checksum)], [("notes.txt", checksum)], dict([self.setup])):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                self.check(packaged=entries)
        for invalid in ({}, {name: [checksum]}, {name: "bad"}, {"other/file.sql": checksum}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.check(reviewed=invalid)
