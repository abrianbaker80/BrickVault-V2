"""Compare a fictional storage review with signed-in placement reads in a fresh lab."""

from uuid import uuid4

from snapshot import digest, identity
from storage_review import _FIELDS, _classify

CABINET = "Training"
ITEM = "TRAIN-PLACEMENT-PLATE"
HEADERS = {"X-BV-Location-Contract": "2", "X-BV-Storage-Rules": "1"}
BINS = (
    ("Measured bin", (20, 20, 20), None),
    ("Clearance check bin", (9.75, 20, 20), True),
    ("Unmeasured bin", (None, None, None), None),
)


def _source_location(key, code, name, kind, parent, path, dimensions=(None, None, None), mix_colors=None):
    length, width, height = (None if value is None else str(value) for value in dimensions)
    return dict(location_id=key, location_code=code, location_name=name, location_type=kind,
                parent_location_id=parent, full_path=path, is_archived=False, test_marker=False,
                sort_order=10, capacity_quantity=None, max_skus=None, allow_new=True, allow_used=True,
                accepts_parts=True, accepts_minifigs=False, accepts_sets=False,
                allow_color_mixing_override=mix_colors, allow_part_mixing_override=None,
                dimensions_length_mm=length, dimensions_width_mm=width, dimensions_height_mm=height)


def _review():
    identify = identity("6ea17616-d109-4eea-9ec5-1e75f4a69aed")
    tables = {name: [] for name in _FIELDS}
    drawer_path = f"Placement rehearsal/{CABINET}/Drawer 1"
    tables["locations"] = [
        _source_location(1, "PLC-R01", "Placement rehearsal", "room", None, "Placement rehearsal"),
        _source_location(2, "PLC-C01", CABINET, "cabinet", 1, f"Placement rehearsal/{CABINET}"),
        _source_location(3, "PLC-C01-D01", "Drawer 1", "drawer", 2, drawer_path),
        *(_source_location(3 + slot, f"PLC-C01-D01-B{slot:02}", name, "bin", 3,
                           f"{drawer_path}/{name}", dimensions, mix_colors)
          for slot, (name, dimensions, mix_colors) in enumerate(BINS, 1)),
    ]
    tables["parts"] = [
        dict(part_id=1, part_num=ITEM, bricklink_part_num=ITEM, category_id=None,
             dimensions_length_mm="10", dimensions_width_mm="10", dimensions_height_mm="10")
    ]
    tables["colors"] = [dict(color_id=7)]
    tables["app_settings"] = [
        dict(setting_key=key, setting_value=value) for key, value in (
            ("location_allow_part_mixing", "false"), ("location_allow_color_mixing", "false"),
            ("location_prefer_consolidation", "true"), ("location_practical_volume_mode", "true"),
            ("location_max_bin_fill_percent", "90"),
        )
    ]
    return dict(format="brickvault-storage-review-v1", release="a" * 40, plan_sha256="b" * 64,
                **_classify(tables, identify))


def _fit(score, verified, reasons):
    return dict(allowed=True, verified=verified, score=score, reasons=reasons)


