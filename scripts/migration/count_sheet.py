"""Printable blind counts for the private physical worksheet, with no external dependencies."""

from html import escape
from itertools import groupby
import re

from values import require, uuid_string


_BLANK = {"counted_units", "evidence_id", "witness_id", "observed_at"}
_FIELDS = _BLANK | {"release", "plan_sha256", "position_id", "lot", "location_id", "bin_code", "identity"}
_IDENTITY = {"item_type", "item_no", "condition", "color", "color_state", "color_name", "inventory_key",
             "set_subcondition", "has_box", "has_instructions", "bl_inventory_id"}
_LABELS = {"PART": "Part", "MINIFIG": "Minifigure", "SET": "Set", "BOOK": "Book", "GEAR": "Gear",
           "CATALOG": "Catalog", "INSTRUCTION": "Instructions", "UNSORTED_LOT": "Unsorted lot",
           "ORIGINAL_BOX": "Original box"}
_SETS = {"C": "Complete", "B": "Incomplete", "S": "Set code S", None: "Completeness unknown"}


def _text(value, limit):
    require(type(value) is str and value.strip() and value.isprintable() and len(value) <= limit)


def _check_identity(item):
    require(type(item) is dict and item.keys() == _IDENTITY)
    kind = item["item_type"]
    require(type(kind) is str and kind in _LABELS)
    _text(item["item_no"], 50)
    require(item["condition"] in ("N", "U", "C", "I", "B", "S"))
    for value in (item["inventory_key"], item["bl_inventory_id"]):
        if value is not None:
            require(type(value) is str and re.fullmatch("[1-9][0-9]{0,18}", value))
    require(item["inventory_key"] is not None)
    if item["color"] is not None:
        require(kind == "PART" and uuid_string(item["color"]) and item["color_state"] == "local")
        if item["color_name"] is not None:
            _text(item["color_name"], 100)
    else:
        require(item["color_name"] is None and item["color_state"] == ("unknown" if kind == "PART" else "inapplicable"))
    if kind == "SET":
        require(item["set_subcondition"] in ("C", "B", "S", None))
        require(type(item["has_box"]) is bool and type(item["has_instructions"]) is bool)
    else:
        require(all(item[key] is None for key in ("set_subcondition", "has_box", "has_instructions")))


def _ordered(worksheet, release, plan_sha256):
    require(type(worksheet) is list)
    require(type(release) is str and re.fullmatch("[0-9a-f]{40}", release) and release != "0" * 40)
    require(type(plan_sha256) is str and re.fullmatch("[0-9a-f]{64}", plan_sha256))
    positions, placements = set(), set()
    bins, codes, lots, inventory = {}, {}, {}, {}
    for row in worksheet:
        require(type(row) is dict and row.keys() == _FIELDS and all(row[key] is None for key in _BLANK))
        require(row["release"] == release and row["plan_sha256"] == plan_sha256)
        position = uuid_string(row["position_id"])
        lot, location = uuid_string(row["lot"]), uuid_string(row["location_id"])
        require(position not in positions and (lot, location) not in placements)
        positions.add(position)
        placements.add((lot, location))
        code, item = row["bin_code"], row["identity"]
        _text(code, 20)
        _check_identity(item)
        require(bins.setdefault(location, code) == code and codes.setdefault(code.casefold(), location) == location)
        require(lots.setdefault(lot, item) == item and inventory.setdefault(item["inventory_key"], lot) == lot)
    return sorted(worksheet, key=lambda row: (row["bin_code"], row["lot"], row["position_id"]))


