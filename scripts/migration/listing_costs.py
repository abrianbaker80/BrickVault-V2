"""Compare restricted historical listing observations without posting a cost."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from history import CACHE
from snapshot import decode, encode, fingerprint, identity, rehearse
from values import amount, integer, require, stamp, token


def _index(rows):
    require(isinstance(rows, list))
    result = {}
    for row in rows:
        require(isinstance(row, dict) and row.keys() == {
            "listing", "item_type", "item_no", "color_id", "condition", "quantity", "unit_cost"})
        key = integer(row["listing"])
        require(key not in result)
        token(row["item_type"])
        token(row["item_no"], 50)
        token(row["condition"])
        if row["color_id"] is not None:
            integer(row["color_id"], 0)
        integer(row["quantity"], 0)
        if row["unit_cost"] is not None:
            amount(row["unit_cost"], 4)
        result[key] = row
    return result


def _read(raw, pin, report):
    fingerprint(pin)
    require(type(raw) is bytes and sha256(raw).hexdigest() == pin)
    doc = decode(raw)
    require(isinstance(doc, dict) and encode(doc).encode() == raw and doc.keys() == {
        "format", "installation", "input_sha256", "archive_sha256", "prior_archive_sha256",
        "response_sha256", "prior_at", "observed_at", "prior", "observed"})
    evidence = report["evidence"]
    require(doc["format"] == "listing-costs-1" and doc["input_sha256"] == report["input_sha256"])
    for field in ("installation", "archive_sha256"):
        require(doc[field] == evidence[field])
    for field in ("prior_archive_sha256", "response_sha256"):
        fingerprint(doc[field])
    require(len({doc[k] for k in ("prior_archive_sha256", "response_sha256", "archive_sha256")}) == 3)
    fetched = datetime.fromisoformat(stamp(doc["observed_at"], aware=True))
    require(fetched <= datetime.fromisoformat(stamp(evidence["captured_at"], aware=True)))
    prior = doc["prior_at"]
    if isinstance(prior, str) and len(prior) == 10:
        # A dump header may only establish a local date. Even its latest
        # possible end of day at UTC-12 must precede the observation.
        day = datetime.fromisoformat(stamp(prior + "T00:00:00"))
        require(day.replace(tzinfo=timezone.utc) + timedelta(hours=36) <= fetched)
    else:
        require(datetime.fromisoformat(stamp(prior, aware=True)) < fetched)
    return doc, _index(doc["prior"]), _index(doc["observed"])


def _compare(lot, owners, prior, observed, identify, issues):
    remote, quantity = lot["bl_inventory_id"], lot["quantity"]
    row = dict(lot=lot["source"], quantity=quantity, listing=None, prior=None, observed=None, reasons=sorted(issues))
    if remote is None:
        return dict(row, outcome="unbound")
    key = int(remote)
    row["listing"] = identify(CACHE, key)
    if owners[remote] != 1:
        return dict(row, outcome="duplicate_binding")
    if issues:
        return dict(row, outcome="identity_mismatch")

    for name, source in (("prior", prior), ("observed", observed)):
        evidence = source.get(key)
        if evidence is None:
            continue
        if (any(evidence[k] != lot[k] for k in ("item_type", "item_no", "condition"))
                or lot["condition"] not in ("N", "U") or evidence["color_id"] is None
                or identify("colors", evidence["color_id"]) != lot["color"] or lot["part"] is None):
            row["reasons"].append(name + "_identity_mismatch")
            continue
        row[name] = dict(quantity=evidence["quantity"], unit_cost=evidence["unit_cost"])
        if evidence["quantity"] != quantity:
            row["reasons"].append(name + "_quantity_changed")
        if not evidence["quantity"]:
            row["reasons"].append(name + "_empty")

    if any(reason.endswith("_identity_mismatch") for reason in row["reasons"]):
        return dict(row, outcome="identity_mismatch")
    old = (row["prior"] or {}).get("unit_cost")
    new = (row["observed"] or {}).get("unit_cost")
    if old is not None and new is not None and Decimal(old) != Decimal(new):
        return dict(row, outcome="conflict")
    if any(value is not None and Decimal(value) == 0 for value in (old, new)):
        return dict(row, outcome="zero")
    if old is None:
        return dict(row, outcome="unknown" if new is None else "listing_only")
    return dict(row, outcome="prior_only" if new is None else "agree")


def listing_cost_report(data, *, register, expected_sha256, **options):
    """Read a separately verified register. Never modify the snapshot or opening layers."""
    report = rehearse(data, **options)
    doc, prior, observed = _read(register, expected_sha256, report)
    identify = identity(doc["installation"])
    lots = report["logical"]["stock"]["lots"]
    owners = Counter(lot["bl_inventory_id"] for lot in lots)
    unknown = [lot for lot in lots if lot["quantity"] and lot["money"]["cost_per_unit"] is None]
    # A projected foreign key exists even when its catalog record does not.
    identity_issues = defaultdict(set)
    for issue in report["logical"]["exceptions"]:
        if issue["reason"] in ("unresolved_part_number", "unresolved_stock_color",
                               "missing_part_identity", "ambiguous_condition"):
            identity_issues[issue["source"]].add(issue["reason"])
    rows = [_compare(lot, owners, prior, observed, identify, identity_issues[lot["source"]])
            for lot in unknown if lot["item_type"] == "PART"]
    rows.sort(key=lambda r: r["lot"])
    controls = dict(unknown_units=sum(lot["quantity"] for lot in unknown),
                    excluded_nonpart_units=sum(lot["quantity"] for lot in unknown if lot["item_type"] != "PART"),
                    outcomes=dict(Counter(r["outcome"] for r in rows)))
    require(controls["unknown_units"] == report["logical"]["controls"]["stock"]["unknown_cost_units"])
    require(sum(r["quantity"] for r in rows) + controls["excluded_nonpart_units"] == controls["unknown_units"])
    return dict(mode="historical_listing_costs", posting_allowed=False, promotion_allowed=False,
                publish_allowed=False, receipt_continuity_verified=False, cost_currency=None,
                input_sha256=report["input_sha256"], register_sha256=expected_sha256,
                observed_at=doc["observed_at"], prior_at=doc["prior_at"], controls=controls, rows=rows)
