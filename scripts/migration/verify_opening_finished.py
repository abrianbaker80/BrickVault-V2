"""Check one unlisted finished item with opening materials on isolated fictional inventory."""

import argparse
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_opening_personal import (Browser, CURRENT, USE, isolated_instance, links, local_port, probe_listener,
                                     require, setup, signed_in, start, stop, unique_id)
from verify_management_exports import download

FEATURE = "X-BrickVault-Project-Opening-Finished"
PRIOR = {**CURRENT, "X-BrickVault-Finished-Stock": "1", "X-BrickVault-Finished-Inspections": "1",
         "X-BrickVault-Finished-Dispositions": "1", "X-BrickVault-Set-Contents": "1"}
HEADERS = {**PRIOR, FEATURE: "1"}
CONTENTS = dict(includesBox=True, includesInstructions=False)


DRAFT_HEADERS = {**HEADERS, "X-BrickVault-Finished-Drafts": "1"}


def check_finished_draft(owner, position, output):
    offer = unique_id()
    draft = dict(commandId=offer, positionId=position, action="create", expectedRevision=1,
                 expectedInspectionVersion=0, expectedDraftVersion=0, offerId=offer, currency="JPY",
                 unitPriceMinor=1499, reason="Inspected training build", confirmed=True, **output)
    history = f"finished-drafts/{position}"
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=426)
    require(owner.call(history, headers=DRAFT_HEADERS)["draftVersion"] == 0)
    receipt = owner.call("finished-drafts", "POST", draft, headers=DRAFT_HEADERS)
    require(owner.call("finished-drafts", "POST", draft, headers=DRAFT_HEADERS) == receipt)
    owner.call("finished-drafts", "POST", dict(draft, unitPriceMinor=1500), headers=DRAFT_HEADERS, expected=409)
    owner.call("inventory/positions?positionId=" + position, headers=HEADERS, expected=426)
    page = owner.call("inventory/positions?positionId=" + position, headers=DRAFT_HEADERS)
    row, = page["finished"]["rows"]
    require(row["draft"] == dict(version=1, action="create", offerId=offer, currency="JPY", unitPriceMinor=1499))
    require(row["setContents"] == CONTENTS)
    stock = [r for r in download(owner, "positions") if r["position_id"] == position]
    require(sum(int(r["offer_backed_units"]) for r in stock) == sum(int(r["bin_units"]) for r in stock) == 1)
    backing, = [r for r in download(owner, "offer-backing") if r["offer_id"] == offer]
    require(backing["position_id"] == position and backing["location_id"] == output["locationId"])
    require(backing["backed_units"] == "1" and not backing["purchase_id"] and not backing["delivery_id"])
    price, = [r for r in download(owner, "offers") if r["offer_id"] == offer]
    require(price["source_purchases"] == "0" and not price["origin_purchase_id"] and not price["simulator_lot_id"])
    require(price["currency"] == "JPY" and price["currency_minor_digits"] == "0" and price["known_draft_value_minor"] == "1499")
    # The consumed opening pieces do not transfer their listing to the finished set.
    route = f"{history}/comparison?offerId={offer}&inventoryId="
    # The opening listing also has saved buyer evidence. Earlier clients cannot
    # display that warning. Keep their ordinary no-history comparison working.
    owner.call(route + "999", headers=DRAFT_HEADERS, expected=426)
    owner.call(route + "998", headers=DRAFT_HEADERS)
    capabilities = {**DRAFT_HEADERS, "X-BrickVault-Finished-Ownership": "1"}
    for inventory_id, admitted in (("999", True), ("998", False)):
        comparison = owner.call(route + inventory_id, headers=capabilities)
        require(("buyer_review_required" in comparison["issues"]) == admitted)
        require(("opening_stock_listing" in comparison["issues"]) == admitted)
        require(comparison["lot"] is None and comparison["owners"] == [])
        require("price_currency_unverified" in comparison["issues"])
    return offer


