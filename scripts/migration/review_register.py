"""Private discrepancy worksheet. No approval, inventory, or replay authority."""

from collections import Counter
from copy import deepcopy
from hashlib import sha256

from effects import ACKS, QUEUE, STEPS
from history import CACHE
from opening import opening_plan
from physical_evidence import set_checks
from reconciliation import reconciliation_report
from snapshot import decode, digest, encode, identity
from values import require


def _shipment_evidence(line, sources, header):
    """Use only the historical link already verified by the opening plan."""
    source = sources[line["line_id"]]
    fact = source["fact"]
    if "shipment_link" not in fact:
        return {}
    link = fact["shipment_link"]
    require(link["review_sha256"] == header["evidence"].get("shipment_review_sha256"))
    require(source["stream"] == "order_items" and fact["source"] == line["line_id"])
    require(fact["order"] == line["order_id"] and fact["lot"] == line["lot"])
    order = sources[line["order_id"]]
    require(order["stream"] == "orders" and order["fact"]["disposition"] == "shipment_history")
    require(fact["quantity"] == fact["picked"] == fact["packed"] == line["ordered"])
    require(not any(line[k] for k in ("reserved", "picked", "uncovered", "historical", "bridge")))

    # The reported reference points to the replacement item in this capture.
    # Display both listings using the same private keys as the binding cases.
    reported = sources[link["reported_lot"]]
    replacement = reported["fact"]
    require(reported["stream"] == "inventory_items" and replacement["item_no"] != fact["item_no"])
    require(replacement["bl_inventory_id"] != fact["remote_lot"])
    if line["lot"] is None:
        require(link["resolution"] == "history_only")
    else:
        target = sources[line["lot"]]
        require(link["resolution"] == "matched" and target["stream"] == "inventory_items")
        require(target["fact"]["bl_inventory_id"] == fact["remote_lot"])
        require(all(target["fact"][k] == fact[k] for k in ("item_type", "item_no", "color", "condition")))
    identify = identity(header["installation"])
    return dict(shipment_link=dict(link), shipment=dict(
        listing=identify(CACHE, int(fact["remote_lot"])),
        replacement_listing=identify(CACHE, int(replacement["bl_inventory_id"])),
        picked=fact["picked"], packed=fact["packed"]))


def _capture_cases(plan, summary, side):
    header, = plan["runs"]
    unsigned = {k: v for k, v in header.items() if k != "plan_sha256"}
    require(header["plan_sha256"] == summary["plan_sha256"] == digest(dict(plan, runs=[unsigned])))
    require(header["input_sha256"] == summary["input_sha256"])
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
                             line_total=line["line_total"], currency=None, **_shipment_evidence(line, sources, header)))
    require(len(rows) == len(exceptions) + summary["fenced_lines"])
    return sources, rows


def _packing_deductions(pair, changes, before, after):
    """Join the verified comparison back to both plans, outside the case counts."""
    credits = pair.get("packing_deductions", [])
    if not credits:
        require("packing_deductions" not in changes)
        return {}
    rows = []
    for row in credits:
        allocation = after[row["allocation"]]["fact"]
        line = after[row["line"]]["fact"]
        place = after[row["placement"]]["fact"]
        previous = before.get(row["allocation"])
        require(previous is None or previous["fact"]["consumed"] is None)
        require(allocation["line"] == row["line"] and allocation["placement"] == row["placement"])
        require(allocation["consumed"] and allocation["packed"] == row["quantity"] > 0)
        require(line["order"] == row["order"] and line["lot"] == row["lot"] == place["lot"])
        location = after[place["location"]]["fact"]
        rows.append(dict(row, bin_code=location["code"], location=place["location"]))
    return dict(packing_deductions=dict(controls=changes["packing_deductions"], rows=rows))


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


def _review_rows(rows, controls, count):
    # Keep the index into the complete comparison, including skipped observations.
    selected = [(i, row) for i, row in enumerate(rows) if row["reasons"]]
    require(len(selected) == controls[count])
    reasons = Counter(reason for _, row in selected for reason in row["reasons"])
    require(dict(reasons) == controls["reason_counts"])
    return selected


def _history_cases(pair, changes):
    flags = changes["review"]
    asks = pair["asking_prices"]
    prices = _review_rows(asks["rows"], changes["asking_prices"], "review_lots")
    require(len(prices) == flags.get("asking_prices", 0))
    for index, row in prices:
        yield dict(kind="ask", side="pair", index=index, source=row["lot"], reasons=row["reasons"],
                   transition=row["transition"], currency=asks["currency"],
                   before=row["earlier"], after=row["later"])

    figures = _review_rows(pair["figure_custody"]["rows"], changes["figure_custody"], "review_figures")
    require(len(figures) == flags.get("figure_custody", 0))
    for index, row in figures:
        yield dict(kind="figure", side="pair", index=index, source=row["source"], reasons=row["reasons"],
                   transition=row["transition"], changed_fields=row["changed_fields"],
                   before=row["earlier"], after=row["later"])

    history = pair["packing_history"]["rows"]
    require(all(row["classification"] == ("disputed" if row["reasons"] else "corroborated_minifig_color")
                for row in history))
    controls = changes["packing_history"]["disputed"]
    disputed = _review_rows(history, controls, "allocations")
    # A single disputed allocation can have observations in both captures.
    # Only the side carrying a dispute contributes to that side's units and flags.
    for side, prefix in (("earlier", "earlier_"), ("later", "")):
        observed = [row[side] for _, row in disputed if row[side] and row[side]["dispute"]]
        require(controls[side] == dict(allocations=len(observed), units=sum(r["units"] for r in observed)))
        reasons = Counter(r["dispute"] for r in observed)
        kinds = ("unresolved_consumption", "unverified_packing_time", "prior_order_not_open")
        require(reasons.keys() <= set(kinds))
        for reason in kinds:
            require(reasons[reason] == flags.get(prefix + reason, 0))
    for index, row in disputed:
        yield dict(kind="packing", side="pair", index=index, source=row["source"], reasons=row["reasons"],
                   classification=row["classification"], before=row["earlier"], after=row["later"])


