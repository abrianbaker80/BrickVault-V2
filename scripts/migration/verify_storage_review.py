"""Check the storage projection on a fresh, disposable PostgreSQL cluster."""

from pathlib import Path

from snapshot import identity
from storage_review import _classify, _query, _rows
from values import require


def verify_storage_review(sql):
    sql(Path(__file__).with_name("storage_review_fixture.sql").read_text(encoding="utf-8"))
    before = sql(_query())
    require(before == sql(_query()))
    require(b"fixture-unrelated-value" not in before and b"fixture_unrelated_setting" not in before)
    require(b"Fictional measured bin" not in before)
    identify = identity("5ef13aae-97c1-4a13-92da-b28c2020e55e")
    review = _classify(_rows(before.decode()), identify)
    require(review["active"] is False and review["publish_allowed"] is False)
    require(review["dispositions"] == dict(bin=2, archived=1, placeholder=1, container=3))
    require(review["settings"]["location_max_bin_fill_percent"] == dict(value=85, source="stored"))
    measured, unmeasured = [row for row in review["locations"] if row["kind"] == "bin"]
    require(measured["address"] == dict(cabinet="Fixture cabinet", drawer=1, slot=1))
    require(measured["piece_limit"] == 80 and measured["sku_limit"] == 2)
    require(measured["storage_types"] == ["part"] and measured["conditions"] == ["used"])
    require(measured["mixing"]["part"] == dict(override=False, effective=False))
    require(measured["dimensions_mm"] == ["120", "80", "40"] and not measured["issues"])
    require(measured["storage_profile"] == "part" and unmeasured["storage_profile"] == "part+minifigure+set")
    require(unmeasured["issues"] == ["unmeasured"])
    for flags, expected in (((True, True, False), "part+minifigure"), ((True, False, True), "part+set"),
                            ((False, True, True), "minifigure+set"), ((False, False, False), None),
                            ((True, None, False), None)):
        sample = _rows(before.decode())
        sample["locations"][4].update(accepts_parts=flags[0], accepts_minifigs=flags[1], accepts_sets=flags[2])
        mixed = _classify(sample, identify)["locations"][4]
        require(mixed["storage_profile"] == expected and tuple(mixed["storage_flags"].values()) == flags)
        require(("review_storage_profile" in mixed["issues"]) == (expected is None))
    require(unmeasured["mixing"]["color"] == dict(override=True, effective=True))
    require([r["status"] for r in review["aliases"]] == ["retired", "conflict", "conflict", "review"])
    first, other = review["parts"]
    require(first["loose_percent"] == 73 and first["stacked_percent"] == 80 and not first["issues"])
    require(other["dimensions_mm"] is None and other["issues"] == ["unmeasured"])
    lock, preference = review["restrictions"]
    require(lock["kind"] == "lock" and lock["part"] == first["source"] and lock["location"] == measured["source"])
    require(preference["kind"] == "preference" and preference["preference"] == "same_part_ok")
    require(lock["color"] != preference["color"] and not lock["issues"] and not preference["issues"])

    # Alter only the fictional source. A conflicting section cannot inherit
    # the previous report, even though all source keys remain the same.
    sql("""UPDATE public.locations SET full_path='inconsistent path',allow_part_mixing_override=NULL WHERE location_id=103;
        UPDATE public.locations SET notes='smk-omitted' WHERE location_id=104;
        UPDATE public.parts SET bricklink_part_num='fixture-plate' WHERE part_id=202;
        UPDATE public.category_packing_ratios SET packing_efficiency_loose=0.735;""")
    after = sql(_query())
    require(before != after and b"smk-omitted" not in after)
    nested = _rows(before.decode())
    layout = nested["locations"]
    layout.append(dict(layout[0], location_id=110, location_name="Area", location_type="area",
                       location_code="FIX-A01", full_path="Fixture room/Area", parent_location_id=100))
    for row in layout:
        if row["location_id"] == 101:
            row["parent_location_id"] = 110
        row["full_path"] = row["full_path"].replace("Fixture room/Fixture", "Fixture room/Area/Fixture")
    candidate = _classify(nested, identify)["locations"][3]
    require(candidate["legacy_cabinet_key"] == "Area" and candidate["cabinet_ancestors"] == ["Fixture cabinet"])
    require(candidate["address"] is None and "review_cabinet_hierarchy" in candidate["issues"])
    mislabeled = _rows(before.decode())
    mislabeled["locations"][2]["location_name"] = "Drawer 2"
    for row in mislabeled["locations"]:
        row["full_path"] = row["full_path"].replace("Fixture drawer", "Drawer 2")
    mislabeled["locations"][4]["location_code"] = "FIX-C01-D01-B02 "
    mislabeled["location_code_aliases"][3]["alias_code"] = "A\u00df"
    result = _classify(mislabeled, identify)
    require("review_drawer_hierarchy" in result["locations"][3]["issues"])
    require("review_path" not in result["locations"][3]["issues"] and result["locations"][3]["address"] is None)
    require("review_label" in result["locations"][4]["issues"] and result["aliases"][3]["status"] == "invalid_label")
    incomplete = _rows(before.decode())
    incomplete["app_settings"][0]["setting_value"] = None
    incomplete["category_packing_ratios"][0].update(packing_efficiency=None, packing_efficiency_loose=None)
    incomplete["locations"][5].update(location_name=None, location_type=None, full_path=None)
    incomplete["locations"][2]["location_code"] = "FIX-C01-D02"
    incomplete["location_code_aliases"][3]["alias_code"] = None
    candidate = _classify(incomplete, identify)
    require(candidate["locations"][3]["address"] is None)
    require("review_drawer_hierarchy" in candidate["locations"][3]["issues"])
    require("incomplete_location" in candidate["locations"][5]["issues"])
    require(candidate["aliases"][3]["status"] == "invalid_label")
    require(candidate["parts"][0]["loose_percent"] == candidate["parts"][0]["stacked_percent"] == 65)
    require(candidate["settings"][incomplete["app_settings"][0]["setting_key"]]["source"] == "review")
    rows = _rows(after.decode())
    # The source FK forbids a missing color. Inject an incomplete projection
    # at the report boundary to verify it never resolves a different color.
    rows["colors"] = [row for row in rows["colors"] if row["color_id"] != 401]
    changed = _classify(rows, identify)
    revised = next(row for row in changed["locations"] if row["source"] == measured["source"])
    require(revised["address"] is None and "review_path" in revised["issues"])
    require(revised["mixing"]["part"] == dict(override=None, effective=True))
    require(changed["dispositions"]["placeholder"] == 2)
    require(set(changed["restrictions"][0]["issues"]) == {"unmapped_color", "unresolved_lock_part"})
    require("review_packing_precision" in changed["parts"][0]["issues"])
    require(changed["parts"][0]["loose_percent"] is None)
    print("Fictional storage review verified. Overrides, mixed profiles, missing measurements, "
          "packing precision, locks and conflicting identities remain inert.")