def check_disposition(owner, position, tray, destination, report, offer):
    missing = dict(commandId=unique_id(), positionId=position, locationId=tray, confirmedLocationCode="P-01",
                   expectedRevision=1, expectedInspectionVersion=0, countedQuantity=0,
                   assessment="missing", reason="Witnessed empty training tray", closeReview=False)
    owner.call("finished-inspections", "POST", missing, headers=HEADERS)

    def post(action, revision, reference, source, target, assessment, **extra):
        command = dict(commandId=unique_id(), positionId=position, expectedRevision=revision, expectedInspectionVersion=1,
                       action=action, referenceId=reference, sourceLocationId=source[0], confirmedSourceLocationCode=source[1],
                       destinationLocationId=target[0], confirmedDestinationLocationCode=target[1], assessment=assessment,
                       reason="Reviewed training set and destination", confirmed=True, **extra)
        if action == "loss":
            owner.call("finished-dispositions", "POST", command, headers=DRAFT_HEADERS, expected=409)
            command.update(reducedOfferId=offer, reducedDraftVersion=1)
            owner.call("finished-dispositions", "POST", command, headers=HEADERS, expected=426)
        saved = owner.call("finished-dispositions", "POST", command, headers=DRAFT_HEADERS)
        require(saved["revision"] == revision + 1)
        require(owner.call("finished-dispositions", "POST", command, headers=DRAFT_HEADERS) == saved)
        return command["commandId"]

    old, new = (tray, "P-01"), (destination, "OUT-01")
    loss = post("loss", 1, missing["commandId"], old, old, "missing")
    require(not report().get("finishedInventory"))
    require(not [r for r in download(owner, "positions") if r["position_id"] == position])
    recovered = post("recover", 2, loss, old, new, "uncertain")
    held, = report()["finishedInventory"]
    require(held["disposition"]["state"] == "quarantined" and held["binCode"] == "OUT-01")
    post("release", 3, recovered, new, new, "match", observedContents=CONTENTS)
    final = report()
    restored, = final["finishedInventory"]
    require(restored["disposition"]["state"] == "available" and restored["costs"] == held["costs"])
    facts = [r for r in final["facts"] if r.get("externalReference") == loss
             and r.get("amountPrecision") == "opening-declaration"]
    require(len(facts) == 2 and all(r["positionId"] == position and not r.get("purchaseId") for r in facts))
    require({f["kind"]: Decimal(f["amount"]) for f in facts} ==
            {"finished-loss": Decimal("0.002"), "finished-recovery": Decimal("-0.002")})
    history = owner.call(f"finished-drafts/{position}", headers=DRAFT_HEADERS)
    reduction, creation = history["rows"]
    require(history["draftVersion"] == 2 and reduction["commandId"] == loss and reduction["action"] == "loss")
    require(creation["offerId"] == reduction["offerId"] == offer and reduction["unitPriceMinor"] == 1499)
    owner.call(f"finished-transfers/{position}", headers=HEADERS, expected=426)
    movements = owner.call(f"finished-transfers/{position}", headers=DRAFT_HEADERS)
    evidence = movements["rows"][-1]["disposition"]
    require(evidence["reducedOfferId"] == offer and evidence["reducedDraftVersion"] == 1)
    require(not [r for r in download(owner, "offer-backing") if r["offer_id"] == offer])
    price, = [r for r in download(owner, "offers") if r["offer_id"] == offer]
    require(price["backed_units"] == price["known_draft_value_minor"] == "0")
    return restored


