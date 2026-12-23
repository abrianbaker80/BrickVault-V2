"""A fictional restore with source names deliberately omitted from its projection."""

from copy import deepcopy
from hashlib import sha256

from client_evidence import ClientEvidence
from client_example import client_example
from count_sheet import count_sheet, located_count_sheet
from examples import example, uid
from isolated import capture
from opening import opening_plan
from physical_evidence import physical_worksheet
from snapshot import LEGACY_RESTORED, decode, digest, encode, identity
from test_database_audit import FictionalRestore
from test_schema_reference import reference_example


RELEASE = "56" * 20


class NamedCountTests(FictionalRestore):
    def setUp(self):
        super().setUp()
        entry = self.sources["locations"]
        self.locations = entry["rows"]
        self.locations[0]["parent_location_id"] = 23
        self.locations[1]["parent_location_id"] = 24
        for key, code, parent, archived in ((23, None, 27, False), (24, None, 27, False),
                                             (25, "A-03", 23, False), (26, "A-02", 24, True),
                                             (27, None, None, False)):
            self.locations.append(dict(location_id=key, location_code=code,
                                       parent_location_id=parent, is_archived=archived))
        entry["count"] = self.manifest["row_counts"]["public.locations"] = len(self.locations)
        self.names = {21: "Bin 1", 22: "Bin 1", 23: "Drawer Z", 24: "Drawer A", 25: "Hidden",
                      26: "Bin 1", 27: "Shelf & <img>"}

    def _read(self, sql):
        records = [dict(r, location_name=self.names[r["location_id"]]) for r in self.locations]
        if "location_name" in sql:
            self.assertIn("^brickvault_restore_", sql)
            self.assertIn(digest("observer"), sql)
            self.assertNotIn("full_path", sql)
            self.calls["names"] += 1
            return digest("observer") + "\n" + "\n".join(map(encode, records)) + "\nbv_audit_complete"
        response = self.read(sql)
        if "bv_archive_rows_v1" in sql:
            old = digest(["locations", self.locations])
            response = response.replace(old, digest(["locations", records]))
            if sql.count("FROM public.") == 1:
                self.assertIn('FROM public."locations"', sql)
                response = "\n".join(line for line in response.splitlines()
                                     if not line.startswith("[") or line.startswith('["locations",'))
        return response

    def prepare(self):
        fixture = example(interrupted=True)
        installation = fixture["installation"]
        fixture["snapshot"] = identity(installation)("snapshot", self.manifest["backup_id"])
        self.later = capture(self._read, installation=installation, archive_sha256=fixture["archive_sha256"],
                             manifest=self.manifest, reviewed=self.reviewed,
                             reference=reference_example(self.sources, self.reviewed),
                             clients=ClientEvidence(**client_example(fixture, interrupted=True)))
        data, proof = self.later
        plan = opening_plan(data, **proof)
        self.seal = plan["runs"][0]["plan_sha256"]
        self.sheet = physical_worksheet(plan, release=RELEASE)
        self.calls.clear()

    def render(self, rows=None, read=None):
        return located_count_sheet(read or self._read, self.later, self.sheet if rows is None else rows,
                                   release=RELEASE, plan_sha256=self.seal)

    def test_print_paths_in_walking_order_retaining_each_reference_and_seal(self):
        self.prepare()
        before = deepcopy(self.sheet)
        old = count_sheet(self.sheet, release=RELEASE, plan_sha256=self.seal)
        html = self.render(self.sheet[::-1])
        self.assertEqual(self.calls, {"probe": 2, "archive": 2, "names": 2})
        self.assertEqual(self.sheet, before)
        self.assertEqual(self.render(), html)
        self.assertEqual(old, count_sheet(before, release=RELEASE, plan_sha256=self.seal))
        self.assertNotIn("Drawer", old)
        self.assertLess(html.index("Drawer A"), html.index("Drawer Z"))
        self.assertEqual(html.count("Shelf &amp; &lt;img&gt; / Drawer A / Bin 1"), 3)
        self.assertEqual(html.count("Code A-02"), 3)
        self.assertIn("Lot 11", html)
        self.assertIn("Listing 999", html)
        for row in before:
            self.assertEqual(html.count(row["position_id"]), 1)
        for private in ("Hidden", "A-03", "Similar paths", "<img>", "quantity", "1.2320"):
            self.assertNotIn(private, html)

    def test_ambiguous_active_paths_outside_the_subset_warn_without_merging(self):
        self.names[25] = "BIN-1"
        self.prepare()
        row = self.sheet[0]
        html = self.render([row])
        self.assertEqual(html.count("Similar paths. Check the code."), 1)
        self.assertNotIn("A-03", html)
        self.assertNotIn("Drawer A", html)
        self.names[24] = self.names[23]
        self.prepare()
        html = self.render()
        self.assertEqual(html.count("Similar paths."), 4)
        self.assertEqual(html.count("<tbody "), 2)

    def test_foreign_or_modified_rows_are_rejected_before_query(self):
        self.prepare()
        row = self.sheet[0]
        for edit in (dict(position_id=uid(55)), dict(location_id=uid(56)), dict(bin_code="A-02"),
                     dict(lot=uid(57)), dict(identity=dict(row["identity"], item_no="Other"))):
            with self.assertRaises(ValueError):
                self.render([dict(row, **edit)])
        self.assertFalse(self.calls)

    def test_requires_pinned_v4_and_this_plan_even_for_an_empty_subset(self):
        self.prepare()
        data, proof = self.later
        with self.assertRaises(ValueError):
            self.later = data + b" ", proof
            self.render([])
        with self.assertRaises(ValueError):
            located_count_sheet(self._read, (data, proof), [], release=RELEASE, plan_sha256="ab" * 32)
        legacy = dict(decode(data), format=LEGACY_RESTORED)
        legacy.pop("archive_roots")
        raw = encode(legacy).encode()
        self.later = raw, proof | dict(capture_sha256=sha256(raw).hexdigest())
        with self.assertRaisesRegex(ValueError, "version 4"):
            self.render([])
        self.assertFalse(self.calls)

    def test_name_only_drift_before_and_during_count_preparation(self):
        self.prepare()
        self.names[21] = "Changed"
        with self.assertRaisesRegex(ValueError, "differ"):
            self.render()
        self.assertFalse(self.calls["names"])

        def drift(sql):
            answer = self._read(sql)
            if self.calls["names"] == 2:
                self.names[21] = "Changed again"
            return answer

        self.prepare()
        with self.assertRaisesRegex(ValueError, "differ"):
            self.render(read=drift)

    def test_untrusted_session_changed_probe_or_wrong_projected_values_rejected(self):
        self.prepare()
        for old, new in ((digest("observer"), digest("other")), ("180000", "180001"),
                         ('"A-01"', '"A-77"'), ('"parent_location_id":23', '"parent_location_id":24'),
                         ('"is_archived":false', '"is_archived":0')):
            def drift(sql):
                answer = self._read(sql)
                return answer if "bv_archive_rows_v1" in sql else answer.replace(old, new)
            with self.subTest(field=old), self.assertRaises(ValueError):
                self.render(read=drift)

    def test_changed_name_between_reads_blocks_the_sheet(self):
        self.prepare()

        def drift(sql):
            answer = self._read(sql)
            return answer.replace("Drawer A", "Drawer B") if self.calls["names"] == 2 else answer

        with self.assertRaisesRegex(ValueError, "changed while"):
            self.render(read=drift)

    def test_unsupported_names_invalid_or_archived_ancestors_block_printing(self):
        for name in (None, "", " ", "One\nTwo", "One\u202eTwo", "One / Two"):
            self.names[23] = name
            self.prepare()
            with self.assertRaises(ValueError):
                self.render()
        self.names[23] = "Drawer Z"
        for parent in (23, 26, 999):
            self.locations[2]["parent_location_id"] = parent
            self.prepare()
            with self.assertRaisesRegex(ValueError, "ancestry"):
                self.render()
