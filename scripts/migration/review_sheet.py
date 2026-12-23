"""Printable offline view of a freshly verified discrepancy register."""

from html import escape
from itertools import groupby

from count_sheet import describe_item
from physical_evidence import set_inspection
from review_register import review_register


_GROUPS = (("placement", "Bin differences"), ("lot", "Lot differences"), ("exception", "Exceptions"),
           ("line", "Affected order lines"), ("archive", "Archive changes"), ("operation", "Operation changes"),
           ("lot_evidence", "Lot evidence changes"), ("binding", "Listing binding changes"),
           ("ask", "Asking price reviews"), ("figure", "Figure custody reviews"), ("packing", "Packing disputes"),
           ("presence", "Records in one capture"))

_LOT_FIELDS = ("quantity", "date_added", "cost_per_unit", "cost_currency", "price_paid", "price_currency",
               "price_source")

_STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f5f6f2;color:#213731;font:16px/1.5 "Segoe UI",system-ui,sans-serif;overflow-wrap:anywhere}
.wrap,main{width:min(92%,66rem);margin:auto}
header{background:#173a33;color:#fff}
.wrap,.title,.caption,.facts,nav,.checks{display:flex;align-items:center;gap:.8rem;flex-wrap:wrap}
.wrap{padding:1.05rem 0}
.brand{font-size:1.18rem;letter-spacing:-.04em}
.brand:before{content:"";display:inline-block;width:8px;height:8px;background:#ffc454;
 box-shadow:10px 0 #ffc454,0 10px #ffc454,10px 10px #ffc454;margin:0 1.25rem 9px 0;border-radius:2px}
.private{margin-left:auto;color:#c7e4dc;font-size:.88rem}
main{padding:2rem 0 3rem}
h1,h2,h3,h4,p,dl,dd{margin:0}
h1{font-size:clamp(1.7rem,4.7vw,2.45rem);letter-spacing:-.045em;line-height:1.2}
h2{font-size:1.27rem;letter-spacing:-.02em}
h3{font-size:1.08rem}
p,.muted,dt{color:#4b625c}
p{margin-top:.55rem}
.hold,.delta{border-radius:5px;padding:.24rem .65rem;font-size:.92rem;font-weight:650}
.hold{margin-left:auto;background:#ffedbe;color:#754600}
nav{margin:1.4rem 0 .8rem;gap:.55rem}
nav>*{background:white;border:1px solid #d5ded9;border-radius:7px;padding:.6rem .8rem;font-size:.94rem}
nav strong{margin-right:.45rem;font-size:1.05rem}
a,summary{color:#106450;font-weight:600;cursor:pointer;text-underline-offset:3px}
a:hover,summary:hover{color:#133d34}
:focus-visible{outline:3px solid #116793;outline-offset:3px}
section{margin-top:1.8rem;scroll-margin-top:1rem}
.panel{margin-top:.7rem;border:1px solid #d5ded9;background:#fff;border-radius:10px}
article,.pad{padding:1.05rem 1.3rem}
article+article{border-top:1px solid #d5ded9}
.caption{gap:.6rem}
.trace{margin-left:auto;font-size:.9rem;color:#4b625c;font-variant-numeric:tabular-nums}
@media(max-width:38rem){.trace{width:100%}}
.delta{background:#deeffa;color:#174e79}
.short{background:#fce6df;color:#943417}
.facts{align-items:start;gap:.5rem 2rem;margin:.75rem 0}
.facts div{min-width:5rem}
dt,summary,.muted{font-size:.9rem}
.facts dd{font-size:1.12rem;font-weight:600;font-variant-numeric:tabular-nums}
table{width:100%;table-layout:fixed;border-collapse:collapse;font-variant-numeric:tabular-nums}
caption,th,td{text-align:left;vertical-align:top;padding:.3rem .45rem}
caption{padding:.45rem 0;color:#4b625c}
th,td{border-bottom:1px solid #d5ded9}
thead,.changed{background:#eef6f3}
.bindings{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem;margin-top:.7rem}
.bindings dl{padding:.5rem 0;break-inside:avoid}
.bindings dl+dl{border-top:1px solid #d5ded9}
details{margin-top:.65rem}
.refs div{display:grid;grid-template-columns:9rem 1fr;gap:.5rem;padding-top:.55rem}
.refs dd{font: .84rem/1.6 ui-monospace,Consolas,monospace}
.checks{padding:0 0 0 1.2rem;gap:.3rem 2rem;margin-bottom:0}
.checks li{flex:1 1 40%}
@media(max-width:38rem){
 .wrap{gap:.45rem}.private{width:100%;margin:0}.hold{margin-left:0}
 main{padding-top:1.3rem}nav>*{flex:1 1 45%;padding:.45rem}
 .facts{gap:.6rem 1rem}.facts div{min-width:4rem}.refs div{display:block}
 .bindings{grid-template-columns:1fr}th,td{padding:.3rem .2rem;font-size:.9rem;hyphens:auto}
 article,.pad{padding:1rem}.checks li{flex-basis:100%}
}
@media print{
 html{font-size:13px}
 body{background:white;color:black;font-size:10pt;line-height:1.3}
 .wrap,main{width:100%;padding:0}
 header,.private,.hold,.delta{background:none;color:black}nav,.brand:before{display:none}
 h1{font-size:20pt}.title{margin-top:.4rem}section{margin-top:.8rem}
 .panel,.facts,p,details,.checks{margin-top:.35rem}.facts{margin-bottom:0}
 article,.pad{padding:.65rem 1rem;break-inside:avoid}
 h2,h3,h4,caption{break-after:avoid}tr{break-inside:avoid}.refs div{padding-top:.12rem}
 .refs dd{font-size:9pt;line-height:1.35}
 summary{display:block;font-weight:600}
 details::details-content{display:block;content-visibility:visible}
}
"""


def _text(value):
    return escape(str(value)) if value is not None else "Unknown"


def _label(key):
    return key.replace("_", " ").capitalize()


def _list(items, style="facts"):
    body = "".join(f"<div><dt>{_text(k)}</dt><dd><bdi>{_text(v)}</bdi></dd></div>" for k, v in items)
    return f'<dl class="{style}">{body}</dl>'


def _references(title, pairs):
    return f"<details><summary>{_text(title)}</summary>{_list(pairs, 'refs')}</details>"


def packing_summary(register):
    """Display supported deductions separately from unresolved stock differences."""
    evidence = register.get("packing_deductions")
    if not evidence:
        return ""
    totals = evidence["controls"]
    facts = _list([("Pieces", totals["units"]), ("Orders", totals["orders"]),
                   ("Order lines", totals["lines"]), ("Lines split across bins", totals["split_lines"])])
    lines = []
    for line, group in groupby(evidence["rows"], key=lambda row: row["line"]):
        draws = list(group)
        first = draws[0]
        units = sum(row["quantity"] for row in draws)
        refs = [("Order", first["order"]), ("Line", line), ("Lot", first["lot"])]
        bins = []
        for _, siblings in groupby(draws, key=lambda row: row["placement"]):
            batch = list(siblings)
            name = batch[0]["bin_code"]
            count = sum(row["quantity"] for row in batch)
            bins.append(f'<bdi>{_text(name)}</bdi> × {count}')
            refs.append((f"{name} position", batch[0]["placement"]))
            refs.extend((f'{name} × {row["quantity"]}', row["allocation"]) for row in batch)
        label = f'Order {first["order"][:8]} · Line {line[:8]} · {units} packed'
        lines.append(f'<details><summary>{_text(label)} · {" · ".join(bins)}</summary>'
                     f'{_list(refs, "refs")}</details>')
    return f"""<section><h2>Packing deductions</h2>
<p>These pieces already count toward the stock comparison. Do not deduct them again.
Check bin differences separately. Packing alone cannot confirm carrier handoff.</p>
<div class="panel pad">{facts}{"".join(lines)}</div></section>"""


def _movement(row, refs):
    bins, facts = [], []
    for key, label in (("before", "Earlier"), ("after", "Later")):
        state = row[key]
        facts.append((label, state["quantity"] if state else "Absent"))
        if state:
            refs.append((label + " lot", state["lot"]))
            if "location" in state:
                refs.append((label + " location", state["location"]))
                bins.append(state["bin_code"] or "Unknown bin")
    facts.append(("Newly packed", row["new_packed_units"]))
    refs.extend(("Allocation", key) for key in row["allocations"])
    diff = row["difference"]
    title = " → ".join(dict.fromkeys(bins)) if bins else "Lot " + row["source"][:8]
    css, word = ("short", "short") if diff < 0 else ("excess", "extra")
    trace = " · ".join(dict.fromkeys(f'Lot {state["lot"][:8]}' for state in (row["before"], row["after"])
                                     if state and "location" in state))
    if trace:
        trace = f'<span class="trace">{_text(trace)} · Position {_text(row["source"][:8])}</span>'
    result = (f'<div class="caption"><h3><bdi>{_text(title)}</bdi></h3>'
              f'<span class="delta {css}">{abs(diff)} {word}</span>{trace}</div>')
    if row["identity_review"]:
        result += "<p>Check identity · " + _text(", ".join(map(_label, row["identity_review"]))) + "</p>"
    return result + _list(facts)


def _observation(value):
    if type(value) is bool:
        return "Yes" if value else "No"
    return _text(value)


def _comparison(caption, fields, sides, changed=()):
    rows = []
    for key, name in fields.items():
        style = ' class="changed"' if key in changed else ""
        label = name + (" (changed)" if key in changed else "")
        cells = "".join(f'<td><bdi>{_observation(side[key]) if side is not None else "Absent"}</bdi></td>'
                        for side in sides)
        rows.append(f'<tr{style}><th scope="row">{_text(label)}</th>{cells}</tr>')
    return (f'<table><caption>{_text(caption)}</caption><thead><tr><th scope="col">Field</th>'
            '<th scope="col">Earlier</th><th scope="col">Later</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def _changed_evidence(row):
    before, after = row["before"], row["after"]
    changed = row["changed_fields"]
    if row["kind"] == "operation":
        title = _label(row["stream"])
        fields = {key: _label(key) for key in changed + list(before)}
        caption = "Recorded operation evidence"
        if "queued_action" in before:
            fields["attempts"] = "Recorded retry count"
            caption = ("Action shows the recorded attempt when present. Otherwise it repeats the queued action. "
                       "The retry count cannot establish how many calls reached the provider.")
    else:
        title = "Lot"
        fields = {key: _label(key) for key in _LOT_FIELDS}
        caption = "Lot evidence · Identity changed · " + ("Yes" if row["identity_changed"] else "No")
    return (f'<h3>{_text(title)} · {_text(row["source"][:8])}</h3>'
            + _comparison(caption, fields, (before, after), changed))


def _presence(row):
    earlier = row["side"] == "earlier"
    label = "Earlier only" if earlier else "Later only"
    data = row["before"] if earlier else row["after"]
    if row["stream"] == "listing_bindings":
        heading = "Listing"
        # Show all observed owners without implying a replacement or a sale.
        fields = [("Lot", "lot"), *((_label(key), key) for key in _LOT_FIELDS)]
        body = "".join(_list([(name, lot[key]) for name, key in fields], "refs") for lot in data)
        caption = "Only this capture links local stock to the listing. Check each lot and the listing history."
    else:
        if row["stream"] == "inventory_items":
            heading = "Lot"
            names = {name: _label(name) for name in (*_LOT_FIELDS, "listing")}
            caption = "Check the lot, its bin and the original cost evidence before attributing a stock change."
        else:
            heading = _label(row["stream"])
            names = {key: _label(key) for key in data}
            if "queued_action" in data:
                names["attempts"] = "Recorded retry count"
            caption = "Check the original operation and its result before deciding what happened. Leave replay disabled."
        body = _comparison("Recorded evidence", names, (row["before"], row["after"]))
    return (f'<h3>{label} · {_text(heading)} · {_text(row["source"][:8])}</h3>'
            f'<p>{caption}</p>{body}')


def _bindings(row):
    # Keep all owners on their own side. Array order cannot pair a replacement with an earlier lot.
    shared = {lot["lot"] for lot in row["before"]} & {lot["lot"] for lot in row["after"]}
    sides = []
    for key, label in (("before", "Earlier"), ("after", "Later")):
        lots = row[key]
        noun = "lot" if len(lots) == 1 else "lots"
        details = []
        for lot in lots:
            link = "Both captures" if lot["lot"] in shared else label + " only"
            fields = [("Lot", lot["lot"]), ("Linked in", link)]
            fields.extend((_label(field), lot[field]) for field in _LOT_FIELDS)
            details.append(_list(fields, "refs"))
        sides.append(f'<div><h4>{label} · {len(lots)} {noun}</h4>{"".join(details)}</div>')
    return (f'<h3>Listing {_text(row["source"][:8])}</h3>'
            '<p>Check each lot separately. A shared listing cannot establish cost or identity.</p>'
            f'<div class="bindings">{"".join(sides)}</div>')


def _labels(keys):
    return " · ".join(map(_label, keys)) or "None recorded"


def _ask(row, refs):
    sides = []
    for side, label in (("before", "Earlier"), ("after", "Later")):
        state = row[side]
        # An orphan history event can survive the lot itself.
        sides.append(dict(price=state["price_per_unit"] if state["present"] else "Absent",
                          history=len(state["history"]), reasons=_labels(state["reasons"])))
        for event in state["history"]:
            if event["reasons"]:
                refs.append((label + " event", event["source"]))
                refs.append(("Recorded change", f'{event["changed_at"]} · '
                             f'{event["old_price"] or "Unknown"} → {event["new_price"] or "Unknown"}'))
                refs.append(("Event flags", _labels(event["reasons"])))
                if event["changed_fields"]:
                    refs.append(("Changed fields", _labels(event["changed_fields"])))
    fields = dict(price="Asking price per unit", history="History records", reasons="History flags")
    return _comparison("Recorded asking prices. Currency unverified.", fields, sides,
                       ("price",) if row["transition"] == "changed" else ())


def _receipt(state, role):
    if state[role] is None:
        return "Absent"
    receipt = state[role + "_receipt"]
    if receipt is None:
        return None
    request = "Request present" if receipt["has_request_payload"] else "Request absent"
    response = "Response present" if receipt["has_response_payload"] else "Response absent"
    return " · ".join((_label(receipt["disposition"]), request, response))


def _figure(row, refs):
    fields = dict(disposition="Recorded status", intake_receipt="Intake receipt",
                  completion_receipt="Completion receipt", original="Original lot", lot="Linked lot",
                  catalog_candidates="Catalog candidates", inventory_candidates="Inventory candidates",
                  reasons="Custody flags")
    sides = []
    for side, label in (("before", "Earlier"), ("after", "Later")):
        state = row[side]
        if state is None:
            sides.append(None)
            continue
        sides.append(dict(disposition=_label(state["disposition"]), intake_receipt=_receipt(state, "intake"),
                          completion_receipt=_receipt(state, "completion"),
                          original=state["original"], lot=state["lot"], reasons=_labels(state["reasons"]),
                          catalog_candidates=len(state["catalog_candidates"]),
                          inventory_candidates=len(state["inventory_candidates"])))
        for key in ("number", "condition", "catalog", "unit", "intake", "completion"):
            if state[key] is not None:
                refs.append((label + " " + key, state[key]))
    changes = row["changed_fields"]
    summary = f'<p>Changed fields · {_text(_labels(changes))}</p>' if changes else ""
    return summary + _comparison("Verify physical custody separately.", fields, sides, changes)


def _packing(row, refs):
    fields = dict(units="Packed units", dispute="Dispute", color="Color match", fences="Other holds",
                  lot="Lot", placement="Placement", listing="Order listing", current_listing="Lot listing",
                  deletions="Linked historical deletion requests", reasons="Packing flags")
    sides = []
    for side, label in (("before", "Earlier"), ("after", "Later")):
        state = row[side]
        if state is None:
            sides.append(None)
            continue
        deletions = state.get("recorded_deletions", [])
        dispute = {"unresolved_consumption": "Unverified stock use", "unverified_packing_time": "Packing time unverified",
                   "prior_order_not_open": "Order was not open", None: "None recorded"}[state["dispute"]]
        sides.append(dict(units=state["units"], dispute=dispute,
                          color=_label(state["color_representation"]), fences=_labels(state["fences"]),
                          lot=state["lot"], placement=state["placement"], listing=state["listing"],
                          current_listing=state["current_listing"], deletions=len(deletions),
                          reasons=_labels(state["reasons"])))
        for key in ("order", "line", "location", "catalog"):
            if state[key] is not None:
                refs.append((label + " " + key, state[key]))
        refs.extend((label + " deletion", source) for source in deletions)
    caption = ("Review this allocation once. Do not add or deduct these units. "
               "Zero means no qualifying historical link. A deletion attempt may still be recorded.")
    if any(side and side["deletions"] for side in sides):
        caption += " A deletion request can appear under several allocations."
    return _comparison(caption, fields, sides)


def _history(row, refs):
    group, title, render = {
        "ask": ("asking_prices", "Lot", _ask),
        "figure": ("figure_custody", "Figure", _figure),
        "packing": ("packing_history", "Allocation", _packing),
    }[row["kind"]]
    refs.append(("Comparison row", f'{group}.rows[{row["index"]}]'))
    change = row["transition"] if "transition" in row else row["classification"]
    reasons = [reason for reason in row["reasons"] if reason != change]
    flags = f'<p>{_text(_labels(reasons))}</p>' if reasons else ""
    return f'<h3>{title} {_text(row["source"][:8])} · {_text(_label(change))}</h3>' + flags + render(row, refs)


def _set_details(inspection):
    fields = {"condition": "condition", "set_subcondition": "completeness",
              "has_box": "box", "has_instructions": "instructions"}
    outcomes = {"matched": "Matches record", "different": "Differs from record", "unknown": "Incomplete check"}
    entries = []
    for group in inspection["groups"]:
        units = group["units"]
        label = f"{units:,} set" + ("" if units == 1 else "s")
        if group["uninspected"]:
            entries.append(f"<li>{label} · No inspection recorded</li>")
            continue
        condition = {"N": "New", "U": "Used", None: "Condition unknown"}[group["condition"]]
        completeness = {"C": "Complete", "B": "Incomplete", "S": "Set code S",
                        None: "Completeness unknown"}[group["set_subcondition"]]
        presence = {True: "present", False: "absent", None: "unknown"}
        details = [condition, completeness, "Box " + presence[group["has_box"]],
                   "Instructions " + presence[group["has_instructions"]]]
        for key, prefix in (("different_fields", "Different"), ("unknown_fields", "Unverified")):
            if group[key]:
                details.append(prefix + " (" + ", ".join(fields[k] for k in group[key]) + ")")
        entries.append(f'<li><strong>{label} · {outcomes[group["outcome"]]}</strong><br>'
                       + " · ".join(details) + "</li>")
    return "<h4>Physical inspection</h4><ul>" + "".join(entries) + "</ul>"


def _bin_count(row, refs):
    observation, position = row["observation"], row["position"]
    item = observation["identity"]
    refs.extend([("Physical record", "positions" if position else "found"), ("Lot", observation["lot"]),
                 ("Location", observation["location_id"]), ("Witness", observation["witness_id"]),
                 ("Listing", item["bl_inventory_id"])])
    name, details = describe_item(item)
    inspection = set_inspection(observation)
    if item["item_type"] == "SET":
        details = "Recorded · " + details
    title = " · ".join(_label(reason) for reason in row["reasons"])
    facts = [("Recorded", position["recorded_units"] if position else "No placement"),
             ("Counted", observation["counted_units"])]
    if position:
        refs.append(("Position", position["position_id"]))
        if position["shortage_units"] or position["excess_units"]:
            facts.extend([("Short", position["shortage_units"]), ("Extra", position["excess_units"])])
        elif position["unknown_units"] or position["uncompared_units"]:
            facts.append(("Difference", "Check custody first"))
        else:
            facts.append(("Quantity", "Matches record"))
        facts.extend([("Reserved", position["customer_units"]), ("Picked", position["picked_units"]),
                      ("Build holds", position["build_units"])])
    else:
        facts.append(("Extra", observation["counted_units"]))
    return (f'<h3><bdi>{_text(observation["bin_code"])}</bdi> · {_text(title)}</h3>'
            f'<p>{_text(name)} · {_text(details)}</p><p>Lot {_text(item["inventory_key"])} · '
            f'{_text(observation["observed_at"])}</p>' + _list(facts)
            + (_set_details(inspection) if inspection else ""))


def _reviewed_shipment(row, refs):
    link, history = row["shipment_link"], row["shipment"]
    refs.extend([("Order", row["order"]), ("Reported lot", link["reported_lot"]),
                 ("Original listing", history["listing"]), ("Replacement listing", history["replacement_listing"])])
    if link["resolution"] == "matched" and row["lot"] is not None:
        refs.append(("Matched lot", row["lot"]))
        result = f'The original listing matches lot {_text(row["lot"][:8])} in this capture.'
    elif link["resolution"] == "history_only" and row["lot"] is None:
        result = 'The original listing is absent from this capture. That alone cannot prove a sellout.'
    else:
        raise ValueError("Inconsistent historical shipment link")
    refs.extend((label + " SHA-256", link[key + "_sha256"]) for label, key in
                (("Prior archive", "archive"), ("Audit", "audit"), ("Review", "review"), ("Entry", "entry")))
    amounts = _list([("Ordered", row["ordered"]), ("V1 picked", history["picked"]), ("V1 packed", history["packed"]),
                     ("Active reservations", row["reserved"]), ("Active picks", row["picked"]),
                     ("Uncovered", row["uncovered"]), ("Line total", row["line_total"])])
    return (f'<h3>{_text(_label(row["side"]))} capture · Order {_text(row["order"][:8])} · Historical shipment</h3>'
            f'<p>The reload reused reported lot {_text(link["reported_lot"][:8])} for another item. {result}</p>'
            f'{amounts}<p>This line has no supporting bin allocations. Check the original packing records. '
            'Do not deduct these units again.</p>'
            f'<p>{_text(_labels(row["reasons"]))}</p><p class="muted">Currency unverified.</p>')


def _case(row, number):
    kind, side = row["kind"], row["side"]
    refs = [("Case ID", row["case_id"]), ("Evidence index", row["index"])]
    if "source" in row:
        refs.append(("Source", row["source"]))
    if kind == "bin_count":
        body = _bin_count(row, refs)
    elif kind in ("placement", "lot"):
        body = _movement(row, refs)
    elif kind == "presence":
        refs.extend([("Stream", row["stream"]), ("Observed in", _label(side) + " capture")])
        body = _presence(row)
    elif kind in ("operation", "lot_evidence", "binding"):
        refs.append(("Stream", row["stream"]))
        body = _bindings(row) if kind == "binding" else _changed_evidence(row)
    elif kind in ("ask", "figure", "packing"):
        body = _history(row, refs)
    elif kind == "archive":
        body = f'<h3>{_text(row["stream"])}</h3><p>{_text(_label(row["change"]))}</p>'
        body += _list([("Earlier rows", row["before_count"]), ("Later rows", row["after_count"])])
    elif kind == "exception":
        source_kind = "Position" if row["stream"] == "inventory_locations" else "Source"
        body = (f'<h3>{_text(_label(row["reason"]))}</h3>'
                f'<p>{_text(_label(side))} capture · {_text(_label(row["stream"]))} · '
                f'{source_kind} {_text(row["source"][:8])}</p>')
    elif kind == "line" and "shipment_link" in row:
        body = _reviewed_shipment(row, refs)
    else:
        refs.extend([("Order", row["order"]), ("Lot", row["lot"])])
        order = f'Order {_text(row["order"][:8])}' if row["order"] else "Unknown order"
        lot = f'Lot {_text(row["lot"][:8])}' if row["lot"] else "Unknown lot"
        body = (f'<h3>{_text(_label(side))} capture · {order} · {lot}</h3>'
                f'<p>{_text(" · ".join(map(_label, row["reasons"])))}</p>')
        body += _list([(_label(k), row[k]) for k in ("ordered", "reserved", "picked", "uncovered", "line_total")])
        body += '<p class="muted">Currency unverified.</p>'
    return "<article>" + body + _references(f"References for case {number}", refs) + "</article>"


def review_sheet(earlier, later, **options):
    """Only render reconstructed cases. No saved worksheet can authorize a decision."""
    register = review_register(earlier, later, **options)
    cases = register["cases"]
    count = len(cases)
    nav, sections = [], []
    for kind, title in _GROUPS:
        members = [(n, r) for n, r in enumerate(cases, 1) if r["kind"] == kind]
        noun = title.removesuffix("s") if len(members) == 1 else title
        if kind == "presence" and len(members) == 1:
            noun = "Record in one capture"
        label = f"<strong>{len(members)}</strong>{noun}"
        if members:
            nav.append(f'<a href="#{kind}">{label}</a>')
            rows = "".join(_case(r, n) for n, r in members)
            sections.append(f'<section id="{kind}"><h2>{title}</h2><div class="panel">{rows}</div></section>')
        elif kind == "archive" and register["archive_tables_checked"] is None:
            nav.append('<span class="muted">Archive not checked</span>')
        else:
            nav.append(f'<span class="muted">{label}</span>')

    scope = register["scope"]
    hashes = [(label, scope[key][i]) for key, name in (("inputs", "capture"), ("plans", "plan"))
              for i, label in enumerate(("Earlier " + name, "Later " + name))]
    hashes.extend([("Comparison", scope["comparison_sha256"]), ("Report", scope["report_sha256"])])
    checks = "".join(f"<li>{_text(_label(k))}</li>" for k in register["outstanding_evidence"])
    review = register["comparison_review"]
    flags = _list([(_label(k), v) for k, v in sorted(review.items())]) if review else "<p>No comparison flags.</p>"
    pending = "1 pending case" if count == 1 else f"{count} pending cases"
    guidance = ("Several cases can describe the same pieces. Check each bin separately." if count
                else "Review the comparison and outstanding evidence before any decision.")
    recount = ('<p class="muted">Compare the earlier count with the later count plus newly packed pieces. '
               'Recount any disputed locations before moving stock.</p>') if any(
                   register["counts"][kind] for kind in ("lot", "placement")) else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Discrepancy review · BrickVault</title><style>{_STYLE}</style></head>
<body><header><div class="wrap"><strong class="brand">BrickVault</strong> Migration rehearsal
<span class="private">Private · Offline</span></div></header><main>
<div class="title"><h1>Discrepancy review</h1><span class="hold">Cutover on hold</span></div>
<p><strong>{pending}.</strong> {guidance}</p>
<nav aria-label="Case groups">{"".join(nav)}</nav>
{recount}
{"".join(sections)}
{packing_summary(register)}
<section><h2>Comparison flags</h2><div class="panel pad">{flags}
<p>These counts can overlap the cases above. Check the complete comparison for other changes.</p>
{_references("Evidence fingerprints (SHA-256)", hashes)}</div></section>
<section><h2>Evidence still needed</h2><div class="panel pad">
<p>Record decisions separately. This sheet cannot open stock, replay requests or publish listings.</p>
<ul class="checks">{checks}</ul></div></section></main></body></html>
""".encode("utf-8")