def verify(lab, mixed, workbench=False):
    args, command, _, _ = setup(lab, mixed, resale=True)
    _, owner, _, _ = args
    project = command["projectId"]
    tray = command["openingInputs"][0]["locationId"]
    catalog = links.item(owner, "set", "TRAIN-100", "Training hall")
    destination = links.bin_with_capacity(owner, "OUT-01", 1)
    code, location = ("OUT-01", destination) if workbench else ("P-01", tray)
    output = dict(catalogId=catalog, catalogRevision=1, locationId=location, confirmedLocationCode=code,
                  setContents=CONTENTS)
    command["output"] = output
    before = owner.call(links.REPORT, headers=HEADERS)["openingInventory"]
    if workbench:
        from verify import run_workbench_tests
        run_workbench_tests(lab, "opening-finished")
        plan, = owner.call("build-projects", headers=HEADERS)["projects"]
        position = plan["useCommandId"]
    else:
        position = command["commandId"]
        owner.call(USE, "POST", command, headers=PRIOR, expected=426)
        for change in (dict(confirmedLocationCode="OUT-01"), dict(catalogRevision=2)):
            owner.call(USE, "POST", dict(command, output=dict(output, **change)), headers=HEADERS, expected=409)
        # A rejected output after input retirement must roll back both material journals.
        require(owner.call(links.REPORT, headers=HEADERS)["openingInventory"] == before)
        saved = owner.call(USE, "POST", command, headers=HEADERS)
        stop(lab)
        start(lab)
        owner = signed_in(Browser, lab)
        require(owner.call(USE, "POST", command, headers=HEADERS) == saved)
        owner.call(USE, "POST", dict(command, commandId=unique_id()), headers=HEADERS, expected=409)

    path = f"build-projects/{project}/use/{position}"
    owner.call(path, headers=PRIOR, expected=426)
    owner.call(links.REPORT, headers=PRIOR, expected=426)
    proof = owner.call(path, headers=HEADERS)
    require(proof["command"] == dict(command, commandId=position))
    require(len(proof["openingMaterials"]) == 1 and len(proof["materials"]) == int(mixed))
    date = proof["recordedAt"][:10]

    def report():
        return owner.call(f"financials?from={date}&through={date}", headers=HEADERS, parse_float=Decimal)

    page = report()
    require(not page["orderTotals"] and not page["totals"])
    require(not any(r["kind"] == "personal-opening-material" for r in page["facts"]))
    transfer, = [r for r in page["facts"] if r["kind"] == "finished-opening-material"]
    require(transfer["evidenceId"] == position and transfer["externalReference"] == project)
    require(transfer["positionId"] == command["openingInputs"][0]["positionId"])
    require(Decimal(transfer["amount"]) == Decimal("0.002") and not transfer.get("purchaseId"))
    bins = {row["binCode"]: row for row in page["openingInventory"]}
    require(bins["A-01"] == next(r for r in before if r["binCode"] == "A-01"))
    require(bins["A-01"]["customerQuantity"] == 3 and bins["A-02"]["consumedQuantity"] == 2)
    require(not bins["A-02"]["openQuantity"] and not bins["A-02"].get("projectBins"))
    item, = page["finishedInventory"]
    require(item["positionId"] == position and item["binCode"] == code and item["projectId"] == project)
    price = "100.2" if mixed else "0.2"
    require(item["costs"] == [dict(currency="USD", knownItemMinor=price, adjustmentMinor="0",
                                   complete=True, openingItemMinor="0.2")])
    row, = [r for r in download(owner, "positions") if r["position_id"] == position]
    require(row["bin_units"] == "1" and row["origin"] == "project-output" and row["offer_backed_units"] == "0")
    require(row["item_cost_precision"] == "includes-opening-declaration" and Decimal(row["known_item_basis_minor"]) == Decimal(price))
    if not workbench:
        if mixed:
            purchase, = command["inputs"]
            links.write(owner, "receiving/invoice-components", purchase["expectedRevision"] + 1,
                        purchaseId=purchase["purchaseId"], currency="USD", componentKind="freight",
                        amountMinor=30, source="Training freight")
            changed, = report()["finishedInventory"]
            require(changed["costs"] == [dict(item["costs"][0], adjustmentMinor="10")])
            item = changed
        offer = check_finished_draft(owner, position, output)
        require(report()["finishedInventory"] == [item] and not report()["orderTotals"])
        restored = check_disposition(owner, position, tray, destination, report, offer)
        require(restored["costs"] == item["costs"] and report()["openingInventory"] == page["openingInventory"])
    print("Verified one finished unit and declared basis.", "Mixed receipt." if mixed else "Opening only.", flush=True)


