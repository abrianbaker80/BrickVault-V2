"""Translate a verified offline snapshot into a balanced, nonposting V2 ledger."""

from collections import Counter
from decimal import Decimal, localcontext

from basis import opening_basis
from obligations import opening_obligations
from snapshot import digest, encode, identity, rehearse
from values import require

TABLES = ("runs", "sources", "lots", "positions", "orders", "lines", "claims", "seals")


def _source_rows(logical):
    records = {}
    groups = [logical["catalog"], logical["effects"]["rows"], logical["pricing"]["rows"],
              logical["prior_work"]["rows"]]
    groups.extend(logical["stock"][name] for name in ("locations", "lots", "placements", "build_holds"))
    groups.extend(logical["custody"][name] for name in ("orders", "lines", "allocations", "shortages", "figures"))
    for group in groups:
        for row in group:
            require(row["source"] not in records)
            records[row["source"]] = row
    result = []
    for key in logical["crosswalk"]:
        fact = records.pop(key["source"])
        disposition = fact["disposition"] if "stream" in fact and "disposition" in fact else "recorded"
        result.append(dict(source=key["source"], stream=key["stream"], original_key=str(key["key"]),
                           disposition=disposition, fact=fact))
    require(not records)
    return result


def _verify_splits(logical, tables):
    # Compare every split against the raw staged placement and unit price.
    # An inconsistent overplacement must not silently choose a bin to reduce.
    lots = {row["source"]: row for row in logical["stock"]["lots"]}
    places = {row["source"]: row for row in logical["stock"]["placements"]}
    expected = {}
    for key, place in places.items():
        if place["quantity"] and lots[place["lot"]]["placed_units"] <= lots[place["lot"]]["quantity"]:
            expected[key] = place
    balances = Counter()
    with localcontext() as context:
        context.prec = 64
        for position in tables["positions"]:
            lot = lots[position["lot"]]
            count = position["quantity"]
            require(count > 0)
            balances[lot["source"]] += count
            if position["placement"] is not None:
                origin = expected.pop(position["placement"])
                require((origin["lot"], origin["location"], origin["quantity"]) ==
                        (position["lot"], position["location_id"], count))
            for field, key in (("cost_per_unit", "extended_cost"), ("price_paid", "paid_value")):
                unit = lot["money"][field]
                value = position[key]
                require((unit is None) == (value is None))
                if unit is not None:
                    require(Decimal(unit) * count == Decimal(value))
    require(not expected)
    require(all(balances[key] == row["quantity"] for key, row in lots.items()))


def _check_postings(logical, tables):
    # Re-derive the typed fields from staged evidence, independently of the
    # translators. Correct totals alone cannot detect a claim moved to another bin.
    stock, custody = logical["stock"], logical["custody"]

    def compare(group, original, identity_key, expected):
        actual = {r[identity_key]: r for r in tables[group]}
        require(len(actual) == len(tables[group]) == len(original))
        for source in original:
            row = actual[source["source"]]
            for key, value in expected(source).items():
                require(type(row[key]) is type(value) and row[key] == value)

    compare("lots", stock["lots"], "lot", lambda lot: dict(
        quantity=lot["quantity"], unit_cost=lot["money"]["cost_per_unit"],
        cost_basis=lot["money"]["cost_basis"], paid_unit=lot["money"]["price_paid"],
        paid_currency=lot["money"]["price_currency"]))
    compare("orders", custody["orders"], "order_id", lambda r: dict(
        order_total=r["total"], shipping=r["shipping"], disposition=r["disposition"]))
    with localcontext() as context:
        context.prec = 64
        compare("lines", custody["lines"], "line_id", lambda line: dict(
            order_id=line["order"], lot=line["lot"], ordered=line["quantity"], unit_price=line["unit_price"],
            line_total=format(Decimal(line["unit_price"]) * line["quantity"], ".4f")))
        for lot in tables["lots"]:
            for field, total, scale in (("unit_cost", "extended_cost", 4), ("paid_unit", "paid_value", 2)):
                expected = None if lot[field] is None else format(
                    Decimal(lot[field]) * lot["quantity"], f".{scale}f")
                require(lot[total] == expected)

    claims = [h for h in stock["build_holds"] if h["active"]]
    claims.extend(a for a in custody["allocations"] if a["released"] is None and a["consumed"] is None)
    compare("claims", claims, "claim_id", lambda r: dict(
        placement=r["placement"], line_id=r.get("line"), picked=r.get("picked", 0),
        quantity=r["reserved"] if "line" in r else r["quantity"]))