_STYLE = """
*{box-sizing:border-box}
body{margin:0;color:#193830;background:#f5f6f2;font:16px/1.4 "Segoe UI",system-ui,sans-serif;overflow-wrap:anywhere}
header{background:#173a33;color:white}
.wrap,main{width:min(94%,71rem);margin:auto}
.wrap,.title{display:flex;align-items:center;gap:.6rem 1rem;flex-wrap:wrap}
.wrap{padding:1rem 0}
.brand{font-size:1.15rem;letter-spacing:-.035em}
.brand:before{content:"";display:inline-block;width:8px;height:8px;background:#ffc454;
 box-shadow:10px 0 #ffc454,0 10px #ffc454,10px 10px #ffc454;margin:0 1.25rem 9px 0;border-radius:2px}
.private{margin-left:auto;color:#c7e4dc}
main{padding:1.7rem 0 3rem}
h1{margin:0;font-size:clamp(1.6rem,4vw,2.35rem);line-height:1.15;letter-spacing:-.04em}
.hold{background:#ffedbe;color:#754600;font-size:.9rem;border-radius:5px;padding:.27rem .68rem;font-weight:650}
p{margin:.65rem 0 0}
dl{margin:1rem 0 1.35rem;display:grid;grid-template-columns:auto 1fr;gap:.2rem 1rem}
dt{font-weight:650}dd{margin:0}
code{font: .84rem/1.4 ui-monospace,Consolas,monospace;letter-spacing:-.02em}
dd,small,.ref{color:#48605a}
table{width:100%;table-layout:fixed;border-collapse:collapse;background:white;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:.6rem .7rem;vertical-align:middle;border-bottom:1px solid #d5ded9}
thead th{font-size:.9rem;background:#e3efea}
.bin{width:16%}.item{width:34%}.count{width:10%}.date{width:29%}.initials{width:11%}
tbody+tbody{border-top:2px solid #81a89c}
tbody th{color:#145949;font-size:1.07rem}
small,.ref{display:block;font-weight:400;font-size:.88rem}
.inspection{display:grid;grid-template-columns:1fr 1fr;gap:.35rem .8rem;margin:.6rem 0 .25rem}
.inspection span{font-size:.85rem;color:#36534b;border-bottom:1px solid #81968f;padding-bottom:1.5rem}
.line{display:block;height:1.8rem;border-bottom:1px solid #81968f}
.mobile,.repeat{display:none}
.sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media screen and (max-width:54rem){
 main{padding-top:1rem}
 dl{grid-template-columns:1fr;gap:0}dd+dt{margin-top:.4rem}
 colgroup{display:none}
 thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
 table,tbody{display:block}
 tbody tr{display:grid;grid-template-columns:1fr 1.45fr 1fr;gap:.5rem 1rem;padding:.85rem;border-bottom:1px solid #d5ded9}
 th,td{border:0;padding:0;min-width:0}
 tbody th,tbody td:first-of-type{grid-column:1/-1}
 tbody th{display:flex;align-items:baseline;gap:.35rem .7rem;flex-wrap:wrap}
 .mobile{display:block;font-size:.85rem;color:#48605a}.line{height:1.25rem}
}
@page{margin:12mm}
@media print{
 body{color:black;background:white;font:10pt/1.25 Arial,sans-serif}
 main{width:100%;padding:0}
 header{display:none}.hold{color:black;background:none;border:1px solid #777;font-size:9pt}
 h1{font-size:16pt}p{margin:.2rem 0}
 dl{margin:.35rem 0 .6rem;gap:.05rem .6rem}
 thead{display:table-header-group}
 .repeat{display:table-row}
 thead th,.repeat td{background:none;font-size:9pt;border-bottom:1pt solid #333}
 .repeat td{font-size:8pt;text-align:right;border:0;padding-bottom:1mm}
 th,td{padding:1.6mm 1.2mm;border-color:#999}
 tr{break-inside:avoid;page-break-inside:avoid}
 tbody+tbody{border-color:#333}
 tbody th{font-size:11pt}
 dd,tbody th,small,.ref{color:black}
 small,.ref{font-size:9pt}
 .inspection{gap:1.5mm 3mm;margin:2mm 0 0}
 .inspection span{font-size:9pt;color:black;padding-bottom:6mm}
 code{font-size:8pt}
 .line{height:7mm;border-color:#555}
 td:nth-child(4) .line{height:14mm;background:none;border-top:0}
 td:nth-child(4) .line:before{content:"";display:block;height:7mm;border-bottom:1px solid #999}
}
"""


def describe_item(item):
    kind, condition = item["item_type"], item["condition"]
    state = {"N": "New", "U": "Used"}.get(condition, f"Review condition {condition}")
    details = [state]
    if kind == "PART":
        details.append(item["color_name"] or "Color unknown")
    if kind == "SET":
        details.extend((_SETS[item["set_subcondition"]], "With box" if item["has_box"] else "No box",
                        "With instructions" if item["has_instructions"] else "No instructions"))
    return _LABELS[kind] + " " + item["item_no"], " · ".join(details)