def check_partial_cost(lab, currency):
    args, command, _, _ = setup(lab, True, resale=True, receipt_currency=currency, receipt_cost=None)
    owner = args[1]
    tray = command["openingInputs"][0]["locationId"]
    set_id = links.item(owner, "set", "TRAIN-100", "Training hall")
    command["output"] = dict(catalogId=set_id, catalogRevision=1, locationId=tray,
                             confirmedLocationCode="P-01", setContents=CONTENTS)
    owner.call(USE, "POST", command, headers=HEADERS)
    item, = owner.call(links.REPORT, headers=HEADERS)["finishedInventory"]
    costs = {cost["currency"]: cost for cost in item["costs"]}
    require(set(costs) == {currency, "USD"})
    require(costs["USD"]["openingItemMinor"] == costs["USD"]["knownItemMinor"] == "0.2")
    require(not costs[currency]["complete"])
    rows = [r for r in download(owner, "positions") if r["position_id"] == command["commandId"]]
    require(sum(int(row["bin_units"]) for row in rows) == 1)
    if currency == "USD":
        row, = rows
        require(row["item_cost_precision"] == "partial-material-cost" and row["known_basis_units"] == "0")
    else:
        require(costs["USD"]["complete"] and costs[currency]["knownItemMinor"] is None)
        physical, = [r for r in rows if r["origin"] == "project-output"]
        require(physical["item_cost_precision"] == "mixed-currencies" and physical["bin_units"] == "1")
        parts = {r["currency"]: r for r in rows if r["origin"] == "project-output-cost"}
        require(set(parts) == {currency, "USD"} and parts[currency]["known_item_basis_minor"] == "")
        require(Decimal(parts["USD"]["known_item_basis_minor"]) == Decimal("0.2"))
    check_finished_draft(owner, command["commandId"], command["output"])
    print("Verified incomplete receipt coverage and a single physical unit.", currency, flush=True)