def verify_placement_comparison(instance, owner):
    """Rehearse one measured, one tolerance and one unmeasured destination."""
    from placement_comparison import compare_placement

    def get(path):
        return owner.call(path.removeprefix("/api/v1/").lstrip("/"), headers=HEADERS)

    def post(path, **fields):
        return owner.call(path, "POST", dict(commandId=str(uuid4()), **fields),
                          headers=HEADERS, expected=(200, 201))

    review = _review()
    source_bins = [row for row in review["locations"] if row["kind"] == "bin"]
    assert [row["issues"] for row in source_bins] == [[], [], ["unmeasured"]]
    assert not review["restrictions"] and not review["aliases"]
    location_ids = []
    profiles = []
    post("storage-rules/policy", expectedVersion=0, resultCount=5, consolidate=True, mixParts=False,
         mixColors=False, mixConditions=True, maxFillPercent=90, packingMode="loose")
    for slot, (name, dimensions, mix_colors) in enumerate(BINS, 1):
        location = post("locations", expectedRevision=0, code=f"PLC-C01-D01-B{slot:02}", name=name)
        assert location["revision"] == 1
        location_ids.append(location["entityId"])
        length, width, height = dimensions
        profile = dict(locationId=location["entityId"], locationRevision=1, cabinet=CABINET, drawer=1,
                       slot=slot, sortOrder=10, storageType="part", condition="any", mixParts=None,
                       mixColors=mix_colors, mixConditions=None, separateSpace=False, skuLimit=None,
                       lengthMm=length, widthMm=width, heightMm=height)
        profiles.append(profile)
        assert post("storage-rules/bins", expectedVersion=0, **profile)["version"] == 1

    catalog = post("catalog", expectedRevision=0, itemType="part", itemNumber=ITEM, variant=None,
                   name="Fictional clearance plate", colorState="known", colorId=7, condition="new",
                   completeness="complete", source="Placement rehearsal", license="operator-owned",
                   mapping="confirmed")
    assert catalog["revision"] == 1
    catalog_id = catalog["entityId"]
    post("storage-rules/items", expectedVersion=0, catalogId=catalog_id, catalogRevision=1,
         lengthMm=10, widthMm=10, heightMm=10, loosePercent=65, stackedPercent=65, keepUpright=False)
    purchase = post("receiving/purchases", expectedRevision=0, reference="PLC-FICTIONAL",
                    source="Fictional supplier", currency="USD", orderedQuantity=1, pendingChargeMinor=None)
    delivery = post("receiving/deliveries", expectedRevision=1, purchaseId=purchase["entityId"],
                    catalogId=catalog_id, quantity=1, reference="Placement rehearsal receipt", itemCostMinor=30)
    post("receiving/putaway", expectedRevision=2, purchaseId=purchase["entityId"], deliveryId=delivery["entityId"],
         catalogId=catalog_id, locationId=location_ids[0], confirmedLocationCode="PLC-C01-D01-B01", quantity=1)

    # The first bin consolidates the existing piece. The next slot in that cabinet
    # allows the 10 mm part past a 9.75 mm side only under the clearance tolerance.
    # The final slot stays eligible with unverified fit. A single-bin check has
    # no cabinet sequence bonus. All scores, reasons and stock totals are fixed.
    addresses = [f"Cabinet {CABINET} · drawer 1 · slot {slot}" for slot in (1, 2, 3)]
    measured = "Measured dimensions and estimated packing."
    tolerance = "Fit depends on the 0.5 mm tolerance. Check the actual clearance."
    unmeasured = "Fit unverified. Check the item, bin and existing contents."
    consolidated = "Already stores this item."
    nearby = "Near the same part in its cabinet."
    next_slot = "Next slot in the active cabinet."
    good_fill = "Good projected use of space."
    front = "Near the front."
    checks = (
        _fit(535, True, [measured, addresses[0], consolidated, good_fill, front]),
        _fit(35, False, [tolerance, addresses[1], good_fill, front]),
        _fit(15, False, [unmeasured, addresses[2], front]),
    )
    ranked = (
        _fit(550, True, [measured, addresses[0], consolidated, nearby, good_fill, front]),
        _fit(115, False, [tolerance, addresses[1], next_slot, good_fill, front]),
        _fit(85, False, [unmeasured, addresses[2], nearby, front]),
    )
    # 10 mm cubed at 65% occupies 1000 / 0.65 cubic millimeters.
    # B01 starts at one unit in 8000 mm³. B02 is empty with 3900 mm³.
    for local, suggestion, current, projected in zip(checks, ranked, (19.23, 0, None),
                                                      (38.46, 39.45, None), strict=True):
        for fit in (local, suggestion):
            fit.update(currentFill=current, projectedFill=projected)
    case = dict(review_sha256=digest(review), release=review["release"], plan_sha256=review["plan_sha256"],
                part=review["parts"][0]["source"], catalog_id=catalog_id, catalog_revision=1, quantity=1, limit=25,
                bins={row["source"]: dict(location_id=location, revision=1, physical_quantity=units, check=check)
                      for row, location, check, units in zip(source_bins, location_ids, checks, (1, 0, 0), strict=True)},
                shortlist=[dict(source=row["source"], fit=fit, matching_quantity=quantity, physical_quantity=quantity)
                           for row, fit, quantity in zip(source_bins, ranked, (1, 0, 0), strict=True)])
    matching = compare_placement(review, case, get)
    assert matching["status"] == "match" and not matching["differences"], matching

    # Changing a single fixture bin type removes it from the shortlist. The source
    # capture, case, physical count and catalog revision are the same.
    changed = dict(profiles[1], storageType="set")
    assert post("storage-rules/bins", expectedVersion=1, **changed)["version"] == 2
    different = compare_placement(review, case, get)
    assert different["status"] == "different", different
    fields = {d["field"] for d in different["differences"] if d["bin"] == 2}
    assert {"storageType", "check.allowed", "check.reasons", "missing_suggestion"} <= fields, different
    print("Placement comparison verified. Cabinet sequencing, a clearance check, unmeasured fit and rule drift.")


if __name__ == "__main__":
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from ledger import local_port
    from verify_batch import Browser, isolated_instance, probe_listener, signed_in

    with TemporaryDirectory(prefix="bv-placement-comparison-") as root:
        with isolated_instance(Path(root), "placement-comparison", local_port(probe_listener)) as instance:
            verify_placement_comparison(instance, signed_in(Browser, instance))