def _translate(report):
    logical, evidence = report["logical"], report["evidence"]
    identify = identity(evidence["installation"])
    run = identify("opening_run", evidence["snapshot"])
    tables = {name: [] for name in TABLES}
    tables["sources"] = _source_rows(logical)
    by_position = {r["source"]: r["location"] for r in logical["stock"]["placements"]}
    for layer in opening_basis(logical):
        require(layer.pop("cost_currency") is None)
        for split in layer.pop("splits"):
            place = split["placement"]
            tables["positions"].append(dict(
                position_id=identify("opening_position", layer["lot"], place), lot=layer["lot"],
                location_id=by_position[place] if place else None, **split,
            ))
        tables["lots"].append(layer)
    _verify_splits(logical, tables)
    for hold in logical["stock"]["build_holds"]:
        if hold["active"]:
            tables["claims"].append(dict(claim_id=hold["source"], placement=hold["placement"], line_id=None,
                                         quantity=hold["quantity"], picked=0))
    for order in logical["custody"]["orders"]:
        require(order["currency"] is None)
        tables["orders"].append(dict(order_id=order["source"], disposition=order["disposition"],
                                     order_total=order["total"], shipping=order["shipping"]))
    issues = list(logical["exceptions"])
    for line in opening_obligations(logical):
        require(line["currency"] is None)
        for item in line["allocations"]:
            if item["reserved"]:
                tables["claims"].append(dict(claim_id=item["allocation_id"], placement=item["placement"],
                                             line_id=line["line_id"], quantity=item["reserved"], picked=item["picked"]))
        tables["lines"].append({key: line[key] for key in (
            "line_id", "order_id", "lot", "ordered", "reserved", "picked", "uncovered", "bridge",
            "historical", "unit_price", "line_total", "reasons",
        )})
    _check_postings(logical, tables)
    header = dict(installation=evidence["installation"], snapshot=evidence["snapshot"],
                  input_sha256=report["input_sha256"], logical_sha256=report["logical_sha256"],
                  evidence=dict(evidence, probe=report.get("probe")), publish_allowed=False,
                  fenced_lines=sum(bool(row["reasons"]) for row in tables["lines"]),
                  controls=logical["controls"], exceptions=sorted(issues, key=encode))
    tables["runs"].append(header)
    tables["seals"].append(dict(source_count=len(tables["sources"])))
    for rows in tables.values():
        for row in rows:
            row["run_id"] = run
        rows.sort(key=encode)
    header["plan_sha256"] = digest(tables)
    return tables


def opening_plan(data, **options):
    # Accept original bytes only. Never load a caller-supplied stage report.
    report = rehearse(data, **options)
    plan = _translate(report)
    require(plan == _translate(report))
    return plan


def receipt(tables):
    """Compact operator evidence. No customer details or source row dumps."""
    header, = tables["runs"]
    return dict(run_id=header["run_id"], plan_sha256=header["plan_sha256"],
                logical_sha256=header["logical_sha256"], controls=header["controls"]["stock"],
                rows={name: len(rows) for name, rows in tables.items()},
                exception_counts=dict(Counter(item["reason"] for item in header["exceptions"])),
                fenced_lines=sum(bool(r["reasons"]) for r in tables["lines"]),
                custody={key: sum(row[key] for row in tables["lines"]) for key in
                         ("ordered", "reserved", "picked", "uncovered", "bridge", "historical")},
                publish_allowed=False, promotion_allowed=False)