def _presence_cases(pair, changes, before, after):
    if "presence" not in pair:
        require("presence" not in changes)
        return
    evidence = pair["presence"]
    require(evidence["controls"] == changes["presence"] and len(evidence["rows"]) == changes["presence"]["total"])
    for index, row in enumerate(evidence["rows"]):
        stream, source = row["stream"], row["source"]
        observed, absent = (after, before) if row["side"] == "later" else (before, after)
        if stream == "listing_bindings":
            owners = row["after"] if row["side"] == "later" else row["before"]
            require(owners and all(observed.get(owner["lot"], {}).get("stream") == "inventory_items"
                                   for owner in owners))
        else:
            require(source not in absent and observed.get(source, {}).get("stream") == stream)
        yield dict(kind="presence", side=row["side"], index=index, stream=stream, source=source,
                   transition=row["transition"], before=row["before"], after=row["after"])


def _pending_case(scope, row):
    return dict(row, case_id=digest(["migration-review-v1", scope, row]), status="pending",
                owner=None, reviewer=None, impact=None, containment=None, evidence=None, follow_up=None)


def with_bin_reviews(register, physical, observations):
    """Join only checked exceptions from the current physical_report to the fresh source register."""
    scope = register["scope"]
    require(physical["plan_sha256"] == scope["plans"][1] and physical["outcome"] == "hold")
    require(physical["observations_sha256"] == digest(sorted(observations, key=lambda r: r["evidence_id"])))
    require("bin_count" not in register["counts"])
    evidence = {r["evidence_id"]: r for r in observations}
    require(len(evidence) == len(observations))
    set_reasons, set_totals = set_checks(observations)
    require(all(encode(physical["controls"].get(k)) == encode(v) for k, v in set_totals.items()))
    rows = []
    for index, position in enumerate(physical["positions"]):
        if position["evidence_id"] is None:
            continue
        require(position["evidence_id"] in evidence)
        checked = evidence.pop(position["evidence_id"])
        for key in ("position_id", "lot", "location_id", "bin_code", "counted_units"):
            require(encode(checked[key]) == encode(position[key]))
        reasons = [r for r in position["outstanding"] if r.startswith("set_contents_")]
        require(reasons == set_reasons.get(checked["evidence_id"], []))
        if position["outstanding"]:
            rows.append(dict(index=index, source=checked["evidence_id"], observation=checked,
                             position=position, reasons=position["outstanding"]))
    for index, found in enumerate(physical["found"]):
        require(found["evidence_id"] in evidence and encode(evidence.pop(found["evidence_id"])) == encode(found))
        rows.append(dict(index=index, source=found["evidence_id"], observation=found,
                         position=None, reasons=["unexpected_placement", *set_reasons.get(found["evidence_id"], [])]))
    require(not evidence)
    controls = physical["controls"]
    positions = [r["position"] for r in rows if r["position"] is not None]
    require(sum(p["uncompared_units"] for p in positions) == controls["uncompared_units"])
    require(sum(p["shortage_units"] for p in positions) == controls["shortage_units"])
    require(sum(p["excess_units"] for p in positions) + sum(r["counted_units"] for r in physical["found"])
            == controls["excess_units"])
    require(sum(bool(p["shortage_units"] or p["excess_units"]) for p in positions) + len(physical["found"])
            == controls["mismatched_positions"])
    if not rows:
        return register
    extra = [_pending_case(scope, dict(deepcopy(row), side="physical", kind="bin_count")) for row in rows]
    return dict(register, counts=dict(register["counts"], bin_count=len(extra)), cases=register["cases"] + extra)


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
    cases.extend(_history_cases(pair, changes))
    cases.extend(_presence_cases(pair, changes, before, after))

    cases = [_pending_case(scope, row) for row in cases]
    require(len({r["case_id"] for r in cases}) == len(cases))
    counts = Counter(r["kind"] for r in cases)
    return dict(mode="offline_review_register", review=True, outcome="hold",
                opening_allowed=False, posting_allowed=False, replay_allowed=False,
                promotion_allowed=False, publish_allowed=False, scope=scope,
                archive_tables_checked=archive["tables"] if archive is not None else None,
                counts={kind: counts[kind] for kind in ("exception", "line", "lot", "placement", "archive",
                                                        "operation", "lot_evidence", "binding",
                                                        "ask", "figure", "packing", "presence")},
                comparison_review=changes["review"], outstanding_evidence=expected["outstanding_evidence"],
                cases=cases, **_packing_deductions(pair, changes, before, after))
