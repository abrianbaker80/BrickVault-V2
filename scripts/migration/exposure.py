"""Compare historical V1 listing arithmetic with claims. No provider or opening writes."""

from collections import Counter, defaultdict
from datetime import datetime

from history import CACHE
from placement_claims import claim_evidence
from snapshot import decode, encode, identity, rehearse
from values import require


# The V1 sync comparator uses the remote lot and unfilled line quantity.
# It does not use the local allocation or subtract a build hold.
_COMMITTED = {"paid", "ready", "processing", "pending", "updated", "packed"}
_IDENTITY = ("item_type", "item_no", "part", "color", "condition", "set_subcondition",
             "has_box", "has_instructions")


def _commitments(custody, owners, flags, remote_flags):
    orders = {r["source"]: r for r in custody["orders"]}
    committed, unlinked = Counter(), []
    for line in custody["lines"]:
        order = orders.get(line["order"])
        if (not order or order["direction"] != "in" or order["packed_at"] or order["shipped_at"]
                or order["status"].lower() not in _COMMITTED):
            continue
        units = max(line["quantity"] - line["packed"], 0)
        if not units:
            continue
        lot, remote = line["lot"], line["remote_lot"]
        if remote is None:
            flags[lot].add("unlinked_commitment")
            unlinked.append(dict(line=line["source"], lot=lot, units=units))
        else:
            committed[remote] += units
            if owners.get(remote) != [lot]:
                flags[lot].add("commitment_binding_conflict")
                remote_flags[remote].add("commitment_binding_conflict")
    return committed, unlinked


def _effect_flags(logical, bundle, flags, remote_flags):
    # Some malformed wire attempts fail classification before their local
    # target is assigned. Preserve both identifiable endpoints from the input.
    identify = identity(bundle["installation"])
    queue = {identify("sync_queue", r["queue_id"]): r for r in bundle["sources"]["sync_queue"]["rows"]}
    for group in ("effects", "prior_work"):
        for effect in logical[group]["rows"]:
            reasons = flags[effect["source"]]
            if not reasons:
                continue
            if effect.get("target"):
                flags[effect["target"]].update(reasons)
            if effect["stream"] == "sync_queue":
                source = queue[effect["source"]]
                local = source["inventory_id"]
                if type(local) is int and local > 0:
                    flags[identify("inventory_items", local)].update(reasons)
                remote = source["attempt_inventory_id"]
                if type(remote) is int and remote > 0:
                    remote_flags[str(remote)].update(reasons)


def _observation(row, captured, reasons):
    if row is None:
        return dict(cache_source=None, cached_quantity=None, observed_at=None)
    when = row["last_refreshed_at"]
    if datetime.fromisoformat(when) > captured:
        reasons.add("cache_after_capture")
    return dict(cache_source=row["source"], cached_quantity=row["quantity"], observed_at=when)


def _difference(actual, baseline):
    if actual is None or baseline is None:
        return None
    return actual - baseline


