"""Compare reviewed placement expectations with an isolated V2 release.

The caller supplies the independent source mapping and a signed-in GET reader.
This module cannot create settings, stock, approvals or publication events.
"""

from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
import re

from snapshot import digest
from values import integer, require, uuid_string


def _index(rows, key):
    require(isinstance(rows, list))
    indexed = {uuid_string(row[key]): row for row in rows}
    require(len(indexed) == len(rows))
    return indexed


def _fit(row):
    require(type(row["allowed"]) is bool and type(row["verified"]) is bool)
    require(row["allowed"] or not row["verified"])
    integer(row["score"], 0)
    require(isinstance(row["reasons"], list) and all(isinstance(r, str) and r.strip() for r in row["reasons"]))
    for key in ("currentFill", "projectedFill"):
        value = row[key]
        require(value is None or (type(value) in (int, float) and 0 <= value < 1e26))
    return {key: row[key] for key in ("allowed", "verified", "score", "reasons", "currentFill", "projectedFill")}


def _validate(review, case):
    require(review["format"] == "brickvault-storage-review-v1")
    require(review["active"] is False and review["publish_allowed"] is False)
    for key, size in (("release", 40), ("plan_sha256", 64)):
        value = review[key]
        require(re.fullmatch("[0-9a-f]{%d}" % size, value) and value != "0" * size and value == case[key])
    require(case["review_sha256"] == digest(review))
    require(integer(case["quantity"]) <= 1_000_000 and integer(case["limit"]) <= 25)
    require(integer(case["catalog_revision"]) <= 2**31 - 1)
    uuid_string(case["catalog_id"])
    settings = review["settings"]
    require(all(v["source"] in ("stored", "absent") and v["value"] is not None for v in settings.values()))
    # A volume-disabled case needs its own reviewed interpretation.
    require(settings["location_practical_volume_mode"]["value"] is True)
    parts = _index(review["parts"], "source")
    part = parts[case["part"]]
    require(not set(part["issues"]) - {"unmeasured"})
    locations = _index(review["locations"], "source")
    bins = {k: b for k, b in locations.items() if b["kind"] == "bin"}
    require(bins and set(case["bins"]) == set(bins))
    require(len({b["code"].upper() for b in bins.values()}) == len(bins))
    require(len({digest(b["address"]) for b in bins.values()}) == len(bins))
    targets = {}
    for key, row in sorted(bins.items(), key=lambda pair: pair[1]["code"].upper()):
        require(row["address"] and not set(row["issues"]) - {"unmeasured"})
        target = case["bins"][key]
        location = uuid_string(target["location_id"])
        require(location not in targets and integer(target["revision"]) <= 2**31 - 1)
        integer(target["physical_quantity"], 0)
        targets[location] = key
        _fit(target["check"])
    # A preference never authorizes a lock. Require explicit part/color links
    # for actual locks and fail closed on unresolved alias or hierarchy evidence.
    locks = {}
    for key, restriction in _index(review["restrictions"], "source").items():
        require(not restriction["issues"] and restriction["location"] in bins)
        if restriction["kind"] == "preference":
            continue
        require(restriction["kind"] == "lock" and restriction["part"] in parts)
        uuid_string(restriction["color"])
        mapped = case["locks"][key]
        uuid_string(mapped["catalog_id"])
        integer(mapped["color_id"], 0)
        location = restriction["location"]
        require(location not in locks)
        locks[location] = mapped
    require(len(locks) == len(case.get("locks", {})))
    aliases = {}
    for key, alias in _index(review["aliases"], "source").items():
        if alias["status"] == "retired":
            continue
        require(alias["status"] == "review" and alias["location"] in bins)
        require(case["aliases"][key] == alias["label"] and re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,47}", alias["label"]))
        aliases[key] = alias
    require(len(aliases) == len(case.get("aliases", {})))
    shortlist = case["shortlist"]
    require(isinstance(shortlist, list) and len(shortlist) <= case["limit"])
    _index(shortlist, "source")
    for row in shortlist:
        require(case["bins"][row["source"]]["check"]["allowed"] and _fit(row["fit"])["allowed"])
        require(integer(row["matching_quantity"], 0) <= integer(row["physical_quantity"], 0))
        require(row["physical_quantity"] == case["bins"][row["source"]]["physical_quantity"])
    return bins, part, targets, locks, aliases


