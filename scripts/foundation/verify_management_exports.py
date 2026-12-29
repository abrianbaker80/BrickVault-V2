"""Download the signed-in CSVs and recompute their control totals from the detail records."""
import csv
from decimal import Decimal
from io import StringIO
from urllib.parse import urlencode
from uuid import uuid4

from verify_lot_ownership import signed_in
from verify_pooled_offers import record_examples

ADDITIVE = {
    "offers": ["backed_units","known_draft_value_minor","unverified_draft_units"],
    "offer-backing": ["backed_units"],
    "receipt-layers": ["unplaced_units","bin_units","buyer_custody_units","recovery_custody_units","net_shipped_units",
                       "net_lost_units","on_hand_units","remaining_item_basis_minor","remaining_landed_adjustment_minor",
                       "lost_landed_adjustment_minor","unallocated_transform_adjustment_minor","known_basis_units"],
    "positions": ["bin_units","offer_backed_units","build_hold_units","buyer_reserved_in_bins","quarantined_units",
                  "known_item_basis_minor","known_landed_adjustment_minor","known_basis_units"],
    "orders": ["known_merchandise","known_seller_revenue","known_discount","known_fees","known_postage","known_refund",
               "known_cost_of_goods","known_pass_through","known_contribution","realized_profit","shipped_units",
               "returned_units","known_basis_units"],
}


def download(client, scope, **dates):
    query = urlencode({"workspaceId":client.lineage, **dates})
    with client.client.open(client.s.origin + "/api/v1/financial-exports/" + scope + "?" + query, timeout=40) as res:
        assert res.status == 200 and res.headers.get_content_type() == "text/csv"
        assert res.headers.get_filename().startswith("brickvault-" + scope + "-")
        body = res.read().decode("utf-8")
    rows = list(csv.DictReader(StringIO(body, newline="")))
    assert rows and all(row["scope"] == scope and None not in row for row in rows)
    assert len({r["snapshot_utc"] for r in rows}) == 1 and rows[0]["snapshot_utc"].endswith("Z")
    assert all(row["currency_minor_digits"] == ("2" if row["currency"] in ("USD","CAD","EUR") else "0")
               for row in rows if row["currency"] in ("USD","CAD","EUR","JPY"))
    assert all(row["currency_minor_digits"] == "" for row in rows if not row["currency"])
    assert all(r["effective_from_utc"]==str(dates.get("from","")) and r["effective_through_utc"]==str(dates.get("through","")) for r in rows)
    details = [r for r in rows if r["row_type"]=="detail"]
    for currency in {r["currency"] for r in rows}:
        group = [r for r in details if r["currency"]==currency]
        known, = [r for r in rows if r["currency"]==currency and r["row_type"]=="known_total"]
        missing, = [r for r in rows if r["currency"]==currency and r["row_type"]=="missing_count"]
        assert int(known["row_count"]) == len(group)
        for field in ADDITIVE[scope]:
            values = [Decimal(r[field]) for r in group if r[field]!=""]
            assert int(missing[field]) == len(group)-len(values)
            if group and not values:
                assert known[field]==""
            else:
                assert Decimal(known[field])==sum(values)
    return details


def verify_order_export(client, from_date, through_date, report):
    rows = download(client, "orders", **{"from":str(from_date),"through":str(through_date)})
    totals = {(row["orderId"],row["currency"] or ""): row for row in report["orderTotals"]}
    assert len(rows)==len(totals)
    for row in rows:
        source = totals.pop((row["order_id"],row["currency"]))
        assert set(filter(None,row["missing_evidence"].split("|"))) == set(source["missing"])
        for field in ADDITIVE["orders"]:
            if field == "realized_profit":
                expected = source["knownContribution"] if not source["missing"] else None
            elif field in ("shipped_units","returned_units","known_basis_units"):
                expected = source[{"shipped_units":"shippedQuantity","returned_units":"returnedQuantity",
                                   "known_basis_units":"knownBasisQuantity"}[field]]
            else:
                words=field.split("_")
                expected=source[words[0]+"".join(word.title() for word in words[1:])]
            if expected is None:
                assert row[field]=="", (field, row["order_id"])
            else:
                assert Decimal(row[field])==Decimal(str(expected)), (field,row["order_id"])