def check_mixed_return(lab):
    """Take two opening units and one purchased unit through the same shipped pack."""
    from datetime import datetime, timezone

    import verify_finished_comparison as compare
    import verify_finished_ownership as ownership
    import verify_finished_shipments as ship
    from verify_finished_returns import HEADERS as return_headers

    headers = {**DRAFT_HEADERS, **return_headers}
    args, use, _, _ = setup(lab, True, resale=True)
    _, owner, _, _ = args
    position = use["commandId"]
    shelf = links.bin_with_capacity(owner, compare.BIN, 1)
    output = dict(catalogId=compare.catalog(owner, "set", compare.ITEM), catalogRevision=1,
                  locationId=shelf, confirmedLocationCode=compare.BIN, setContents=CONTENTS)
    owner.call(USE, "POST", dict(use, output=output), headers=headers)
    offer = unique_id()
    draft = dict(commandId=offer, positionId=position, action="create", expectedRevision=1,
                 expectedInspectionVersion=0, expectedDraftVersion=0, offerId=offer, currency="USD",
                 unitPriceMinor=compare.PRICE, reason="Checked the mixed-source train", confirmed=True, **output)
    owner.call("finished-drafts", "POST", draft, headers=headers)
    store = ship.PublicationStore()
    with ship.simulator(store) as port:
        compare.show_lot(store, description=ownership.DESCRIPTION)
        ownership.save(owner, ownership.decision(draft, ownership.sweep(lab, port)), headers=headers)

        begin = datetime.now(timezone.utc)

        def report():
            end = datetime.now(timezone.utc).date()
            return owner.call(f"financials?from={begin.date()}&through={end}", headers=headers)

        def verify_sale(page, amount, returned):
            total = ship._totals(page)
            require(Decimal(total["knownCostOfGoods"]) == Decimal(amount))
            require(total["returnedQuantity"] == returned and total["shippedQuantity"] == 1)
            require(Decimal(total["knownMerchandise"]) == Decimal("19.50"))
            # The opening material has a declared cost but no original purchase.
            # Do not assign the entire sale to the one identified purchase.
            shares = [row for row in page["facts"] if row.get("finishedPackId") == pack["entityId"]
                      and row["kind"] == "merchandise" and row["basis"] in ("allocated", "unallocated")]
            share, = shares
            require(share["basis"] == "unallocated" and Decimal(share["amount"]) == Decimal("19.50"))

        def check_buyers():
            # Neither receipt nor inspection can displace a shipped claim or
            # erase the other buyer's shortfall while status readback is pending.
            for order in (ship.FIRST, ship.SECOND):
                line, = owner.call(f"marketplace/orders/{order}/customer-demand", headers=headers)["lines"]
                require(line["inventoryId"] == str(compare.LOT) and line["quantity"] == 1)
                require(line["backedQuantity"] == 0 and not line.get("finished"))
                if order == ship.FIRST:
                    require(line["status"] == "active" and line["reason"] is None)
                    require(line["shippedQuantity"] == 1 and line["shortfallQuantity"] == 0)
                else:
                    require(line["status"] == "review" and line["reason"] == "finished_source_shipped")
                    require(not line.get("shippedQuantity") and line["shortfallQuantity"] == 1)

        original, = report()["finishedInventory"]
        cost, = original["costs"]
        require(cost["knownItemMinor"] == "100.2" and cost["openingItemMinor"] == "0.2")
        orders = ship._orders(begin, None)
        with ship.running_simulator(orders) as order_port:
            require(ship.scan(lab, order_port, unique_id())["status"] == "complete")
            for order in (ship.FIRST, ship.SECOND):
                result = ship.collect(lab, order_port, order_id=order)
                require(result["status"] == "accepted")
        # The physical review must protect the first buyer until the unit
        # is found. A zero count alone must never reassign the reservation.
        missing = dict(commandId=unique_id(), positionId=position, locationId=shelf, confirmedLocationCode=compare.BIN,
                       expectedRevision=1, expectedInspectionVersion=0, countedQuantity=0, assessment="missing",
                       reason="Training shelf empty", closeReview=False)
        saved = owner.call("finished-inspections", "POST", missing, headers=headers)
        require(owner.call("finished-inspections", "POST", missing, headers=headers) == saved)
        page, unit = ship.source(owner)
        require(unit["inspectionRequired"] and unit["review"])
        ship.submit(owner, ship.finished_command(page, unit, "finished-pick"), expected=409)
        for order, reserved in ((ship.FIRST, 1), (ship.SECOND, 0)):
            line, = owner.call(f"marketplace/orders/{order}/customer-demand", headers=headers)["lines"]
            require(line["inventoryId"] == str(compare.LOT) and line["quantity"] == 1)
            require(line["backedQuantity"] == reserved and line["shortfallQuantity"] == 1 - reserved)
            require(line["reason"] == "finished_inspection_required")
        match = dict(missing, commandId=unique_id(), expectedInspectionVersion=1, countedQuantity=1,
                     assessment="match", observedContents=CONTENTS, reason="Found and checked the train",
                     closeReview=True)
        owner.call("finished-inspections", "POST", match, headers=headers)
        page, unit = ship.source(owner)
        require(not unit["inspectionRequired"] and not unit["review"])
        ship.submit(owner, ship.finished_command(page, unit, "finished-pick"))
        parcel = unique_id()
        pack = ship.submit(owner, ship.pack(owner, parcel))
        _, row = ship.source(owner)
        ship.send_postage(owner, ship.postage_command(owner, parcel, row))
        page = ship._custody(owner, headers)
        box = ship.find_parcel(page, parcel)
        label, = box["handoffLabels"]
        handoff = ship.request(page, "handoff", parcelId=parcel, parcelLabel=ship.PARCEL, toteCode=ship.TOTE,
                               postageDocumentId=label["documentId"], expectedPackVersion=box["packVersion"],
                               reason="Training collection", evidence="Witnessed the parcel leave")
        sent = ship.save(owner, ship.FIRST, handoff, headers=headers)
        sale = report()
        require(not sale.get("finishedInventory"))
        verify_sale(sale, "-1.002", 0)
        check_buyers()

        command = ship.request(ship._custody(owner, headers), "finished-return", finishedPackId=pack["entityId"],
                               finishedEventId=sent["entityId"], positionId=position, inventoryId=str(compare.LOT),
                               parcelId=parcel, parcelLabel=ship.PARCEL, itemNumber=compare.ITEM,
                               trackingNumber=ship.TRACKING, quantity=1, destinationLocationId=shelf,
                               binCode=compare.BIN, condition="U", finishedSetContents=CONTENTS,
                               reason="Customer return", evidence="Checked the complete training set")
        receipt = ship.save(owner, ship.FIRST, command, headers=headers)
        require(ship.save(owner, ship.FIRST, command, headers=headers) == receipt)
        after = report()
        returned, = after["finishedInventory"]
        require(returned["costs"] == [cost] and returned["inspection"]["reviewRequired"])
        verify_sale(after, "0", 1)
        check_buyers()

        # One of three purchased units was used. Only its share of freight
        # belongs to this build. The invoice became effective after receipt.
        purchase, = use["inputs"]
        links.write(owner, "receiving/invoice-components", purchase["expectedRevision"] + 1,
                    purchaseId=purchase["purchaseId"], currency="USD", componentKind="freight",
                    amountMinor=30, source="Training freight after return")
        revised = report()
        verify_sale(revised, "0", 1)
        require(not any(row.get("finishedPackId") == pack["entityId"] and row["kind"] == "landed-cost-adjustment"
                        for row in revised["facts"]))
        item, = revised["finishedInventory"]
        require(item["costs"] == [dict(cost, adjustmentMinor="10")])
        check_return_transfer(owner, headers, position, shelf, compare.BIN)
        require(ship.save(owner, ship.FIRST, command, headers=headers) == receipt)
        final = report()
        verify_sale(final, "0", 1)
        moved, = final["finishedInventory"]
        require(moved["binCode"] == "REVIEW-OK" and moved["costs"] == item["costs"])
        require(not moved["inspection"]["reviewRequired"] and moved["returnOrderId"] == str(ship.FIRST))
        require(lab.sql("SELECT count(*) FROM brickvault.current_finished_drafts WHERE active") == "0")
        check_buyers()
        ship.no_writes(store)
    print("Verified mixed build cost, unallocated sale, inspected return and post-return freight.", flush=True)


