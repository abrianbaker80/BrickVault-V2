"""Compare recorded asking prices and sparse local changes without pricing stock."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import groupby

from history import CHANGES


def _price(value):
    return None if value is None else Decimal(value)


def _transition(old, new, changed):
    if old is None or new is None:
        return "added" if new else "removed"
    return "changed" if changed else "unchanged"


def _history(before, after):
    # Compare by history key before grouping by lot. A retargeted event
    # affects two lots but counts as one changed history source.
    earlier, later = defaultdict(list), defaultdict(list)
    counts = Counter()
    fields = dict(lot=str, old_price=_price, new_price=_price, changed_at=datetime.fromisoformat)
    for source in sorted(before.keys() | after.keys()):
        old, new = before.get(source), after.get(source)
        changed = [name for name, parse in fields.items() if old and new and parse(old[name]) != parse(new[name])]
        transition = _transition(old, new, changed)
        counts[transition] += 1
        for event, index in ((old, earlier), (new, later)):
            if event:
                index[event["lot"]].append(dict(
                    source=source, transition=transition, changed_fields=changed, old_price=event["old_price"],
                    new_price=event["new_price"], changed_at=event["changed_at"], reasons=[]))
    return earlier, later, dict(counts)


def _when(event):
    return datetime.fromisoformat(event["changed_at"])


def _observe(lot, events, captured):
    ask = lot["money"]["price_per_unit"] if lot else None
    created = datetime.fromisoformat(lot["date_added"]) if lot and lot["date_added"] else None
    # Opaque keys give ties a stable display order, never a business order.
    events.sort(key=_when)
    eligible = []
    for event in events:
        reasons = event["reasons"]
        when = _when(event)
        if not lot:
            reasons.append("orphan_history")
        elif created is None:
            reasons.append("unknown_lot_creation")
        elif when < created:
            reasons.append("before_lot_creation")
        # Wall time has no offset. Reject only observations impossible
        # even at the earliest instant compatible with that local time.
        if when.replace(tzinfo=timezone(timedelta(hours=14))) > captured:
            reasons.append("after_capture")
        if not reasons:
            eligible.append(event)
        if event["transition"] != "unchanged":
            reasons.append(event["transition"] + "_history")

    # Preserve every source above. A prior occupant's history or a change
    # beyond this capture cannot supply either end of a price comparison.
    previous = None
    for when, group in groupby(eligible, _when):
        peers = list(group)
        if len(peers) > 1:
            reason = "ambiguous_latest" if when == _when(eligible[-1]) else "ambiguous_history_order"
            for event in peers:
                event["reasons"].append(reason)
            previous = None
            continue
        event, = peers
        if previous:
            if event["old_price"] is None:
                event["reasons"].append("unknown_previous_price")
            elif _price(event["old_price"]) != _price(previous["new_price"]):
                event["reasons"].append("history_gap")
        previous = event
    if previous:
        if ask is None:
            previous["reasons"].append("latest_ask_unavailable")
        elif _price(previous["new_price"]) != _price(ask):
            previous["reasons"].append("latest_ask_disagrees")
    return dict(present=lot is not None, price_per_unit=ask, history=events,
                reasons=sorted({reason for event in events for reason in event["reasons"]}))


def _totals(lots, history):
    asks = [r["money"]["price_per_unit"] for r in lots.values()]
    unknown = asks.count(None)
    covered = len(lots.keys() & history.keys())
    return dict(lots=len(asks), known=len(asks) - unknown, null=unknown,
                zero=sum(_price(ask) == 0 for ask in asks),
                with_history=covered, without_history=len(asks) - covered,
                history_rows=sum(map(len, history.values())),
                orphan_history_rows=sum(len(history[key]) for key in history.keys() - lots.keys()))


def compare_asks(before, after, rebound_lots, earlier_capture, later_capture):
    """Compare validated source facts. Neither side establishes currency or live price."""
    old_lots, new_lots = before["inventory_items"], after["inventory_items"]
    earlier, later, history_counts = _history(before.get(CHANGES, {}), after.get(CHANGES, {}))
    rows, counts, issues = [], Counter(), Counter()
    for key in sorted(old_lots.keys() | new_lots.keys() | earlier.keys() | later.keys()):
        old, new = old_lots.get(key), new_lots.get(key)
        left = _observe(old, earlier.get(key, []), earlier_capture)
        right = _observe(new, later.get(key, []), later_capture)
        reasons = set(left["reasons"]) | set(right["reasons"])
        if old is None and new is None:
            transition = "orphan"
        elif key in rebound_lots:
            transition = "rebound"
            reasons.add("rebound_lot")
        else:
            transition = _transition(old, new, _price(left["price_per_unit"]) != _price(right["price_per_unit"]))
            if transition == "changed":
                reasons.add("changed_ask")
        counts[transition] += 1
        # Keep textual differences and all history. Identical lots with
        # no history contribute only to coverage and transition counts.
        if transition != "unchanged" or left != right or left["history"]:
            rows.append(dict(lot=key, transition=transition, earlier=left, later=right, reasons=sorted(reasons)))
            issues.update(reasons)
    controls = dict(earlier=_totals(old_lots, earlier), later=_totals(new_lots, later),
                    transitions=dict(counts), history_transitions=history_counts,
                    reason_counts=dict(issues), review_lots=sum(bool(row["reasons"]) for row in rows))
    return dict(rows=rows, controls=controls, currency=None, posting_allowed=False, publish_allowed=False)
