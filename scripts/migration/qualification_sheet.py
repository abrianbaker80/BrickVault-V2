"""Render the checked M8 evidence offline with no links to services or actions."""

from collections import Counter
from html import escape

from snapshot import digest

from qualification import check_packet
from review_sheet import _case, _label, _STYLE
from values import require


def _table(headers, rows):
    labels = "".join(f'<th scope="col">{escape(label)}</th>' for label in headers)
    body = []
    for label, *fields in rows:
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in fields)
        body.append(f'<tr><th scope="row">{escape(label)}</th>{cells}</tr>')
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


def _patterns(cases):
    # Compare the evidence independently of display order and annotation.
    # A repeated issue still needs both original references and decisions.
    repeated = {"earlier": Counter(), "later": Counter()}
    reasons = Counter()
    for case in cases:
        if case["side"] in repeated:
            fields = {k: v for k, v in case.items() if k not in ("side", "index", "case_id")}
            repeated[case["side"]][digest(fields)] += 1
        if case["kind"] == "exception" and case["side"] == "later":
            reasons[case["reason"]] += 1
    pairs = sum((repeated["earlier"] & repeated["later"]).values())
    rows = [(_label(reason), count) for reason, count in sorted(reasons.items(), key=lambda x: (-x[1], x[0]))]
    table = _table(("Exception in later capture", "Records"), rows) if rows else ""
    return (f"<p>{pairs:,} earlier {'entry has' if pairs == 1 else 'entries have'} identical review details in the later capture. "
            "Each entry keeps its own reference and decision.</p>"
            + (f'<div class="panel pad">{table}</div>' if rows else ""))


def _decisions(result):
    groups = {}
    for n, (case, decision) in enumerate(zip(result["register"]["cases"], result["decisions"]["cases"],
                                              strict=True), 1):
        require(case["case_id"] == decision["case_id"])
        status = decision["status"]
        latest = decision["history"][-1] if decision["history"] else None
        note = ""
        if latest:
            note = (f'<p>{escape(latest["reason"])}</p>'
                    f'<p>Follow up by {escape(latest["follow_up"]["due_at"])} · '
                    f'{escape(latest["follow_up"]["action"])}</p>')
        title = escape(_label(status))
        badge = f'<div class="badge">Case {n} · {title}</div>{note}'
        groups.setdefault(case["kind"], []).append(_case(case, n).replace("<article>", "<article>" + badge, 1))
    return "".join(f'<details class="cases"><summary>{escape(_label(k))} · {len(rows):,}</summary>'
                   f'<div class="panel">{"".join(rows)}</div></details>' for k, rows in groups.items())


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
.cases{{padding-top:1rem}}.badge{{font-weight:600;color:#854116;margin-bottom:.4rem}}
li{{margin-block:.3rem}}.steps{{columns:2}}.steps li{{break-inside:avoid}}
@media(max-width:38rem){{.steps{{columns:1}}.score{{grid-template-columns:1fr 1fr;gap:.55rem}}
.score div{{padding:.7rem}}.score dd{{font-size:1.5rem}}td,th{{font-size:.87rem}}}}
</style></head><body>
<header><div class="wrap"><strong class="brand">BrickVault</strong> Migration rehearsal
<span class="private">Private · Offline</span></div></header>
<main><div class="title"><h1>Migration review</h1><span class="hold">Cutover on hold</span></div>
<p class="muted">Evidence through {escape(summary['as_of'])} · Release {summary['release'][:12]}</p>
<dl class="score">{cards}</dl>
<nav aria-label="Review sections"><a href="#records">Imports</a><a href="#counts">Bin counts</a>
<a href="#issues">Cases</a><a href="#checks">Remaining checks</a></nav>
<section id="records"><h2>Two separate imports</h2>
<p>Each capture matched across two disposable databases and a retry. {archive_note}</p>
<div class="panel pad">{ledger}</div></section>
<section id="counts"><h2>Physical counts</h2>
<p>{controls['counted_positions']:,} of {controls['positions']:,} positions have a count.
Keep unwitnessed stock separate. A zero requires someone to check the bin.</p>
<p>{controls['shortage_units']:,} pieces short · {controls['excess_units']:,} extra ·
{controls['uncompared_units']:,} counted pieces awaiting custody review</p></section>
<section id="issues"><h2>Review cases</h2><p>{escape(statuses)}</p>
<p>Several cases can involve the same stock. Check the references before acting.</p>
{_patterns(result["register"]["cases"])}
{_decisions(result)}</section>
<section id="checks"><h2>Checks before a cutover decision</h2>
<p>Confirm these independently. This report cannot publish listings, move stock or approve a cutover.</p>
<ul class="steps">{checks}</ul>
<details><summary>Evidence fingerprint</summary><code>{expected_sha256}</code></details>
</section></main></body></html>"""