def _read(get, case, targets, aliases):
    reference = get("export?scope=reference")
    require(reference["complete"] is True and reference["scope"] == "foundation-reference")
    catalog = _index(reference["catalog"], "id")
    item = catalog[case["catalog_id"]]
    require(item["revision"] == case["catalog_revision"] and item["integrationEligible"] is True and item["itemType"] == "part")
    rules, fences = get("storage-rules"), get("bin-locks")
    params = dict(catalogId=item["id"], catalogRevision=case["catalog_revision"], quantity=case["quantity"])
    checks, registry = {}, {}
    for location, source in targets.items():
        page = get(f"locations/{location}/capacity")
        require(page["complete"] is True and page["scope"] == "location-capacity")
        require(page["bin"]["location"]["id"] == location)
        registry[source] = page["bin"]
        checks[source] = get("storage-rules/check?" + urlencode(dict(params, locationId=location)))
    label_targets = {}
    for key, alias in aliases.items():
        found = get("locations/lookup?" + urlencode(dict(label=alias["label"])))
        require(found["complete"] is True and not found["bin"]["archived"] and not found["isCanonical"])
        require(found["matchedLabel"].upper() == alias["label"].upper())
        label_targets[key] = found["bin"]["location"]["id"]
    suggestions = get("receiving/intake/add-part/bins?" + urlencode(dict(params, limit=case["limit"], includeFit="true")))
    require(isinstance(suggestions["bins"], list) and len(suggestions["bins"]) <= case["limit"])
    return dict(item=item, registry=registry, labels=label_targets, checks=checks, suggestions=suggestions["bins"],
                rules=rules, locks=fences)


def _dimensions(obj):
    values = [obj.get(k) for k in ("lengthMm", "widthMm", "heightMm")]
    return None if values == [None] * 3 else [Decimal(str(n)) for n in values]


