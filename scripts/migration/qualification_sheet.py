"""Render the checked M8 evidence offline with no links to services or actions."""

from collections import Counter, defaultdict, deque
from html import escape

from qualification import check_packet
from review_sheet import _case, _label, _references, _STYLE, packing_summary
from snapshot import encode
from values import require


_REASONS = {
    "cached_quantity_difference": "Cached quantity differs from inventory",
    "missing_cached_binding_positive": "Stocked lot missing from cache",
    "missing_cached_binding_zero": "Empty lot missing from cache",
    "unmatched_price_recommendation": "Price suggestion without a matching item",
    "missing_wire_intent": "Missing record of intended send",
}


def _table(headers, rows, *, anchors=None):
    labels = "".join(f'<th scope="col">{escape(label)}</th>' for label in headers)
    body = []
    for i, (label, *fields) in enumerate(rows):
        heading = escape(label)
        if anchors is not None:
            heading = f'<a href="#{anchors[i]}">{heading}</a>'
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in fields)
        body.append(f'<tr><th scope="row">{heading}</th>{cells}</tr>')
    return f"<table><thead><tr>{labels}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _ledger(result):
    columns = []
    for name in ("earlier", "later"):
        book = result["ledgers"][name]
        operations = result["operations"][name]
        totals, custody = book["controls"], book["custody"]
        declared = book.get("opening_cost")
        columns.append([
            result["reconciliation"][name]["captured_at"],
            book["rows"]["positions"], totals["recorded_units"], totals["active_build_units"],
            custody["reserved"], custody["picked"], book["fenced_lines"],
            len(operations), sum(r["disposition"] == "fenced" for r in operations),
            "No declaration" if not declared else "USD " + declared["controls"]["declared_amount"],
        ])
    labels = ("Captured", "Stock positions", "Recorded pieces", "Held for builds", "Reserved for buyers",
              "Picked within reservations", "Order lines for review", "Operations checked",
              "Operations on hold", "Declared cost")
    return _table(("Control", "Earlier", "Later"), zip(labels, *columns, strict=True))


def _pairs(cases):
    """Pair register entries before attaching decisions. The source values may differ."""
    def key(case):
        return encode({k: v for k, v in case.items() if k not in ("side", "index", "case_id")})

    # Preserve each occurrence of a repeated entry on either side.
    later = defaultdict(deque)
    for n, case in enumerate(cases, 1):
        if case["side"] == "later":
            later[key(case)].append(n)
    pairs = {}
    for n, case in enumerate(cases, 1):
        if case["side"] == "earlier" and (matches := later.get(key(case))):
            pairs[n] = matches.popleft()
    return pairs


def _entry(number, case, decision):
    status = decision["status"]
    style = "badge attention" if status in ("expired", "pending") else "badge"
    badge = f'<div class="{style}">Case {number} · {escape(_label(status))}</div>'
    note = ""
    history = decision["history"]
    if history:
        latest = history[-1]
        follow = latest["follow_up"]
        note = (f'<p>{escape(latest["reason"])}</p>'
                f'<p>Follow up by {escape(follow["due_at"])} · {escape(follow["responsible"])} · '
                f'{escape(follow["action"])}</p>'
                f'<p>Recheck by {escape(latest["containment"]["recheck_at"])}</p>')
        refs = []
        for record in history:
            refs.append((_label(record["status"]), record["decided_at"]))
            refs.extend((item["reference"], item["sha256"]) for item in record["evidence"])
            refs.append(("Decision SHA-256", record["record_sha256"]))
        note += _references(f"Decision evidence for case {number}", refs)
    body = _case(case, number).removeprefix("<article>").removesuffix("</article>")
    return f'<article id="case-{number}" tabindex="-1">{badge}{body}{note}</article>'


