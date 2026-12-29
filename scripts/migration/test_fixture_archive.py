"""Faults around the real PostgreSQL restores exercised by verify_catchup."""

from dataclasses import replace
from hashlib import sha256
from unittest import TestCase
from unittest.mock import Mock, patch

from fixture_archive import _Receipt, restore_seed
from snapshot import digest


class FixtureArchiveTests(TestCase):
    def setUp(self):
        self.seed = {"sets": [{"set_id": 1}]}
        data = b"PGDMPfictional"
        self.receipt = _Receipt(sha256(data).hexdigest(), data, digest(self.seed),
                                 sha256(b"empty").hexdigest(), sha256(b"schema").hexdigest(), 1)
        self.sql = Mock()
        self.sql.side_effect = [b"2", b"t"]
        self.sql.schema_definition.side_effect = [b"empty", b"schema"]

    def test_changed_seed_or_damaged_dump_never_reaches_target(self):
        for receipt, seed in ((self.receipt, {}), (replace(self.receipt, _archive=b"PGDMPbroken"), self.seed)):
            with self.assertRaises(ValueError):
                restore_seed(self.sql, receipt, seed)
        self.sql.assert_not_called()
        self.sql.restore_backout.assert_not_called()

    def test_source_or_occupied_database_cannot_be_a_target(self):
        self.sql.side_effect = [b"1", b"", b"2"]
        self.sql.schema_definition.return_value = b"occupied"
        self.sql.schema_definition.side_effect = None
        for _ in range(3):
            with self.assertRaises(ValueError):
                restore_seed(self.sql, self.receipt, self.seed)
        self.sql.restore_backout.assert_not_called()

    @patch("fixture_archive.backout_target.read")
    def test_reject_schema_drift_before_using_restored_functions(self, read):
        self.sql.schema_definition.side_effect = [b"empty", b"altered"]
        with self.assertRaises(ValueError):
            restore_seed(self.sql, self.receipt, self.seed)
        self.sql.restore_backout.assert_called_once_with(self.receipt._archive)
        read.assert_not_called()

    @patch("fixture_archive.backout_target.read")
    def test_origin_rows_and_absence_of_a_proof_are_each_required(self, read):
        for rows, proof, origin in (({}, None, b"t"), (self.seed, {}, b"t"), (self.seed, None, b"f")):
            self.sql.schema_definition.side_effect = [b"empty", b"schema"]
            self.sql.side_effect = [b"2", origin]
            read.return_value = rows, proof
            with self.assertRaises(ValueError):
                restore_seed(self.sql, self.receipt, self.seed)
