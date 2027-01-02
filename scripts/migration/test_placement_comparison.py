"""Fictional mapping, resolution, comparison and drift checks."""

from copy import deepcopy
import unittest

from placement_comparison import compare_placement
from snapshot import digest, encode, identity
from storage_review import _classify, _rows


RELEASE = "a" * 40
PLAN = "b" * 64
source_id = identity("1a715d2b-2146-42b4-b6b0-be40c369a2e7")
target_id = identity("2a715d2b-2146-42b4-b6b0-be40c369a2e7")
PRIVATE = "FICTIONAL-PRIVATE"


def storage_tables():
    # Use the actual projection decoder and classifier. Cabinet, drawer and
    # distinct slots agree independently with the stored physical paths.
    tables = _rows("")
    room = PRIVATE + "-ROOM"
    cabinet = PRIVATE + "-CABINET"
    drawer = room + "/" + cabinet + "/Drawer 1"
    nodes = [
        (1, "TRAIN-R", room, "room", None, room),
        (2, "TRAIN-C", cabinet, "cabinet", 1, room + "/" + cabinet),
        (3, "TRAIN-C-D01", "Drawer 1", "drawer", 2, drawer),
        (4, "TRAIN-C-D01-B01", "Left", "bin", 3, drawer + "/Left"),
        (5, "TRAIN-C-D01-B02", "Right", "bin", 3, drawer + "/Right"),
    ]
    for key, code, name, role, parent, path in nodes:
        tables["locations"].append(dict(location_id=key, location_code=code, location_name=name,
            location_type=role, parent_location_id=parent, full_path=path, is_archived=False,
            sort_order=key, capacity_quantity=20, max_skus=2, allow_new=True, allow_used=True,
            accepts_parts=True, accepts_minifigs=False, accepts_sets=False, test_marker=False,
            allow_color_mixing_override=None, allow_part_mixing_override=None,
            dimensions_length_mm="40", dimensions_width_mm="40", dimensions_height_mm="30"))
    tables["parts"].append(dict(part_id=11, part_num=PRIVATE+"-PART", bricklink_part_num="T-11",
        category_id=None, dimensions_length_mm="8", dimensions_width_mm="8", dimensions_height_mm="5"))
    tables["colors"].append(dict(color_id=3))
    return tables


def review_for(tables):
    return dict(format="brickvault-storage-review-v1", release=RELEASE, plan_sha256=PLAN,
                **_classify(tables, source_id))


def comparison_case(review):
    fit = dict(allowed=True, verified=True, score=0, reasons=["Measured fit"], currentFill=0, projectedFill=2)
    bins = {source_id("locations", n): dict(location_id=target_id("locations", n), revision=1,
                                             physical_quantity=0, check=deepcopy(fit)) for n in (4, 5)}
    return dict(review_sha256=digest(review), release=RELEASE, plan_sha256=PLAN,
                part=source_id("parts", 11), catalog_id=target_id("catalog", 11), catalog_revision=1,
                quantity=1, limit=25, bins=bins,
                shortlist=[dict(source=key, fit=deepcopy(fit), matching_quantity=0, physical_quantity=0)
                           for key in bins])