def _bin(row, paths):
    code = escape(row["bin_code"])
    if paths is None:
        return code
    path, shared = paths[row["location_id"]]
    warning = "<small><strong>Similar paths. Check the code.</strong></small>" if shared else ""
    return f'{escape(" / ".join(path))}<small>Code {code}</small>{warning}'


def _row(row, paths):
    item = row["identity"]
    name, description = describe_item(item)
    inspection = ""
    if item["item_type"] == "SET":
        description = "Recorded · " + description
        inspection = ('<div class="inspection"><span>Condition</span><span>Completeness</span>'
                      '<span>Box present?</span><span>Instructions?</span></div>')
    listing = item["bl_inventory_id"]
    remote = f'<small>Listing {listing}</small>' if listing else ""
    spaces = "".join(f'<td role="cell"><span class="mobile" aria-hidden="true">{name}</span>'
                     '<span class="line"></span></td>' for name in ("Count", "Date, time, UTC offset", "Initials"))
    return f"""<tr role="row">
<th role="rowheader" scope="row">{_bin(row, paths)}<small>Lot {item['inventory_key']}</small>{remote}</th>
<td role="cell"><strong>{escape(name)}</strong> · {escape(description)}
<span class="ref">Position <code>{row['position_id']}</code></span>{inspection}</td>
{spaces}</tr>"""


def count_sheet(worksheet, *, release, plan_sha256):
    """Reproduce a code-only sheet from historical or fictional blank rows."""
    return _render(_ordered(worksheet, release, plan_sha256), release, plan_sha256, None)


def located_count_sheet(read, later, worksheet, *, release, plan_sha256):
    """Print private, verified location paths from the later immutable V4 restore."""
    from count_locations import verified_paths

    rows = _ordered(worksheet, release, plan_sha256)
    paths = verified_paths(read, later, rows, release, plan_sha256)
    rows.sort(key=lambda r: (paths[r["location_id"]][0], r["bin_code"]))
    return _render(rows, release, plan_sha256, paths)


def _render(rows, release, plan_sha256, paths):
    groups = []
    for code, members in groupby(rows, key=lambda row: row["bin_code"]):
        body = "".join(_row(row, paths) for row in members)
        groups.append(f'<tbody role="rowgroup" aria-label="Bin {escape(code)}">{body}</tbody>')
    style = _STYLE
    if paths is not None:
        style += ".bin{width:24%}.item{width:29%}.date{width:26%}"
    guidance = ""
    if any(row["identity"]["item_type"] == "SET" for row in rows):
        guidance = ("<p><strong>Inspect each set.</strong> Write what you see in the four spaces. "
                    "Mark uncertain details with a question mark. If sets differ within a lot, "
                    "record each group and its count separately with the bin and lot number.</p>")
    columns = "".join(f'<th role="columnheader" scope="col">{label}</th>' for label in
                      ("Bin and lot", "Item and position", "Count", "Date, time, UTC offset", "Initials"))
    table = f"""<table role="table"><caption class="sr">Physical count by bin and lot</caption>
<colgroup><col class="bin"><col class="item"><col class="count"><col class="date"><col class="initials"></colgroup>
<thead role="rowgroup"><tr class="repeat" aria-hidden="true"><td colspan="5">
BrickVault · Private · Cutover on hold · Release {release[:12]} · Plan {plan_sha256[:12]}</td></tr>
<tr role="row">{columns}</tr></thead>
{''.join(groups)}</table>""" if groups else "<p><strong>No positions are available to count.</strong> Review the opening records.</p>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bin counts · BrickVault</title><style>{style}</style></head>
<body><header><div class="wrap"><strong class="brand">BrickVault</strong> Migration rehearsal
<span class="private">Private · Offline</span></div></header><main>
<div class="title"><h1>Bin counts</h1><span class="hold">Cutover on hold</span></div>
<p>Count each lot in the bin shown. <strong>Write 0 if you found none.</strong> Leave unchecked rows blank.
Initial each count. Include the local date, time and UTC offset, for example 12/20/26 14:35 −06:00.</p>
<p>Record unexpected pieces separately. This sheet makes no stock changes.</p>{guidance}
<dl><dt>Release</dt><dd><code>{release}</code></dd>
<dt>Plan</dt><dd><code>{plan_sha256}</code></dd></dl>
{table}
</main></body></html>
"""
