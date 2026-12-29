"""Compare three retained received-order indexes without contacting a store.

A repeated index describes only order IDs, filing scopes and reported statuses.
It neither verifies line quantities nor authorizes an action on any order.
"""

from datetime import datetime
from hashlib import sha256

from snapshot import decode, fingerprint
from values import integer, require, stamp


def _instant(value):
    return datetime.fromisoformat(stamp(value, aware=True))


def _read(data, pin):
    fingerprint(pin)
    require(type(data) is bytes and sha256(data).hexdigest() == pin)
    doc = decode(data.decode("utf-8"))
    require(type(doc) is dict and doc.keys() == {"start", "end", "unfiled", "filed"})
    orders = {}
    for scope in ("unfiled", "filed"):
        require(type(doc[scope]) is list)
        for row in doc[scope]:
            require(type(row) is dict and row.keys() == {"order_id", "status"})
            key = integer(row["order_id"])
            status = row["status"]
            require(type(status) is str and status and status.isprintable() and status == status.strip())
            require(key not in orders)
            orders[key] = dict(scope=scope, status=status)
    evidence = dict(start=doc["start"], end=doc["end"], sha256=pin, total=len(orders),
                    unfiled=len(doc["unfiled"]), filed=len(doc["filed"]))
    return evidence, orders


def _compare(before, after):
    counts = dict(unchanged=0, added=0, missing=0, status_changed=0, filing_changed=0)
    rows = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old == new:
            counts["unchanged"] += 1
            continue
        if old is None:
            changes = ["added"]
        elif new is None:
            changes = ["missing"]
        else:
            changes = []
            if old["status"] != new["status"]:
                changes.append("status_changed")
            if old["scope"] != new["scope"]:
                changes.append("filing_changed")
        # A moved order can also change status. Keep one row and count both facts.
        for change in changes:
            counts[change] += 1
        rows.append(dict(order_id=key, before=old and old.copy(), after=new and new.copy(), changes=changes))
    return dict(before_total=len(before), after_total=len(after), rows=rows, **counts)


def review_received(baseline_data, first_data, second_data, *, baseline_sha256, first_sha256, second_sha256, as_of):
    """Compare exact pinned bytes in chronological order, retaining transient changes."""
    try:
        baseline, original = _read(baseline_data, baseline_sha256)
        first, recent = _read(first_data, first_sha256)
        second, latest = _read(second_data, second_sha256)
        require(_instant(baseline["start"]) <= _instant(baseline["end"])
                < _instant(first["start"]) <= _instant(first["end"])
                < _instant(second["start"]) <= _instant(second["end"]) <= _instant(as_of))
    except (ValueError, OverflowError, RecursionError):
        # JSON and datetime parsing errors may contain private input.
        raise ValueError("Invalid received-order review input.") from None

    comparisons = dict(baseline_to_first=_compare(original, recent),
                       first_to_second=_compare(recent, latest),
                       baseline_to_second=_compare(original, latest))
    changed = sorted({row["order_id"] for pair in comparisons.values() for row in pair["rows"]})
    return dict(mode="offline_received_review", as_of=as_of, outcome="hold",
                inputs=dict(baseline=baseline, first=first, second=second), comparisons=comparisons,
                recent_reads_agree=not comparisons["first_to_second"]["rows"],
                changes_need_review=bool(changed), review_order_ids=changed,
                opening_allowed=False, posting_allowed=False, promotion_allowed=False, cutover_allowed=False,
                replay_allowed=False, deduct_allowed=False, publish_allowed=False, notice_allowed=False)
