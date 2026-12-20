"""Private discrepancy worksheet. No approval, inventory, or replay authority."""

from collections import Counter
from hashlib import sha256

from effects import ACKS, QUEUE, STEPS
from history import CACHE
from opening import opening_plan
from reconciliation import reconciliation_report
from snapshot import decode, digest, encode
from values import require


def _capture_cases(plan, summary, side):
    header, = plan["runs"]
    require(header["plan_sha256"] == summary["plan_sha256"] and header["input_sha256"] == summary["input_sha256"])
    sources = {row["source"]: row for row in plan["sources"]}
    require(len(sources) == len(plan["sources"]))
    exceptions = header["exceptions"]
    require(dict(Counter(r["reason"] for r in exceptions)) == summary["exception_counts"])
    rows = []
    for index, issue in enumerate(exceptions):
        source = issue["source"]
        if issue["reason"] == "requires_mapping":
            # Decision streams have a synthetic reference, no projected row.
            stream = issue["stream"]
            require(header["evidence"]["manifest"][stream]["disposition"] == "decision")
        else:
            require(source in sources)
            stream = sources[source]["stream"]
        rows.append(dict(kind="exception", side=side, index=index, source=source,
                         stream=stream, reason=issue["reason"]))

    for index, line in enumerate(plan["lines"]):
        if line["reasons"]:
            rows.append(dict(kind="line", side=side, index=index, source=line["line_id"],
                             order=line["order_id"], lot=line["lot"], reasons=line["reasons"],
                             ordered=line["ordered"], reserved=line["reserved"], picked=line["picked"],
                             uncovered=line["uncovered"], bridge=line["bridge"], historical=line["historical"],
                             line_total=line["line_total"], currency=None))
    require(len(rows) == len(exceptions) + summary["fenced_lines"])
    return sources, rows


def _position(sources, state, lot):
    if state is None:
        return None
    result = dict(quantity=state["quantity"], lot=state.get("lot", lot))
    if "location" in state:
        location = state["location"]
        result.update(location=location, bin_code=None)
        # Retain the reference even if this snapshot lacks the location.
        if location in sources:
            require(sources[location]["stream"] == "locations")
            result["bin_code"] = sources[location]["fact"]["code"]
    return result


def _movement_cases(movement, changes, before, after):
    for group, kind in (("lots", "lot"), ("placements", "placement")):
        rows = movement[group]
        require(len(rows) == changes["movement_trace"][group] == changes[group]["unresolved_keys"])
        require(sum(max(0, -r["difference"]) for r in rows) == changes[group]["short"])
        require(sum(max(0, r["difference"]) for r in rows) == changes[group]["excess"])
        for index, row in enumerate(rows):
            require(row["difference"] != 0)
            yield dict(kind=kind, side="pair", index=index, source=row["source"],
                       before=_position(before, row["before"], row["source"]),
                       after=_position(after, row["after"], row["source"]),
                       difference=row["difference"], new_packed_units=row["new_packed_units"],
                       identity_review=row["identity_review"],
                       allocations=[a["allocation"] for a in row["allocations"]])


def _evidence_cases(pair, changes):
    operations = pair["operation_evidence_changes"]
    lots = pair["lot_evidence_changes"]
    bindings = pair["listing_binding_changes"]
    require(len(operations) == changes["operation_evidence_changes"])
    require(len(lots) == changes["lot_evidence_changes"])
    require(len(bindings) == changes["listing_binding_changes"])

    # Stream totals also include indirect changes to a sibling's disposition.
    # Only changes to the operation's own evidence contribute to its review flag.
    flags = changes["review"]
    streams = Counter(row["stream"] for row in operations)
    require(streams.keys() <= {QUEUE, STEPS, ACKS})
    for stream in (QUEUE, STEPS, ACKS):
        require(streams[stream] == flags.get("changed_" + stream, 0))
        require(streams[stream] <= changes["streams"].get(stream, {}).get("changed", 0))
    for index, row in enumerate(operations):
        yield dict(kind="operation", side="pair", index=index, source=row["source"], stream=row["stream"],
                   changed_fields=row["changed_fields"], before=row["before"], after=row["after"])

    # One lot can change several fields or only its identity.
    fields = Counter(field for row in lots for field in row["changed_fields"])
    tracked = ("cost_per_unit", "price_paid", "price_currency", "price_source", "date_added")
    require(fields.keys() <= set(tracked))
    for field in tracked:
        require(fields[field] == flags.get("changed_" + field, 0))
    require(sum(row["identity_changed"] for row in lots) == flags.get("rebound_inventory_items", 0))
    for index, row in enumerate(lots):
        yield dict(kind="lot_evidence", side="pair", index=index, source=row["lot"], stream="inventory_items",
                   changed_fields=row["changed_fields"], identity_changed=row["identity_changed"],
                   before=row["before"], after=row["after"])

    # A listing reference can have several owners on either side of the comparison.
    require(len(bindings) == flags.get("changed_listing_bindings", 0))
    for index, row in enumerate(bindings):
        yield dict(kind="binding", side="pair", index=index, source=row["listing"], stream=CACHE,
                   before=row["before"], after=row["after"])


def review_register(earlier, later, *, comparison, report, earlier_options=None, later_options=None, opening_cost=None):
    """Rebuild the saved comparison and report before trusting their references.

    A case points into the exact sealed plan or comparison by zero-based index.
    Root exceptions and their effects on lines and bins overlap. Never sum the
    quantities across these families or net opposite placement differences.
    """
    require(type(comparison) is bytes and type(report) is bytes)
    expected = reconciliation_report(earlier, later, earlier_options=earlier_options, later_options=later_options,
                                     opening_cost=opening_cost, comparison=comparison)
    require(report == (encode(expected) + "\n").encode("utf-8"))
    pair = decode(comparison)
    changes = expected["changes"]
    scope = dict(inputs=pair["inputs"], plans=pair["plans"], comparison_sha256=sha256(comparison).hexdigest(),
                 report_sha256=sha256(report).hexdigest())
    require(changes["movement_trace"]["comparison_sha256"] == scope["comparison_sha256"])
    before, first = _capture_cases(opening_plan(earlier, **(earlier_options or {})), expected["earlier"], "earlier")
    after, second = _capture_cases(opening_plan(later, **(later_options or {})), expected["later"], "later")
    cases = first + second
    cases.extend(_movement_cases(pair["movement_trace"], changes, before, after))
    archive = changes.get("archive_inventory")
    if archive is not None:
        for index, row in enumerate(archive["changed"]):
            cases.append(dict(kind="archive", side="pair", index=index, stream=row["stream"],
                              change=row["kind"], before_count=row["before"], after_count=row["after"]))
    cases.extend(_evidence_cases(pair, changes))

    for row in cases:
        row["case_id"] = digest(["migration-review-v1", scope, row])
        row.update(status="pending", owner=None, reviewer=None, impact=None, containment=None,
                   evidence=None, follow_up=None)
    require(len({r["case_id"] for r in cases}) == len(cases))
    counts = Counter(r["kind"] for r in cases)
    return dict(mode="offline_review_register", review=True, outcome="hold",
                opening_allowed=False, posting_allowed=False, replay_allowed=False,
                promotion_allowed=False, publish_allowed=False, scope=scope,
                archive_tables_checked=archive["tables"] if archive is not None else None,
                counts={kind: counts[kind] for kind in ("exception", "line", "lot", "placement", "archive",
                                                        "operation", "lot_evidence", "binding")},
                comparison_review=changes["review"], outstanding_evidence=expected["outstanding_evidence"],
                cases=cases)
