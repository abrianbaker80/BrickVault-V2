"""Compare archived deletion requests to an opening without authorizing an operation."""

from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from deletion_trace import trace
from effects import QUEUE
from history import CACHE
from opening import opening_plan
from snapshot import decode, fingerprint, identity
from values import integer, require, stamp


def _read(data, pin, header):
    fingerprint(pin)
    require(type(data) is bytes and sha256(data).hexdigest() == pin)
    doc = decode(data)
    require(isinstance(doc, dict) and doc.keys() == {
        "format", "installation", "input_sha256", "archive_sha256", "evidence_sha256", "requests"})
    require(doc["format"] == "archived-deletions-1" and doc["installation"] == header["installation"])
    require(doc["input_sha256"] == header["input_sha256"])
    require(doc["archive_sha256"] == header["evidence"]["archive_sha256"])
    fingerprint(doc["evidence_sha256"])
    require(len({doc["input_sha256"], doc["archive_sha256"], doc["evidence_sha256"]}) == 3)
    require(isinstance(doc["requests"], list))
    return doc


def _occupant(lot, requested, created):
    if lot is None:
        return "no_current_lot"
    listing = lot["bl_inventory_id"]
    if listing is None:
        return "unbound"
    if listing == str(requested):
        return "same_listing"
    # Both times are local V1 values. A different later occupant is evidence
    # of key reuse, never proof that the original deletion reached the store.
    if lot["date_added"] and datetime.fromisoformat(lot["date_added"]).date() > created.date():
        return "later_different_listing"
    return "different_listing"


def _compare(plan, result, evidence):
    header, = plan["runs"]
    identify = identity(header["installation"])
    captured = datetime.fromisoformat(stamp(header["evidence"]["captured_at"], aware=True))
    lots = {s["source"]: s["fact"] for s in plan["sources"] if s["stream"] == "inventory_items"}
    owners = Counter(lot["bl_inventory_id"] for lot in lots.values())
    cached = {s["source"] for s in plan["sources"] if s["stream"] == CACHE}
    # Require complete coverage. Missing wire data must never be patched
    # with a listing from the payload, a later binding or an acknowledgement.
    missing = {r["source"]: r for r in result["rows"] if r["reason"] == "missing_wire_intent"}
    relations = Counter()
    matched = 0
    for item in evidence["requests"]:
        require(isinstance(item, dict) and item.keys() == {"queue", "local", "listing", "created_at", "matching_event"})
        key = identify(QUEUE, integer(item["queue"]))
        require(key in missing)
        row = missing.pop(key)
        require(row["queued_action"] == "DELETE" and row["state"] == "COMPLETED" and not row["has_dispatch_attempt"])
        local = identify("inventory_items", integer(item["local"]))
        require(row["target"] is None or row["target"] == local)
        listing = integer(item["listing"])
        remote = identify(CACHE, listing)
        created = datetime.fromisoformat(stamp(item["created_at"]))
        # A wall time without a timezone must be possible by the capture,
        # even at the earliest possible instant (UTC+14).
        require(created.replace(tzinfo=timezone(timedelta(hours=14))) <= captured)
        require(type(item["matching_event"]) is bool)
        lot = lots.get(local)
        relation = _occupant(lot, listing, created)
        relations[relation] += 1
        matched += int(item["matching_event"])
        row["archive"] = dict(local=local, requested_listing=remote,
                              matching_local_event=item["matching_event"], occupant=relation,
                              listing_owners=owners[str(listing)], cached=remote in cached)
    require(not missing)
    return dict(requests=sum(relations.values()), matching_local_events=matched, occupants=dict(relations))


def deletion_report(data, *, register=None, expected_sha256=None, **options):
    """Read original bytes. A separately pinned register only adds evidence."""
    plan = opening_plan(data, **options)
    header, = plan["runs"]
    result = trace(plan)
    archive = None
    if register is not None or expected_sha256 is not None:
        evidence = _read(register, expected_sha256, header)
        archive = _compare(plan, result, evidence)
    return dict(result, mode="offline_deletion_review", review=bool(result["rows"]),
                input_sha256=header["input_sha256"], plan_sha256=header["plan_sha256"],
                register_sha256=expected_sha256, archive=archive,
                live_visibility_verified=False, remote_completion_verified=False)