def _compare(report, bundle):
    logical = report["logical"]
    captured = datetime.fromisoformat(report["evidence"]["captured_at"])
    claims = claim_evidence(logical)
    lots = logical["stock"]["lots"]
    require(set(claims["lots"]) == {lot["source"] for lot in lots})
    flags, remote_flags = defaultdict(set), defaultdict(set)
    for issue in logical["exceptions"]:
        flags[issue["source"]].add(issue["reason"])
    for claim in claims["unmatched"]:
        if claim.get("remote_lot") and "custody_binding_conflict" in claim["reasons"]:
            remote_flags[claim["remote_lot"]].update(claim["reasons"])
    _effect_flags(logical, bundle, flags, remote_flags)
    owners = defaultdict(list)
    for lot in lots:
        if lot["bl_inventory_id"] is not None:
            owners[lot["bl_inventory_id"]].append(lot["source"])
    committed, unlinked = _commitments(logical["custody"], owners, flags, remote_flags)
    cache = {r["bl_inventory_id"]: r for r in logical["pricing"]["rows"] if r["stream"] == CACHE}
    rows = []
    for lot in sorted(lots, key=lambda r: r["source"]):
        source, remote = lot["source"], lot["bl_inventory_id"]
        claim = claims["lots"][source]
        reasons = flags[source] | set(claim["reasons"])
        recorded, remaining = lot["quantity"], claim["remaining"]
        sold = expected = observed = None
        if remote is None:
            reasons.add("no_remote_binding")
        else:
            reasons.update(remote_flags.get(remote, ()))
            reasons.add("provider_visibility_unknown")
            if len(owners[remote]) > 1:
                reasons.add("duplicate_remote_binding")
            else:
                sold, observed = committed[remote], cache.get(remote)
                expected = max(0, recorded - sold)
                if sold > recorded:
                    reasons.add("commitments_exceed_recorded")
                if sold != claim["customer"]:
                    reasons.add("commitment_allocation_difference")
                if observed is None:
                    reasons.add("no_cache_observation")
                else:
                    reasons.update(flags[observed["source"]])
        observation = _observation(observed, captured, reasons)
        cached = observation["cached_quantity"]
        if remaining is None:
            reasons.add("unresolved_placement_balance")
        elif cached is not None and cached > remaining:
            reasons.add("cached_above_unclaimed")
        if expected is not None and cached is not None and expected != cached:
            reasons.add("cached_expected_difference")
        rows.append(dict(
            lot=source, bl_inventory_id=remote, identity={key: lot[key] for key in _IDENTITY},
            recorded=recorded, committed=sold, expected=expected, **observation,
            cached_minus_recorded=_difference(cached, recorded), cached_minus_expected=_difference(cached, expected),
            cached_minus_unclaimed=_difference(cached, remaining), reasons=sorted(reasons),
            **{k: v for k, v in claim.items() if k != "reasons"},
        ))

    # A duplicate binding must not multiply a single cache row or commitment.
    unattached = []
    for remote in sorted(cache.keys() | committed.keys() | remote_flags.keys() | owners.keys()):
        targets = owners.get(remote, [])
        if len(targets) == 1:
            continue
        reasons = set(remote_flags.get(remote, ()))
        reasons.add("duplicate_remote_binding" if targets else "no_local_binding")
        observation = _observation(cache.get(remote), captured, reasons)
        if observation["cache_source"]:
            reasons.update(flags[observation["cache_source"]])
        unattached.append(dict(bl_inventory_id=remote, candidates=sorted(targets), committed=committed[remote],
                               **observation, reasons=sorted(reasons)))

    evidence = rows + unattached
    observations = [r for r in evidence if r["cache_source"]]
    require(Counter(r["cache_source"] for r in observations) == Counter(r["source"] for r in cache.values()))
    require(sum(r["committed"] or 0 for r in evidence) == sum(committed.values()))
    controls = dict(lots=len(rows), bound_lots=sum(map(len, owners.values())), cache_rows=len(observations),
                    cached_units=sum(r["cached_quantity"] for r in observations),
                    committed_units=sum(committed.values()), unlinked_units=sum(r["units"] for r in unlinked),
                    above_unclaimed_units=sum(max(0, r["cached_minus_unclaimed"] or 0) for r in rows),
                    comparable_lots=sum(r["cached_minus_unclaimed"] is not None for r in rows),
                    claim_totals=claims["controls"])
    return dict(mode="offline_listing_comparison", publish_allowed=False, promotion_allowed=False,
                opening_allowed=False, visibility_verified=False, live_quantity_verified=False,
                input_sha256=report["input_sha256"], captured_at=report["evidence"]["captured_at"],
                lots=rows, unmatched_listings=unattached, unlinked_commitments=unlinked,
                unmatched_claims=claims["unmatched"], source_exceptions=logical["exceptions"],
                controls=controls, review=bool(rows or unattached or unlinked or claims["unmatched"]
                                               or logical["exceptions"]))


def exposure_report(data, **options):
    """Accept original snapshot bytes only. No cache supplies live listing evidence."""
    report = rehearse(data, **options)
    result = _compare(report, decode(data))
    require(encode(result) == encode(_compare(report, decode(data))))
    return result
