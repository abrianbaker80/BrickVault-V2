"""Trace legacy deletion evidence in an already verified opening plan. No dispatch path."""

from collections import Counter, defaultdict

from effects import ACKS, QUEUE
from history import CACHE
from snapshot import identity
from values import require


def _binding(target, bindings, attempted):
    if target is None:
        return "no_target"
    if target not in bindings:
        return "missing_target"
    if bindings[target] is None:
        return "unbound_target"
    if attempted is None:
        return "present_unverified"
    return "same_listing" if bindings[target] == attempted else "different_listing"


def _counts(dispositions):
    return dict(historical=dispositions["historical"], fenced=dispositions["fenced"])


def trace(plan):
    """Keep each queued or attempted DELETE, including unchanged and contradictory records."""
    header, = plan["runs"]
    identify = identity(header["installation"])
    manifest = header["evidence"]["manifest"]
    have_acks = ACKS in manifest
    exceptions = defaultdict(list)
    for issue in header["exceptions"]:
        exceptions[issue["source"]].append(issue["reason"])

    bindings = {}
    requests = {}
    acknowledgements = defaultdict(Counter)
    ack_issues = defaultdict(list)
    streams = Counter()
    for entry in plan["sources"]:
        name, key, fact = entry["stream"], entry["source"], entry["fact"]
        streams[name] += 1
        if name == "inventory_items":
            bindings[key] = fact["bl_inventory_id"]
        elif name == ACKS and "queue" in fact:
            acknowledgements[fact["queue"]][fact["disposition"]] += 1
            ack_issues[fact["queue"]].extend(exceptions[key])
        elif name == QUEUE and (fact["queued_action"] == "DELETE"
                                or fact.get("conflicting_action") == "DELETE"
                                or (fact["has_dispatch_attempt"] and fact["action"] == "DELETE")):
            require(key not in requests)
            requests[key] = fact

    for name in ("inventory_items", QUEUE, ACKS):
        require(streams[name] == (manifest[name]["count"] if name in manifest else 0))
    owners = Counter(bindings.values())
    rows = []
    ack_totals = Counter()
    for key, fact in sorted(requests.items()):
        target = fact.get("target")
        # A queued operation can be retained in action when there is no wire
        # record. Never infer a send or its destination from the present lot.
        attempted = fact["has_dispatch_attempt"]
        remote = fact.get("attempt_remote_lot") if attempted else None
        bound = bindings.get(target)
        ack_totals.update(acknowledgements[key])
        rows.append(dict(
            source=key, disposition=fact["disposition"], reason=fact["reason"], state=fact["state"],
            queued_action=fact["queued_action"], conflicting_action=fact.get("conflicting_action"),
            has_dispatch_attempt=attempted,
            attempted_action=fact["action"] if attempted else None, attempts=fact.get("attempts"),
            has_remote_result=fact["has_remote_result"], has_completion_time=fact["has_completion_time"],
            attempted_listing=identify(CACHE, int(remote)) if remote is not None else None,
            attempted_listing_owners=owners[remote] if remote is not None else None,
            target=target, target_listing=identify(CACHE, int(bound)) if bound is not None else None,
            binding_state=_binding(target, bindings, remote),
            exceptions=sorted(exceptions[key]), target_exceptions=sorted(exceptions[target]),
            acknowledgements=_counts(acknowledgements[key]) if have_acks else None,
            acknowledgement_exceptions=sorted(ack_issues[key]) if have_acks else None,
        ))

    controls = dict(
        total=len(rows), **_counts(Counter(row["disposition"] for row in rows)),
        without_attempt=sum(not row["has_dispatch_attempt"] for row in rows),
        completed_without_attempt=sum(not row["has_dispatch_attempt"] and row["state"] == "COMPLETED"
                                      for row in rows),
        binding_states=dict(Counter(row["binding_state"] for row in rows)),
        acknowledgements=_counts(ack_totals) if have_acks else None,
        exception_counts=dict(Counter(reason for row in rows for reason in row["exceptions"])),
    )
    require(controls["total"] == controls["historical"] + controls["fenced"])
    return dict(rows=rows, controls=controls, replay_allowed=False, posting_allowed=False,
                promotion_allowed=False, publish_allowed=False)


def attach_deletion_evidence(history, earlier, later):
    """Annotate disputes with observed deletion keys. Never resolve a missing binding."""
    counts = {}
    for side, plan in (("earlier", earlier), ("later", later)):
        by_pair = defaultdict(list)
        missing = [row[side] for row in history["rows"] if row["classification"] == "disputed"
                   and row[side] and row[side]["listing"] and row[side]["current_listing"] is None]
        for request in trace(plan)["rows"] if missing else ():
            if (request["disposition"] == "historical" and request["queued_action"] == "DELETE"
                    and request["attempted_action"] == "DELETE" and request["has_remote_result"]
                    and request["binding_state"] == "unbound_target" and request["attempted_listing"]
                    and request["attempted_listing_owners"] == 0):
                by_pair[request["target"], request["attempted_listing"]].append(request["source"])

        # One order line may have draws from several bins. Count each queue
        # entry once, keep repeated sends separate and never choose a winner.
        entries, lines = set(), set()
        allocations = units = 0
        for detail in missing:
            keys = by_pair.get((detail["lot"], detail["listing"]), [])
            if keys:
                detail["recorded_deletions"] = sorted(keys)
                entries.update(keys)
                lines.add(detail["line"])
                allocations += 1
                units += detail["units"]
        counts[side] = dict(requests=len(entries), lines=len(lines), allocations=allocations, units=units)
    history["controls"]["deletion_evidence"] = counts