def _decisions(result):
    cases = result["register"]["cases"]
    decisions = result["decisions"]["cases"]
    pairs = _pairs(cases)
    partners = set(pairs.values())
    groups = defaultdict(list)
    cards, statuses, sides = {}, {}, {}
    for n, (case, decision) in enumerate(zip(cases, decisions, strict=True), 1):
        require(case["case_id"] == decision["case_id"])
        statuses[n] = decision["status"]
        sides[n] = case["side"]
        cards[n] = _entry(n, case, decision)
        if n not in partners:
            kind = case["kind"]
            reason = case["reason"] if kind == "exception" else None
            groups[kind, reason].append((n, pairs[n]) if n in pairs else (n,))
    require(Counter(statuses.values()) == Counter(result["summary"]["decision_counts"]))
    if not groups:
        return "<p>No cases in these captures. The remaining checks still apply.</p>"

    def priority(block):
        return min(0 if statuses[n] == "expired" else 1 if statuses[n] == "pending" else 2 for n in block)

    rows, anchors, sections = [], [], []
    for (kind, reason), blocks in groups.items():
        members = [n for block in blocks for n in block]
        counts = Counter(statuses[n] for n in members)
        captures = Counter(sides[n] for n in members)
        total, expired = len(members), counts["expired"]
        opened = counts["pending"] + expired
        label = _label(kind) if reason is None else _REASONS.get(reason, _label(reason))
        code = f' · <code>{escape(reason)}</code>' if reason is not None else ""
        anchor = f"group-{min(members)}"
        anchors.append(anchor)
        earlier, later = captures["earlier"], captures["later"]
        rows.append((label, earlier if earlier or later else "—", later if earlier or later else "—",
                     f"{opened:,} of {total:,}", f"{expired:,}"))
        content = []
        for block in sorted(blocks, key=priority):
            body = "".join(cards[n] for n in block)
            if len(block) == 2:
                body = ('<div class="repeat"><p class="same">Matching review entries</p>'
                        f'<div class="twins">{body}</div></div>')
            content.append(body)
        sections.append(f'<section id="{anchor}" class="cases"><div class="caption">'
                        f'<h2>{escape(label)} · {total:,}</h2><a href="#issues">Case index</a></div>'
                        f'<p>{opened:,} open · {expired:,} expired{code}</p>'
                        f'<div class="panel">{"".join(content)}</div></section>')

    pairs_count = len(pairs)
    index = _table(("Review group", "Earlier", "Later", "Open", "Expired"), rows, anchors=anchors)
    return (f"<p>{pairs_count:,} earlier {'entry matches' if pairs_count == 1 else 'entries match'} "
            "a later review entry. Each keeps its own case number and decision.</p>"
            "<p>A repeated exception identifies the same source and reason. The underlying values can differ. "
            "Check both captures independently.</p>"
            "<p>Open includes pending and expired cases. Each group starts with expired cases, then pending ones. "
            "Matching entries stay together.</p>"
            f'<div class="panel pad case-index">{index}</div>' + "".join(sections))


def _set_coverage(controls):
    if "set_units_matched" not in controls:
        return "<p>This earlier report has no separate set inspections.</p>"
    matched, different, unknown = (controls["set_units_" + state] for state in ("matched", "different", "unknown"))
    if not (matched or different or unknown):
        return "<p>No sets counted.</p>"
    return (f"<h3>Contents of counted sets</h3><p>{matched:,} matched the record · "
            f"{different:,} differed · {unknown:,} unverified</p>"
            "<p>Box, instructions, condition and completeness are checked separately from quantity. "
            "A physical inspection cannot verify the listing a buyer sees.</p>")


