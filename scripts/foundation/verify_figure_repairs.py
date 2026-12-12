"""Verify immutable bag receipts and atomic repairs on fictional inventory."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from verify_add_part import CAPACITY, base_request, bin_with_capacity, save, seed_cached_guide
from verify_intake_receiving import item, purchase, signed_in, write
from verify_intake_stations import unique_id
from verify_receiving import check_stock, purchase_row
from verify_stock_recoveries import post_loss


BAGS = "receiving/intake/figures"
FINISH = BAGS + "/complete"


def seed_figures(instance, owner):
    source = bin_with_capacity(owner, "SPARES", None)
    bin_with_capacity(owner, "READY", 3)
    write(owner, "catalog", 0, itemType="minifigure", itemNumber="MF-1", variant=None, name="Training mechanic",
          colorId=0, colorState="known", condition="used", completeness="not-applicable",
          source="Practice catalog", license="operator-owned", mapping="confirmed")
    hands = item(owner, "part", "HAND-1", "Gloved hand", 0)
    item(owner, "part", "CAP-1", "Mechanic cap", 3)
    purchase(owner, "Figure repairs", 3)
    donor = purchase(owner, "Loose parts", 3)
    save(owner, dict(base_request(hands, donor, source, "SPARES"), itemCostMinor=101, amountScaleVersion=1))

    # One exact guide and a different-color observation. The two repair parts have no guide.
    tools = item(owner, "part", "TOOL-1", "Wrench", 7)
    batch = purchase(owner, "Tool reference", 3)
    shelf = bin_with_capacity(owner, "TOOLS", None)
    receipt = save(owner, dict(base_request(tools, batch, shelf, "TOOLS"),
                              draftPrice={"currency": "USD", "unitPriceMinor": 150}))
    rule = owner.call("pricing/rules", "POST", {"commandId": unique_id(), "currency": "USD", "expectedRevision": 0,
        "guideType": "sold", "statistic": "average", "multiplierBasisPoints": 10000, "maxAgeHours": 24,
        "reason": "Practice piece reference values"})
    seed_cached_guide(instance, receipt["offerId"], rule["id"], number="TOOL-1", color=7)


def check_repairs(instance, owner):
    source = bin_with_capacity(owner, "REPAIR-SOURCE", None)
    destination = bin_with_capacity(owner, "REPAIR-READY", None)
    figure = item(owner, "minifigure", "REPAIR-FIG", "Sample figure")
    original = item(owner, "part", "REPAIR-A", "Sample hand", 1)
    part = item(owner, "part", "REPAIR-B", "Alternate hand", 0)
    batch = purchase(owner, "Figure awaiting repair", 1)
    donor = purchase(owner, "Replacement pieces", 4)
    stock = save(owner, dict(base_request(part, donor, source, "REPAIR-SOURCE"),
                             itemCostMinor=101, amountScaleVersion=1))
    position = stock["placementId"]
    hold = write(owner, "receiving/holds", 3, purchaseId=donor, positionId=position, locationId=source,
                 confirmedLocationCode="REPAIR-SOURCE", quantity=2, purpose="Display", reason="Fictional build")
    piece = dict(catalogId=original, catalogRevision=1, required=4, missing=1, damaged=1, wrong=0, present=1,
                 alternateId=part, alternateRevision=1)
    notes = dict(grade="Used: Good", buyerNote="Faded print", privateNote="From the sample tray")
    entry = dict(commandId=unique_id(), purchaseId=batch, expectedRevision=1, catalogId=figure, catalogRevision=1,
                 holdingLocation="Tray A", inspection=[piece], confirmed=True, itemCostMinor=200,
                 amountScaleVersion=1, stockNotes=notes)
    owner.call(BAGS, "POST", dict(entry, inspection=[dict(piece, present=3)]), expected=400)
    owner.call(BAGS, "POST", dict(entry, inspection=[dict(piece, alternateRevision=2)]), expected=409)
    for kind in ("part", "minifigure"):
        partial = write(owner, "catalog", 0, itemType=kind, itemNumber="REPAIR-INCOMPLETE", variant=None,
                        name="Incomplete example", colorId=0, colorState="known", condition="used",
                        completeness="incomplete", source="Fictional intake catalog", license="operator-owned",
                        mapping="confirmed")
        bad = dict(entry, catalogId=partial) if kind == "minifigure" else dict(entry, inspection=[dict(piece, alternateId=partial)])
        assert owner.call(BAGS, "POST", bad, expected=409)["code"] == "figure_catalog"
    bag = owner.call(BAGS, "POST", entry)
    assert bag == owner.call(BAGS, "POST", entry) and bag["outputDeliveryId"] is None
    assert owner.call(BAGS, "POST", dict(entry, holdingLocation="Tray B"), expected=409)["code"] == "command_mismatch"
    delivery = bag["deliveryId"]
    board = owner.call(BAGS)
    queued, = board["bags"]
    assert queued["deliveryId"] == delivery and queued["completed"] is None and queued["holdingLocation"] == "Tray A"
    assert queued["inspection"][0]["alternate"]["id"] == part and queued["inspection"][0]["check"] == piece
    eligible, = board["sources"]
    assert eligible["positionId"] == position and eligible["freeQuantity"] == 1 and eligible["purchaseRevision"] == 4
    blocked = dict(commandId=unique_id(), purchaseId=batch, expectedRevision=2, deliveryId=delivery,
                   catalogId=figure, confirmedCatalogRevision=1, quantity=1, locationId=destination,
                   confirmedLocationCode="REPAIR-READY")
    assert owner.call("receiving/putaway", "POST", blocked, expected=409)["code"] == "figure_pending"
    check_stock(purchase_row(owner, batch), 1, 1, 0)

    pick = dict(positionId=position, purchaseId=donor, expectedRevision=4, confirmedLocationCode="REPAIR-SOURCE", quantity=1)
    replacement = dict(catalogId=part, catalogRevision=1, found=1, untracked=1, sources=[pick])
    repair = dict(commandId=unique_id(), purchaseId=batch, expectedRevision=2, deliveryId=delivery,
                  catalogId=figure, catalogRevision=1, locationId=destination, confirmedLocationCode="REPAIR-READY",
                  verified=True, replacements=[replacement])

    def finish(command, expected=200, client=owner):
        return client.call(FINISH, "POST", command, headers=CAPACITY, expected=expected)

    # Reconfirmation must preserve the original evidence even when the catalog name changes.
    write(owner, "catalog", 1, id=figure, itemType="minifigure", itemNumber="REPAIR-FIG", variant=None,
          name="Revised sample figure", colorId=None, colorState="not-applicable", condition="used",
          completeness="complete", source="Fictional intake catalog", license="operator-owned", mapping="confirmed")
    assert finish(repair, 409)["code"] == "figure_catalog"
    repair["catalogRevision"] = 2
    finish(dict(repair, verified=False), 400)
    for invalid in [dict(replacement, untracked=0), dict(replacement, untracked=2),
                    dict(replacement, found=2, untracked=0), dict(replacement, catalogId=original),
                    dict(replacement, sources=[dict(pick, confirmedLocationCode="WRONG")]),
                    dict(replacement, sources=[dict(pick, expectedRevision=3)]),
                    dict(replacement, sources=[dict(pick, quantity=2)], untracked=0)]:
        finish(dict(repair, replacements=[invalid]), 409)
    # Destination failure occurs after recording the donor. It must roll back the entire group.
    finish(dict(repair, locationId=unique_id()), 409)
    finish(dict(repair, confirmedLocationCode="WRONG"), 409)
    assert owner.call(BAGS) == board
    assert instance.sql("SELECT count(*) FROM brickvault.figure_inputs") == "0"

    other = signed_in(type(owner), instance)
    barrier = Barrier(2)

    def race(client):
        command = dict(repair, commandId=unique_id())
        barrier.wait(timeout=10)
        return command, finish(command, (200, 409), client)

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(race, [owner, other]))
    (winner, result), = [pair for pair in replies if "outputDeliveryId" in pair[1]]
    assert [r["code"] for _, r in replies if "code" in r] == ["figure_conflict"]
    assert finish(winner) == result and result["itemCostMinor"] == 233
    assert finish(dict(winner, replacements=[dict(replacement, untracked=2, sources=[])]), 409)["code"] == "command_mismatch"
    assert owner.call(BAGS, "POST", entry) == bag
    done, = owner.call(BAGS)["bags"]
    assert done["figure"]["name"] == "Sample figure" and done["inspection"] == queued["inspection"]
    assert done["completed"]["replacements"] == [replacement] and done["completed"]["locationCode"] == "REPAIR-READY"
    parent = owner.call("diagnostics/" + result["correlationId"])
    assert parent["kind"] == "figure-repair" and parent["commandId"] == winner["commandId"]
    child = instance.sql("SELECT c.correlation_id FROM brickvault.figure_inputs i JOIN brickvault.commands c USING(command_id)")
    diagnostic = owner.call("diagnostics/" + child)
    assert diagnostic["kind"] == "figure-input" and diagnostic["parentCommandId"] == winner["commandId"]
    output = result["outputDeliveryId"]
    row = purchase_row(owner, batch)
    check_stock(row, 1, 0, 1)
    assert len(row["deliveries"]) == 1 and row["deliveries"][0]["itemCostMinor"] == 200
    repaired, = row["derivedLayers"]
    assert repaired["id"] == output and repaired["stockNotes"] == notes and repaired["catalogRevision"] == 2
    assert instance.sql(f"""
        SELECT count(*),sum(quantity),sum(known_item_cost_minor) FROM brickvault.figure_inputs
        WHERE source_position_id='{position}'
    """) == "1|1|33"
    assert instance.sql(f"SELECT quantity FROM brickvault.current_placement_stock WHERE id='{position}'") == "2"

    # The first of three slots takes 33 of 101 in item cost and 3 of 11 in later freight.
    invoice = write(owner, "receiving/invoice-components", 5, purchaseId=donor, componentKind="freight",
          amountMinor=11, amountScaleVersion=1, currency="USD", source="Late training invoice")
    # Pending attribution on a different purchase also affects the repaired figure.
    def landed_coverage():
        return instance.sql(f"""
            SELECT r.landed_coverage_complete,p.landed_coverage_complete
            FROM brickvault.financial_receipt_basis r JOIN brickvault.financial_position_basis p USING(delivery_id)
            WHERE r.delivery_id='{output}'
        """)
    assert landed_coverage() == "f|f"
    owner.call("financials/invoice-allocations", "POST", dict(commandId=unique_id(), componentId=invoice,
               deliveryId=stock["deliveryId"], expectedPurchaseRevision=6, amountMinor=11,
               evidence="All freight belongs to this receipt"))
    assert landed_coverage() == "t|t"
    for layer, basis in [(output, "1|233|3"), (stock["deliveryId"], "2|68|8")]:
        assert instance.sql(f"""
            SELECT open_quantity,remaining_item_cost_minor,remaining_landed_adjustment_minor
            FROM brickvault.financial_receipt_basis WHERE delivery_id='{layer}'
        """) == basis
    assert instance.sql(f"SELECT count(*) FROM brickvault.financial_supplier_layers WHERE purchase_id='{batch}'") == "1"

    # A repair consumes one donor slot and creates a distinct output layer. Older clients
    # cannot display those transformations, even when a later loss drains the last piece.
    def timeline(placement):
        path = f"inventory/positions/{placement}/timeline?quarantine=true&recoveries=true"
        assert owner.call(path, expected=426)["code"] == "part_out_client_upgrade_required"
        return owner.call(path + "&partOuts=true")

    donor_history = timeline(position)
    assert donor_history["deliveryId"] == stock["deliveryId"]
    assert [e["physicalDelta"] for e in donor_history["events"] if e["kind"] == "figure-input"] == [-1]
    output_position = result["placementId"]
    assert timeline(output_position)["deliveryId"] == output

    def loss_detail(order, placement, location, code, counted):
        where = dict(purchaseId=order, positionId=placement, locationId=location, confirmedLocationCode=code)
        _, loss = post_loss(owner, where, purchase_row(owner, order)["revision"], counted)
        path = f"receiving/bins/{location}/positions/{placement}/posted-loss?postingId={loss['entityId']}"
        assert owner.call(path, expected=426)["code"] == "stock_part_out_client_upgrade_required"
        return owner.call(path + "&partOuts=true")

    write(owner, "receiving/holds/release", purchase_row(owner, donor)["revision"], purchaseId=donor,
          holdId=hold, quantity=1, reason="Release one piece for the practice count")
    missing_part = loss_detail(donor, position, source, "REPAIR-SOURCE", 1)
    assert (missing_part["priorTransformedQuantity"], missing_part["priorTransformedItemCostMinor"]) == (1, 33)
    assert (missing_part["allocatedItemCostMinor"], missing_part["remainingDeliveryItemCostMinor"]) == (34, 34)
    missing_figure = loss_detail(batch, output_position, destination, "REPAIR-READY", 0)
    assert (missing_figure["allocatedItemCostMinor"], missing_figure["remainingDeliveryItemCostMinor"]) == (233, 0)
    assert sum(e["physicalDelta"] for e in timeline(output_position)["events"]) == 0

    # The bag and a tracked donor may share a purchase. A genuinely unknown donor is not free.
    # A spare alone leaves the known bag cost intact and never deducts an inventory unit.
    for tracked in (True, False):
        parent = purchase(owner, "Unknown donor" if tracked else "Spare only", 4 if tracked else 2)
        sources = []
        if tracked:
            unknown = save(owner, base_request(part, parent, source, "REPAIR-SOURCE"))
            sources.append(dict(pick, purchaseId=parent, positionId=unknown["placementId"]))
        revision = 3 if tracked else 1
        simple = dict(entry, commandId=unique_id(), purchaseId=parent, expectedRevision=revision, catalogRevision=2,
                      inspection=[dict(piece, required=1, present=0, damaged=0)])
        one = owner.call(BAGS, "POST", simple)
        if not tracked:
            # An operator may use the bag code as part of another supplier reference.
            write(owner, "receiving/deliveries", revision+1, purchaseId=parent, catalogId=part, quantity=1,
                  itemCostMinor=None, reference=one["reference"]+"-READY")
            revision += 1
        line = dict(replacement, found=0, untracked=0 if tracked else 1, sources=sources)
        completed = finish(dict(repair, commandId=unique_id(), purchaseId=parent, expectedRevision=revision+1,
                                deliveryId=one["deliveryId"], replacements=[line]))
        assert completed["itemCostMinor"] == (None if tracked else 200)
        assert instance.sql(f"""
            SELECT count(*) FROM brickvault.figure_inputs i JOIN brickvault.figure_repairs f ON f.id=i.repair_id
            WHERE f.bag_delivery_id='{one["deliveryId"]}'
        """) == ("1" if tracked else "0")
    finished = purchase(owner, "Verified at intake", 1)
    full_check = dict(piece, required=1, present=1, missing=0, damaged=0)
    ready = dict(base_request(figure, finished, destination, "REPAIR-READY"), quantity=1, catalogRevision=2,
                 inspection=[full_check])
    save(owner, dict(ready, inspection=[piece]), expected=400)
    save(owner, dict(ready, quantity=2), expected=400)
    save(owner, dict(ready, inspection=[dict(full_check, alternateRevision=3)]), expected=409)
    direct = save(owner, ready)
    assert save(owner, ready) == direct
    record, = [row for row in owner.call(BAGS)["bags"] if row["deliveryId"] == direct["deliveryId"]]
    assert record["inspection"][0]["check"] == full_check and record["completed"]["replacements"] == []
    assert record["completed"]["placementId"] == direct["placementId"]
    assert record["completed"]["deliveryId"] == direct["deliveryId"]
    assert not purchase_row(owner, finished)["deliveries"][0].get("awaitingParts")
    # A verified direct receipt has no transformation and remains readable without partOuts.
    assert owner.call(f"inventory/positions/{direct['placementId']}/timeline")["deliveryId"] == direct["deliveryId"]
    finish(dict(repair, commandId=unique_id(), purchaseId=finished, expectedRevision=3, deliveryId=direct["deliveryId"]), 409)
    print("Inspections, bag replay, protected donors, repair races, slot costs, late freight and loss compatibility passed.", flush=True)