class PlacementComparisonTests(unittest.TestCase):
    def setUp(self):
        self.tables = storage_tables()
        self.review = review_for(self.tables)
        self.case = comparison_case(self.review)
        leaves = [row for row in self.review["locations"] if row["kind"] == "bin"]
        self.assertEqual({row["source"] for row in leaves}, set(self.case["bins"]))
        self.assertTrue(all(row["address"] and not row["issues"] for row in leaves))
        self.assertFalse(self.review["parts"][0]["issues"])

    def assert_unresolved(self, review, case):
        requests = []

        def get(path):
            requests.append(path)
            self.fail("Unresolved storage evidence reached the inventory reader")

        result = compare_placement(review, case, get)
        self.assertEqual(requests, [])
        self.assertEqual(result["status"], "unresolved")
        self.assertIsInstance(result["differences"], list)
        self.assertTrue(result["differences"])
        self.assertNotIn(PRIVATE, encode(result))

    def test_capture_case_and_release_pins_must_agree(self):
        for field, value in (("release", "c"*40), ("plan_sha256", "d"*64), ("review_sha256", "e"*64)):
            with self.subTest(field=field):
                self.assert_unresolved(self.review, {**self.case, field: value})
        drift = deepcopy(self.review)
        drift["locations"][-1]["piece_limit"] += 1
        self.assert_unresolved(drift, self.case)

    def test_source_must_be_inactive_and_never_enabled_for_publication(self):
        for flag in ("active", "publish_allowed"):
            with self.subTest(flag=flag):
                review = {**self.review, flag: True}
                self.assert_unresolved(review, comparison_case(review))

    def test_inactive_leaf_container_and_unstable_hierarchy(self):
        for change in (dict(is_archived=True), dict(location_type="shelf"),
                       dict(parent_location_id=999), dict(full_path=PRIVATE+"-CHANGED-PATH")):
            with self.subTest(change=next(iter(change))):
                tables = deepcopy(self.tables)
                tables["locations"][-1].update(change)
                review = review_for(tables)
                self.assert_unresolved(review, comparison_case(review))

    def test_unresolved_lock_and_alias_cannot_grant_eligibility(self):
        tables = deepcopy(self.tables)
        tables["location_part_color_locks"].append(dict(location_id=4, part_num=PRIVATE+"-UNKNOWN", color_id=3))
        review = review_for(tables)
        self.assertIn("unresolved_lock_part", review["restrictions"][0]["issues"])
        self.assert_unresolved(review, comparison_case(review))
        for label, status in ((PRIVATE+"-ALIAS", "review"), ("TRAIN-C-D01-B02", "conflict")):
            with self.subTest(status=status):
                tables = deepcopy(self.tables)
                tables["location_code_aliases"].append(dict(alias_id=1, location_id=4, alias_code=label,
                                                            retired_at=None, expires_at=None))
                review = review_for(tables)
                self.assertEqual(review["aliases"][0]["status"], status)
                self.assert_unresolved(review, comparison_case(review))

    def test_ambiguous_or_unmapped_identities_stop_before_reads(self):
        left, right = self.case["bins"]
        duplicate = deepcopy(self.case)
        duplicate["bins"][right]["location_id"] = duplicate["bins"][left]["location_id"]
        self.assert_unresolved(self.review, duplicate)
        absent = deepcopy(self.case)
        del absent["bins"][right]
        absent["shortlist"].pop()
        self.assert_unresolved(self.review, absent)
        self.assert_unresolved(self.review, {**self.case, "part":source_id("parts", 77)})
        self.assert_unresolved(self.review, {**self.case, "catalog_id":PRIVATE+"-NOT-AN-ID"})

    def test_quantities_limits_and_revisions_require_valid_integers(self):
        for field, value in (("quantity", 0), ("quantity", 1_000_001), ("quantity", True),
                             ("limit", 0), ("catalog_revision", 0)):
            with self.subTest(field=field, value=value):
                self.assert_unresolved(self.review, {**self.case, field:value})
        case = deepcopy(self.case)
        case["bins"][source_id("locations", 4)]["revision"] = 0
        self.assert_unresolved(self.review, case)

    def test_malformed_shortlist_cannot_be_compared(self):
        first, second = self.case["shortlist"]
        for rows in ([first, first], [{**first, "source":source_id("locations", 88)}],
                     [{**second, "physical_quantity":-1}], [{**first, "fit":None}]):
            with self.subTest(rows=len(rows), fields=list(rows[0])):
                self.assert_unresolved(self.review, {**self.case, "shortlist":rows})