def verify_receipt_export(client, report):
    fields = {
        "original_item_basis_minor": "originalItemCost",
        "remaining_item_basis_minor": "remainingItemCost",
        "remaining_landed_adjustment_minor": "remainingLandedAdjustment",
        "lost_landed_adjustment_minor": "knownLostAdjustment",
        "unallocated_transform_adjustment_minor": "unallocatedTransformAdjustment",
    }
    receipts = {item["deliveryId"]: item for item in report["inventory"]}
    rows = download(client, "receipt-layers")
    assert len(rows) == len(receipts)
    for row in rows:
        item = receipts.pop(row["delivery_id"])
        assert row["currency"] == item["currency"] and row["purchase_id"] == item["purchaseId"]
        assert int(row["on_hand_units"]) == item["openQuantity"]
        assert (row["landed_coverage_complete"] == "true") == item["landedCoverageComplete"]
        factor = 10 ** int(row["currency_minor_digits"])
        for column, prop in fields.items():
            if item[prop] is None:
                assert row[column] == "", (prop, row["delivery_id"])
            else:
                assert Decimal(row[column]) == Decimal(str(item[prop])) * factor, (prop, row["delivery_id"])


def qualify_exports(instance,browser,run_tests):
    client = signed_in(browser,instance)
    command, receipt, loose, loose_offer = record_examples(client,signed_in(browser,instance))
    for scope in ("offers","offer-backing","receipt-layers","positions"):
        client.call("financial-exports/"+scope+"?workspaceId="+str(uuid4()),expected=409)
    browser(instance).call("financial-exports/offers?workspaceId="+client.lineage,expected=401)
    client.call("financial-exports/orders?workspaceId="+client.lineage+"&from=2026-01-02&through=2026-01-01",expected=400)
    client.call("financial-exports/offers?workspaceId="+client.lineage+"&all=true",expected=400)
    offers = {r["offer_id"]:r for r in download(client,"offers")}
    sources = download(client,"offer-backing")
    positions = {r["position_id"]:r for r in download(client,"positions")}
    assert all(r["origin"] == "receipt" and r["opening_run_id"] == r["opening_inventory_id"] == ""
               for r in positions.values())
    layers = {r["delivery_id"]:r for r in download(client,"receipt-layers")}
    pooled = receipt["entityId"]
    assert set(offers)=={pooled,loose_offer}
    members = [r for r in sources if r["offer_id"]==pooled]
    assert {r["purchase_id"] for r in members} == {command["purchaseId"],command["additionalSources"][0]["purchaseId"]}
    assert int(offers[pooled]["backed_units"])==sum(int(r["backed_units"]) for r in members)==3
    assert offers[pooled]["known_draft_value_minor"]=="14700" and offers[pooled]["includes_box"]=="true"
    assert offers[loose_offer]["includes_box"]=="false"
    for row in sources:
        position=positions[row["position_id"]]
        layer=layers[row["delivery_id"]]
        assert position["purchase_id"]==row["purchase_id"]==layer["purchase_id"]
        assert position["location_code"]==row["location_code"]
    zero, = [r for r in layers.values() if r["purchase_id"]==loose]
    assert zero["remaining_item_basis_minor"]=="0"
    assert any(r["remaining_item_basis_minor"]=="" for r in layers.values())
    assert {r["currency"] for r in positions.values()}=={"EUR","USD"}
    assert sum(int(r["bin_units"]) for r in positions.values())==6
    assert sum(int(r["build_hold_units"]) for r in positions.values())==1
    for r in layers.values():
        assert int(r["on_hand_units"])==sum(int(r[k]) for k in ("bin_units","unplaced_units","recovery_custody_units","buyer_custody_units"))
    assert download(client,"orders",**{"from":"2026-01-01","through":"2026-12-31"})==[]
    # A later catalog edit cannot relabel an older receipt or republish newly restricted material.
    assert all(r["catalog_details_available"]=="true" and r["item_number"]=="LAB-TRAIN" for r in layers.values())
    client.call("catalog","POST",dict(commandId=str(uuid4()),id=command["catalogId"],expectedRevision=1,
                itemType="set",itemNumber="REVISED-TRAIN",variant="other",name="Revised training reference",
                colorId=None,colorState="not-applicable",condition="used",completeness="complete",
                source="Training review",license="restricted",mapping="confirmed"),expected=(200,201))
    for scope, count in (("offers",len(offers)),("offer-backing",len(sources)),("receipt-layers",len(layers)),("positions",len(positions))):
        rows=download(client,scope)
        assert len(rows)==count
        assert all(r["catalog_id"]==command["catalogId"] and r["catalog_revision"]=="1" and
                   r["catalog_details_available"]=="false" and r["item_number"]==r["variant"]=="" for r in rows)
    run_tests(instance,"management-exports")
    print("Dated scoped CSVs reconciled pooled offers, purchase layers, bins, unknown and zero amounts by currency.",flush=True)