def _compare(review, case, evidence, bins, part, targets, locks, aliases):
    differences = []
    # The case digest canonicalizes dictionary keys. Use the same physical
    # ordering for both read passes and the report, independent of JSON order.
    indices = {source: i for i, source in enumerate(targets.values(), 1)}

    def compare(field, expected, actual, source=None):
        numeric = type(expected) in (int, float) and type(actual) in (int, float)
        if expected != actual or (not numeric and type(expected) is not type(actual)):
            differences.append(dict(field=field, bin=indices.get(source)))

    def measures(row, actual, source=None):
        values = row["dimensions_mm"]
        dimensions = None if values is None else [Decimal(str(n)) for n in values]
        compare("dimensions", dimensions, _dimensions(actual), source)

    def compare_fit(prefix, expected, actual, source):
        fields = _fit(actual)
        for key, value in fields.items():
            compare(prefix + "." + key, expected[key], value, source)

    rules = evidence["rules"]
    for field, key in (("mixParts", "allow_part_mixing"), ("mixColors", "allow_color_mixing"),
                       ("consolidate", "prefer_consolidation"), ("maxFillPercent", "max_bin_fill_percent")):
        compare("policy." + field, review["settings"]["location_" + key]["value"], rules["policy"][field])
    profile = _index(rules["items"], "catalogId")[case["catalog_id"]]
    require(profile["catalogRevision"] == case["catalog_revision"])
    measures(part, profile)
    compare("loosePercent", part["loose_percent"], profile["loosePercent"])
    compare("stackedPercent", part["stacked_percent"], profile["stackedPercent"])
    profiles = _index(rules["bins"], "locationId")
    fences = _index(evidence["locks"]["locks"], "locationId")
    for key, alias in aliases.items():
        source = alias["location"]
        compare("alias", case["bins"][source]["location_id"], evidence["labels"][key], source)
    for location, source in targets.items():
        actual = evidence["registry"][source]
        expected = case["bins"][source]
        row = bins[source]
        require(actual["archived"] is False and actual["location"]["revision"] == expected["revision"])
        require(actual["location"]["code"].upper() == row["code"].upper())
        compare("pieceLimit", row["piece_limit"], actual["capacity"]["pieceLimit"], source)
        compare("occupancy", expected["physical_quantity"], actual["physicalQuantity"], source)
        stored = profiles[location]
        measures(row, stored, source)
        for key, value in dict(**row["address"], storageType=row["storage_profile"], sortOrder=row["sort_order"],
                               condition="any" if len(row["conditions"]) == 2 else row["conditions"][0],
                               skuLimit=row["sku_limit"], mixParts=row["mixing"]["part"]["override"],
                               mixColors=row["mixing"]["color"]["override"]).items():
            compare(key, value, stored[key], source)
        lock = fences.get(location, {}).get("part")
        mapped = locks.get(source)
        if mapped:
            compare("lock.enabled", True, evidence["locks"]["policy"]["enabled"], source)
            compare("lock.catalog", mapped["catalog_id"], (lock or {}).get("catalogId"), source)
            compare("lock.color", mapped["color_id"], (lock or {}).get("colorId"), source)
        elif lock:
            differences.append(dict(field="unexpected_lock", bin=indices[source]))
        compare_fit("check", expected["check"], evidence["checks"][source], source)

    expected_rank = {row["source"]: n for n, row in enumerate(case["shortlist"], 1)}
    seen = set()
    for rank, result in enumerate(evidence["suggestions"], 1):
        location = result["location"]
        require(location["id"] not in seen)
        seen.add(location["id"])
        source = targets.get(location["id"])
        if source not in expected_rank:
            differences.append(dict(field="unexpected_suggestion", bin=indices.get(source), rank=rank))
            continue
        wanted = expected_rank[source]
        compare("rank", wanted, rank, source)
        compare("revision", case["bins"][source]["revision"], location["revision"], source)
        compare("code", bins[source]["code"].upper(), location["code"].upper(), source)
        expected = case["shortlist"][wanted-1]
        compare_fit("suggestion", expected["fit"], result["fit"], source)
        compare("matchingQuantity", expected["matching_quantity"], result["matchingQuantity"], source)
        compare("physicalQuantity", expected["physical_quantity"], result["physicalQuantity"], source)
    for source, rank in expected_rank.items():
        if case["bins"][source]["location_id"] not in seen:
            differences.append(dict(field="missing_suggestion", bin=indices[source], rank=rank))
    return differences


def compare_placement(review, case, get):
    """Return field and ordinal differences only. A match never activates rules."""
    def read(path):
        try:
            return get(path)
        except (AssertionError, OSError):
            # The foundation reader includes request paths in HTTP errors.
            # Never propagate an alias, catalog ID or location from this boundary.
            raise ValueError("incomplete placement evidence") from None

    stage = "review_or_mapping"
    try:
        inputs = _validate(review, case)
        pin = digest(case)
        stage = "incomplete_read"
        evidence = _read(read, case, inputs[2], inputs[4])
        observed = digest(evidence)
        repeated = _read(read, case, inputs[2], inputs[4])
        stage = "changed_evidence"
        require(observed == digest(repeated) == digest(evidence))
        require(pin == digest(case) and case["review_sha256"] == digest(review))
        stage = "unverified_target"
        differences = _compare(review, case, evidence, *inputs)
    except (ValueError, KeyError, AttributeError, TypeError, IndexError, InvalidOperation, OSError):
        return dict(status="unresolved", differences=[dict(field=stage)], active=False, publish_allowed=False)
    return dict(status="different" if differences else "match", differences=differences,
                review_sha256=case["review_sha256"], case_sha256=pin, observations_sha256=observed,
                active=False, publish_allowed=False)