class PlacementReadTests(unittest.TestCase):
    def setUp(self):
        tables = storage_tables()
        tables["location_part_color_locks"] = [dict(location_id=4, part_num="T-11", color_id=3)]
        tables["location_code_aliases"] = [dict(alias_id=1, location_id=4, alias_code="TRAIN-LEFT",
                                                expires_at=None, retired_at=None)]
        self.review = review_for(tables)
        self.case = comparison_case(self.review)
        catalog = self.case["catalog_id"]
        self.case["locks"] = {self.review["restrictions"][0]["source"]: dict(catalog_id=catalog, color_id=3)}
        self.case["aliases"] = {self.review["aliases"][0]["source"]: "TRAIN-LEFT"}
        self.bins = [dict(id=target_id("locations", key), code=f"TRAIN-C-D01-B0{key-3}", revision=1)
                     for key in (4, 5)]
        self.lock = dict(locationId=self.bins[0]["id"], part=dict(catalogId=catalog, colorId=3))
        self.alias = self.bins[0]
        self.fit = dict(allowed=True, verified=True, score=0, reasons=["Measured fit"], currentFill=0.0, projectedFill=2.0)
        self.suggestions = [dict(location=row, fit=deepcopy(self.fit), matchingQuantity=0,
                                 physicalQuantity=0) for row in self.bins]
        self.reads = []

    def get(self, path):
        self.reads.append(path)
        catalog = self.case["catalog_id"]
        if path == "export?scope=reference":
            return dict(complete=True, scope="foundation-reference", catalog=[
                dict(id=catalog, revision=1, integrationEligible=True, itemType="part", colorId=3)])
        if path == "storage-rules":
            return dict(policy=dict(mixColors=False, mixParts=False, consolidate=True, maxFillPercent=90),
                        items=[dict(catalogId=catalog, catalogRevision=1, loosePercent=65, stackedPercent=65,
                                    lengthMm=8, widthMm=8, heightMm=5)],
                        bins=[dict(locationId=row["id"], cabinet=PRIVATE+"-CABINET", drawer=1, slot=i,
                                   lengthMm=40, widthMm=40, heightMm=30, storageType="part", sortOrder=i+3,
                                   condition="any", skuLimit=2, mixParts=None, mixColors=None)
                              for i, row in enumerate(self.bins, 1)])
        if path == "bin-locks":
            return dict(policy=dict(enabled=True), locks=[deepcopy(self.lock)])
        if path == "locations/lookup?label=TRAIN-LEFT":
            return dict(complete=True, isCanonical=False, matchedLabel="TRAIN-LEFT",
                        bin=dict(archived=False, location=self.alias))
        if path.startswith("locations/") and path.endswith("/capacity"):
            location, = [row for row in self.bins if row["id"] in path]
            return dict(complete=True, scope="location-capacity", bin=dict(archived=False, location=location,
                        capacity=dict(pieceLimit=20), physicalQuantity=0))
        if path.startswith("storage-rules/check?"):
            return deepcopy(self.fit)
        if path.startswith("receiving/intake/add-part/bins?"):
            return dict(bins=deepcopy(self.suggestions))
        self.fail("Unexpected resource")

    def compare(self, reader=None):
        result = compare_placement(self.review, self.case, reader or self.get)
        self.assertNotIn(PRIVATE, encode(result))
        self.assertFalse(result["active"] or result["publish_allowed"])
        return result

    def test_binding_and_drift_are_separate_from_the_rank(self):
        self.assertEqual(self.compare()["status"], "match")
        self.lock["part"]["colorId"] = 8
        self.alias = self.bins[1]
        self.suggestions.reverse()
        self.suggestions[0]["fit"]["reasons"] = ["Other"]
        result = self.compare()
        self.assertEqual(result["status"], "different")
        self.assertEqual({d["field"] for d in result["differences"]},
                         {"alias", "lock.color", "rank", "suggestion.reasons"})

    def test_canonical_case_order_survives_json_round_trip(self):
        self.lock["part"]["colorId"] = 9
        expected = self.compare()
        self.assertEqual(expected["differences"], [dict(field="lock.color", bin=1)])
        self.case["bins"] = dict(reversed(list(self.case["bins"].items())))
        self.assertEqual(self.compare(), expected)

    def test_unavailable_alias_does_not_echo_reader_error(self):
        def missing(path):
            if path.startswith("locations/lookup?"):
                raise AssertionError(f"GET {path} returned 404 for {PRIVATE}")
            return self.get(path)
        result = self.compare(missing)
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["differences"], [dict(field="incomplete_read")])
        self.assertNotIn("TRAIN-LEFT", encode(result))

    def test_projected_fill_and_physical_occupancy_are_independent(self):
        self.fit["projectedFill"] = 7.25
        self.case["shortlist"].pop()
        self.suggestions.pop()
        right = list(self.case["bins"])[1]
        self.case["bins"][right]["physical_quantity"] = 2
        result = self.compare()
        self.assertEqual(result["status"], "different")
        self.assertIn(dict(bin=2, field="occupancy"), result["differences"])
        self.assertIn(dict(bin=2, field="check.projectedFill"), result["differences"])

    def test_omitted_bin_is_not_classified_as_forbidden(self):
        self.suggestions.pop()
        self.assertEqual(self.compare()["differences"], [dict(field="missing_suggestion", bin=2, rank=2)])

    def test_changes_during_replay_cannot_be_passed_off_as_a_difference(self):
        def unstable(path):
            if path == "storage-rules" and path in self.reads:
                self.suggestions[0]["fit"]["score"] += 1
            return self.get(path)
        self.assertEqual(self.compare(unstable)["status"], "unresolved")