def qualification_sheet(result, *, expected_sha256):
    """Render from the exact evidence pin retained outside the operator packet."""
    summary = check_packet(result, expected_sha256=expected_sha256)
    controls = summary["physical_controls"]
    counts = summary["decision_counts"]
    archive = summary["archive_tables_checked"]
    archive_note = ("Archived records need a new comparison. These captures predate the per-table evidence."
                    if archive is None else f"Archived records checked across {archive:,} tables.")
    ledger = _ledger(result)
    metrics = (("Recorded pieces", controls["recorded_units"]), ("Witnessed pieces", controls["witnessed_units"]),
               ("Unverified pieces", controls["unknown_units"]), ("Cases still open", counts["pending"] + counts["expired"]))
    cards = "".join(f'<div><dt>{name}</dt><dd>{value:,}</dd></div>' for name, value in metrics)
    checks = "".join(f'<li>{escape(_label(k))}</li>' for k in summary["outstanding_evidence"])
    statuses = " · ".join(f"{n:,} {k.replace('_', ' ')}" for k, n in counts.items())
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Migration review · BrickVault</title><style>{_STYLE}
.score{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(12rem,100%),1fr));gap:1rem;margin:1.4rem 0}}
.score div{{padding:1rem;background:#e0ede5;border-radius:8px}}
.score dd{{font-size:2rem;font-variant-numeric:tabular-nums;line-height:1.25}}
.score div:last-child{{background:#fbe8d4;color:#743914}}
.case-index th:first-child{{width:42%}}.case-index td,.case-index thead th:not(:first-child){{text-align:right}}
.cases .caption a{{margin-left:auto}}.cases:target h2{{text-decoration:underline;text-underline-offset:.25rem}}
.cases article{{scroll-margin-top:1rem}}.cases article:target{{outline:3px solid #116793;outline-offset:-3px;background:#f1f8fb}}
.badge{{font-weight:600;color:#166049;margin-bottom:.4rem}}.attention{{color:#854116}}
.repeat+*,article+.repeat{{border-top:1px solid #d5ded9}}.twins{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}}
.same{{margin:0;padding:.55rem 1.3rem;font-size:.9rem;background:#e7f1eb;color:#285240;font-weight:600}}
.twins article+article{{border-top:0;border-left:1px solid #d5ded9}}
.twins .refs div{{display:block}}.cases .panel{{overflow-wrap:anywhere}}
li{{margin-block:.3rem}}.steps{{columns:2}}.steps li{{break-inside:avoid}}
@media screen and (max-width:48rem){{.twins{{grid-template-columns:1fr}}.twins article+article{{border-left:0;border-top:1px solid #d5ded9}}}}
@media(max-width:38rem){{.steps{{columns:1}}.score{{grid-template-columns:1fr 1fr;gap:.55rem}}
.score div{{padding:.7rem}}.score dd{{font-size:1.5rem}}td,th{{font-size:.87rem}}
.case-index{{padding:.5rem}}.case-index th:first-child{{width:32%}}
.case-index td,.case-index th{{font-size:.8rem;padding:.45rem .1rem}}}}
@media print{{.cases .caption a{{display:none}}.repeat{{break-inside:avoid}}.same{{break-after:avoid}}}}
</style></head><body>
<header><div class="wrap"><strong class="brand">BrickVault</strong> Migration rehearsal
<span class="private">Private · Offline</span></div></header>
<main><div class="title"><h1>Migration review</h1><span class="hold">Cutover on hold</span></div>
<p class="muted">Evidence through {escape(summary['as_of'])} · Release {escape(summary['release'][:12])}</p>
<dl class="score">{cards}</dl>
<nav aria-label="Review sections"><a href="#records">Imports</a><a href="#counts">Bin counts</a>
<a href="#issues">Cases</a><a href="#checks">Remaining checks</a></nav>
<section id="records"><h2>Two separate imports</h2>
<p>Each capture matched across two disposable databases and a retry. {archive_note}</p>
<div class="panel pad">{ledger}</div></section>
{packing_summary(result["register"])}
<section id="counts"><h2>Physical counts</h2>
<p>{controls['counted_positions']:,} of {controls['positions']:,} positions have a count.
Keep unwitnessed stock separate. A zero requires someone to check the bin.</p>
<p>{controls['shortage_units']:,} pieces short · {controls['excess_units']:,} extra ·
{controls['uncompared_units']:,} counted pieces awaiting custody review</p>
{_set_coverage(controls)}</section>
<section id="issues"><h2>Review cases</h2><p>{escape(statuses)}</p>
<p>Several cases can involve the same stock. Check the references before acting.</p>
{_decisions(result)}</section>
<section id="checks"><h2>Checks before a cutover decision</h2>
<p>Confirm these independently. This report cannot publish listings, move stock or approve a cutover.</p>
<ul class="steps">{checks}</ul>
<details><summary>Evidence fingerprint</summary><code>{expected_sha256}</code></details>
</section></main></body></html>"""
