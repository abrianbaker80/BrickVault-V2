"""Guard and identity checks for the private, inactive storage review."""

from client_evidence import ClientEvidence
from client_example import client_example
from examples import example
from isolated import capture
from snapshot import decode, digest, encode, identity
from storage_review import _FIELDS, _exact, _query, _settings, review_storage
from test_database_audit import FictionalRestore
from test_schema_reference import reference_example


class StorageReviewTests(FictionalRestore):
    release = "75" * 20

    def setUp(self):
        super().setUp()
        fixture = example(interrupted=True)
        installation = fixture["installation"]
        fixture["snapshot"] = identity(installation)("snapshot", self.manifest["backup_id"])
        self.capture = capture(self.read, installation=installation, archive_sha256=fixture["archive_sha256"],
                               manifest=self.manifest, reviewed=self.reviewed,
                               reference=reference_example(self.sources, self.reviewed),
                               clients=ClientEvidence(**client_example(fixture, interrupted=True)))
        self.calls.clear()
        self.rows = []
        for name in ("parts", "locations", "colors"):
            for data in self.sources[name]["rows"]:
                fields = dict(data)
                if name != "colors":
                    fields.update(dimensions_length_mm=None, dimensions_width_mm=None, dimensions_height_mm=None)
                if name == "locations":
                    fields.update(location_name=data["location_code"], full_path=data["location_code"],
                                  sort_order=10, location_type="bin", capacity_quantity=None, max_skus=None,
                                  allow_new=True, allow_used=True, accepts_parts=True, accepts_minifigs=False,
                                  accepts_sets=False, allow_part_mixing_override=None,
                                  allow_color_mixing_override=False, test_marker=False)
                elif name == "parts":
                    fields["category_id"] = None
                else:
                    fields = {"color_id": data["color_id"]}
                self.rows.append([name, fields])

    def _read(self, statement):
        if _query() in statement:
            self.assertIn("^brickvault_restore_", statement)
            self.assertIn(digest("observer"), statement)
            self.assertNotIn("user_preferences", statement)
            self.calls["storage"] += 1
            return digest("observer") + "\n" + "\n".join(map(encode, self.rows)) + "\nbv_audit_complete"
        response = self.read(statement)
        if "bv_archive_rows_v1" in statement:
            response = "\n".join(line for line in response.splitlines()
                                 if not line.startswith("[") or decode(line)[0] in _FIELDS)
        return response

    def test_capture_and_release_bound_without_configuration_writes(self):
        report = review_storage(self._read, self.capture, release=self.release)
        self.assertEqual(self.calls, {"storage": 2, "archive": 2, "probe": 2})
        self.assertEqual(report["release"], self.release)
        self.assertEqual(report["release_source"], "caller")
        self.assertFalse(report["active"] or report["publish_allowed"])
        self.assertEqual(report["dispositions"], {"bin": 2})
        self.assertEqual(report["parts"][0]["loose_percent"], 65)
        self.assertEqual(report["settings"]["location_allow_part_mixing"]["source"], "absent")
        self.assertEqual(report["locations"][0]["mixing"]["part"], dict(override=None, effective=False))
        self.assertEqual(report["locations"][0]["mixing"]["color"], dict(override=False, effective=False))
        self.assertEqual(report, review_storage(self._read, self.capture, release=self.release))

    def test_rejects_a_changed_read_or_a_changed_full_record_with_unchanged_keys(self):
        for stage in ("storage", "archive"):
            self.calls.clear()

            def changed(statement):
                response = self._read(statement)
                if self.calls[stage] == 2:
                    if stage == "storage":
                        return response.replace('"allow_new":true', '"allow_new":false')
                    old = digest(["locations", self.sources["locations"]["rows"]])
                    return response.replace(old, digest("new notes"))
                return response

            with self.subTest(stage=stage), self.assertRaises(ValueError):
                review_storage(changed, self.capture, release=self.release)

    def test_no_partial_report_for_incomplete_capture_or_unsafe_setting(self):
        self.rows.pop()
        with self.assertRaises(ValueError):
            review_storage(self._read, self.capture, release=self.release)
        self.calls.clear()
        with self.assertRaises(ValueError):
            review_storage(self._read, self.capture, release="0" * 40)
        self.assertFalse(self.calls)
        with self.assertRaises(ValueError):
            _settings([dict(setting_key="unrelated", setting_value="ignored")])

    def test_setting_and_measurement_precision_cannot_silently_change(self):
        report = _settings([dict(setting_key="location_allow_part_mixing", setting_value="False"),
                            dict(setting_key="location_practical_volume_mode", setting_value="perhaps"),
                            dict(setting_key="location_max_bin_fill_percent", setting_value="87.5")])
        self.assertEqual(report["location_allow_part_mixing"], dict(source="stored", value=False))
        self.assertEqual(report["location_max_bin_fill_percent"], dict(source="review", value=None))
        self.assertEqual(report["location_practical_volume_mode"], dict(source="review", value=None))
        for number in ("NaN", "Infinity", "-1", "0.995", "1.0000000000000000000000000000001"):
            self.assertIsNone(_exact(number, 0, 1, 100))
