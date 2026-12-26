"""Recovery image checks that run before opening a disposable SQL transaction."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

import backout_target as target
from snapshot import FIELDS, encode
from verify_volume import fixture


class BackoutTargetTests(TestCase):
    @classmethod
    def setUpClass(cls):
        sources = fixture(later=True)["sources"]
        cls.volume = {name: sources.get(name, {}).get("rows", []) for name in FIELDS}

    def setUp(self):
        self.seed = {name: deepcopy(rows[:1]) for name, rows in self.volume.items()}
        self.sql = Mock()

    def test_complete_opening_keeps_every_nonempty_stream_and_type(self):
        image = target._seed_image(self.volume)
        self.assertEqual({name for name, rows in image.items() if rows},
                         {name for name, rows in self.volume.items() if rows})
        for name, rows in image.items():
            self.assertEqual(encode(rows), encode(self.volume[name]))
        self.assertEqual(len(image["sync_queue"]), 2000)

    def test_recovery_cannot_replace_catalog_or_requeue_old_requests(self):
        for name, changes in (("parts", dict(part_num="Different")),
                              ("colors", dict(rgb_hex="FFFFFF")),
                              ("sync_queue", dict(status="PENDING")),
                              ("sync_queue", dict(attempt_inventory_id=1)),
                              ("sync_queue", dict(has_remote_result=False))):
            with self.subTest(name=name, changes=changes), self.assertRaises(ValueError):
                changed = deepcopy(self.seed)
                changed[name][0].update(changes)
                target.apply(self.sql, self.seed, changed, {})
        self.sql.assert_not_called()

    def test_duplicate_missing_and_malformed_queue_evidence_stops_capture(self):
        for mutate in (lambda row: row.pop("has_processed_at"),
                       lambda row: row.update(retry_count=-1),
                       lambda row: row.update(retry_count=True),
                       lambda row: row.update(has_dispatch_attempt=1),
                       lambda row: row.update(has_remote_result=None),
                       lambda row: row.update(unexpected=True)):
            with self.assertRaises(ValueError):
                invalid = deepcopy(self.seed)
                mutate(invalid["sync_queue"][0])
                target.initialize(self.sql, invalid)
        self.seed["sync_queue"] *= 2
        with self.assertRaises(ValueError):
            target.initialize(self.sql, self.seed)
        self.sql.assert_not_called()

    def test_extra_streams_and_switching_seed_types_are_rejected(self):
        sets = {name: [] for name in FIELDS}
        sets["sets"] = [dict(set_id=1, set_num="Training")]
        target._projection(sets)
        with self.assertRaises(ValueError):
            target._projection(self.seed)
        with self.assertRaises(ValueError):
            target.apply(self.sql, sets, self.seed, {})
        with self.assertRaises(ValueError):
            target.apply(self.sql, self.seed, sets, {})
        for name, rows in (("sets", sets["sets"]), ("build_projects", [dict(build_project_id=1)])):
            with self.subTest(name=name), self.assertRaises(ValueError):
                target.initialize(self.sql, dict(self.seed, **{name: rows}))
        self.sql.assert_not_called()