def check_return_transfer(owner, headers, position, shelf, code):
    review = owner.call(f"finished-inspections/{position}", headers=headers)
    target = links.bin_with_capacity(owner, "REVIEW-OK", 1)
    version = dict(expectedRevision=review["revision"], expectedInspectionVersion=review["rows"][0]["version"])
    move = dict(commandId=unique_id(), positionId=position, sourceLocationId=shelf,
                confirmedSourceLocationCode=code, destinationLocationId=target,
                confirmedDestinationLocationCode="REVIEW-OK", reason="Move after inspection", **version)
    owner.call("finished-transfers", "POST", move, headers=headers, expected=409)
    recheck = dict(commandId=unique_id(), positionId=position, locationId=shelf, confirmedLocationCode=code,
                   countedQuantity=1, assessment="match", observedContents=CONTENTS, closeReview=True,
                   reason="Checked the original build", **version)
    owner.call("finished-inspections", "POST", recheck, headers=headers)
    owner.call("finished-transfers", "POST", move, headers=headers, expected=409)
    current = dict(move, commandId=unique_id(), expectedInspectionVersion=version["expectedInspectionVersion"] + 1)
    saved = owner.call("finished-transfers", "POST", current, headers=headers)
    require(owner.call("finished-transfers", "POST", current, headers=headers) == saved)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-opening-finished-") as root:
        for mixed in ((True,) if args.workbench else (False, True)):
            with isolated_instance(Path(root), "mixed" if mixed else "opening", local_port(probe_listener)) as lab:
                verify(lab, mixed, args.workbench)
        if not args.workbench:
            with isolated_instance(Path(root), "mixed-return", local_port(probe_listener)) as lab:
                check_mixed_return(lab)
            for currency in ("USD", "EUR"):
                with isolated_instance(Path(root), currency, local_port(probe_listener)) as lab:
                    check_partial_cost(lab, currency)
