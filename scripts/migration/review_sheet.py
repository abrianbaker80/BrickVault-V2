"""Printable offline view of a freshly verified discrepancy register."""

from html import escape

from review_register import review_register


_GROUPS = (("placement", "Bin differences"), ("lot", "Lot differences"), ("exception", "Exceptions"),
           ("line", "Affected order lines"), ("archive", "Archive changes"))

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
h1,h2,h3,p,dl,dd{margin:0}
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
details{margin-top:.65rem}
.refs div{display:grid;grid-template-columns:9rem 1fr;gap:.5rem;padding-top:.55rem}
.refs dd{font: .84rem/1.6 ui-monospace,Consolas,monospace}
.checks{padding:0 0 0 1.2rem;gap:.3rem 2rem;margin-bottom:0}
.checks li{flex:1 1 40%}
@media(max-width:38rem){
 .wrap{gap:.45rem}.private{width:100%;margin:0}.hold{margin-left:0}
 main{padding-top:1.3rem}nav>*{flex:1 1 45%;padding:.45rem}
 .facts{gap:.6rem 1rem}.facts div{min-width:4rem}.refs div{display:block}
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
 h2{break-after:avoid}.refs div{padding-top:.12rem}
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


def _case(row, number):
    kind, side = row["kind"], row["side"]
    refs = [("Case ID", row["case_id"]), ("Evidence index", row["index"])]
    if "source" in row:
        refs.append(("Source", row["source"]))
    if kind in ("placement", "lot"):
        body = _movement(row, refs)
    elif kind == "archive":
        body = f'<h3>{_text(row["stream"])}</h3><p>{_text(_label(row["change"]))}</p>'
        body += _list([("Earlier rows", row["before_count"]), ("Later rows", row["after_count"])])
    elif kind == "exception":
        source_kind = "Position" if row["stream"] == "inventory_locations" else "Source"
        body = (f'<h3>{_text(_label(row["reason"]))}</h3>'
                f'<p>{_text(_label(side))} capture · {_text(_label(row["stream"]))} · '
                f'{source_kind} {_text(row["source"][:8])}</p>')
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
<section><h2>Comparison flags</h2><div class="panel pad">{flags}
<p>These counts can overlap the cases above. Check the complete comparison for other changes.</p>
{_references("Evidence fingerprints (SHA-256)", hashes)}</div></section>
<section><h2>Evidence still needed</h2><div class="panel pad">
<p>Record decisions separately. This sheet cannot open stock, replay requests or publish listings.</p>
<ul class="checks">{checks}</ul></div></section></main></body></html>
""".encode("utf-8")
