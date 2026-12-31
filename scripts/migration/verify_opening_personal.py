"""Complete a personal build from checked-out opening pieces on a disposable store."""

import argparse
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import verify_project_opening_reservations as reservations
from verify_project_opening_reservations import (Browser, HEADERS, history, hold, isolated_instance, links,
                                                local_port, market, observation, observe, probe_listener, require,
                                                settle_setup, signed_in, start, stock, stop, unique_id)

USE = "build-projects/use"
CAPABILITY = "X-BrickVault-Project-Opening-Use"
CURRENT = {**HEADERS, CAPABILITY: "1", "X-BrickVault-Project-Opening-Custody": "1",
           "X-BrickVault-Project-Use": "1", "X-BrickVault-Project-Custody": "1",
           "X-BrickVault-Project-Workflow": "1", "X-BrickVault-Project-Sources": "1"}
OLDER = {key: value for key, value in CURRENT.items() if key != CAPABILITY}


def snapshot(owner, project):
    plans = owner.call("build-projects", headers=CURRENT)["projects"]
    plan, = [p for p in plans if p["id"] == project]
    return plan


def setup(lab, mixed, *, resale=False, receipt_currency="USD", receipt_cost=300):
    owner, _, _, part, _ = market.setup(lab, second_bin_units=2)
    project = links.write(owner, "build-projects", 0, id=unique_id(), name="Training tower", priority=5,
                          notes="", archived=False, workflow=dict(status="in-progress", permanentUse="resale" if resale else "personal"),
                          lines=[dict(catalogId=part, catalogRevision=1, quantity=3 if mixed else 2)])
    tray = links.bin_with_capacity(owner, "P-01", (3 if mixed else 2) if resale else 4)
    if mixed:
        source = links.bin_with_capacity(owner, "A-03", 4)
        purchase = links.write(owner, "receiving/purchases", 0, reference="Training receipt",
                               source="Fictional intake purchase", currency=receipt_currency,
                               orderedQuantity=3, pendingChargeMinor=None)
        request = links.base_request(part, purchase, source, "A-03")
        if receipt_cost is not None:
            request.update(itemCostMinor=receipt_cost, amountScaleVersion=1)
        added = links.save(owner, request)
        placement = added["placementId"]
        revision = added["purchaseRevision"]
        receipt_hold = links.write(owner, "receiving/holds", revision, purchaseId=purchase, positionId=placement,
                                   locationId=source, quantity=1, confirmedLocationCode="A-03", purpose="Training tower",
                                   reason="Reserve one purchased piece", project=dict(id=project, revision=1))
        links.write(owner, "build-projects/custody", revision + 1, projectId=project, projectRevision=1,
                    purchaseId=purchase, holdId=receipt_hold, sourcePlacementId=placement, sourceLocationId=source,
                    confirmedSourceLocationCode="A-03", destinationLocationId=tray, confirmedDestinationLocationCode="P-01",
                    quantity=1, action="checkout", inspected=False)
    settle_setup(owner)
    orders, store = market.SimulatedOrders(), market.Market()
    orders.filed.clear()
    market.record(orders, 501, 1, 3, filed=False)
    args = lab, owner, orders, store
    observe(*args, "S", first=True)
    observe(*args, "S")
    choice = hold(stock(owner, project, part), project, part)
    owner.call(reservations.COMMAND, "POST", choice, headers=CURRENT)

    def location_revision(key):
        return owner.call(f"locations/{key}/registry")["bin"]["location"]["revision"]

    checkout = dict(reservations.release(choice, 2, 1), action="checkout", inspected=False,
                    locationRevision=location_revision(choice["locationId"]), projectLocationId=tray,
                    confirmedProjectBinCode="P-01", projectLocationRevision=location_revision(tray))
    owner.call(reservations.COMMAND, "POST", checkout, headers=CURRENT)
    count = owner.call(history(choice), headers=CURRENT)
    require(count["position"]["binQuantity"] == 0)
    owner.call("inventory/opening-counts", "POST", observation(count, 0), headers=CURRENT)
    line, = snapshot(owner, project)["lines"]
    inputs = [dict(holdId=h["holdId"], positionId=h["positionId"], locationId=tray,
                   confirmedLocationCode="P-01", quantity=h["remainingQuantity"],
                   purchaseId=h["purchaseId"], expectedRevision=h["purchaseRevision"]) for h in line["holds"]]
    opening = dict(holdId=choice["holdId"], expectedRevision=2, runId=choice["runId"], positionId=choice["positionId"],
                   locationId=tray, locationRevision=location_revision(tray), confirmedLocationCode="P-01", quantity=2)
    command = dict(commandId=unique_id(), projectId=project, projectRevision=1, confirmed=True,
                   inputs=inputs, openingInputs=[opening])
    return args, command, checkout, count["movementVersion"]


def verify(lab, mixed, workbench=False):
    args, command, checkout, version = setup(lab, mixed)
    _, owner, _, _ = args
    project = command["projectId"]
    opening, = command["openingInputs"]
    require(len(command["inputs"]) == int(mixed))

    def ledger(client):
        data = client.call(links.REPORT, headers=CURRENT)["openingInventory"]
        require(len(data) == 2)
        return {row["binCode"]: row for row in data}

    before = ledger(owner)
    if workbench:
        from verify import run_workbench_tests
        run_workbench_tests(lab, "opening-personal")
        command_id = snapshot(owner, project)["useCommandId"]
    else:
        owner.call(USE, "POST", command, headers=OLDER, expected=426)
        owner.call(USE, "POST", dict(command, confirmed=False), headers=CURRENT, expected=400)
        for bad in (dict(quantity=1), dict(expectedRevision=1), dict(locationRevision=opening["locationRevision"]+1),
                    dict(confirmedLocationCode="A-01"), dict(positionId=unique_id())):
            owner.call(USE, "POST", dict(command, openingInputs=[dict(opening, **bad)]), headers=CURRENT, expected=409)
        # A changed listing invalidates checkout credit. No receipt releases or charges survive the failed post.
        observe(*args, "Y")
        owner.call(USE, "POST", command, headers=CURRENT, expected=409)
        require(ledger(owner) == before and snapshot(owner, project)["revision"] == 1)
        observe(*args, "S")
        observe(*args, "S")
        receipt = owner.call(USE, "POST", command, headers=CURRENT)
        command_id = command["commandId"]
        stop(lab)
        start(lab)
        owner = signed_in(Browser, lab)
        require(owner.call(USE, "POST", command, headers=CURRENT) == receipt)
        owner.call(USE, "POST", dict(command, commandId=unique_id()), headers=CURRENT, expected=409)
        owner.call(reservations.COMMAND, "POST", dict(checkout, commandId=unique_id(), expectedRevision=2,
                   inspected=True, action="return"), headers=CURRENT, expected=409)

    path = f"build-projects/{project}/use/{command_id}"
    owner.call(path, headers=OLDER, expected=426)
    owner.call(links.REPORT, headers=OLDER, expected=426)
    proof = owner.call(path, headers=CURRENT)
    require(proof["receipt"]["commandId"] == command_id and proof["receipt"]["revision"] == 2)
    require(proof["command"]["openingInputs"] == [opening])
    require(proof["command"]["inputs"] == command["inputs"] and len(proof["materials"]) == int(mixed))
    if mixed:
        require(proof["materials"][0]["purchaseReference"] == "Training receipt")
        require(Decimal(proof["materials"][0]["itemCostMinor"]) == 100)
    else:
        require(not proof.get("sources"))
    material, = proof["openingMaterials"]
    require(material["holdId"] == opening["holdId"] and material["inventoryId"] == "999")
    require(material["currency"] == "USD" and Decimal(material["itemCostMinor"]) == Decimal("0.2"))
    date = proof["recordedAt"][:10]
    period = owner.call(f"financials?from={date}&through={date}", headers=CURRENT, parse_float=Decimal)
    fact, = [r for r in period["facts"] if r["kind"] == "personal-opening-material"]
    require(fact["basis"] == "basis-transfer" and fact["evidenceId"] == command_id)
    require(fact["positionId"] == opening["positionId"] and fact["externalReference"] == project)
    require(fact["quantity"] == 2 and Decimal(fact["amount"]) == Decimal("0.002") and not fact.get("purchaseId"))
    require(Decimal(fact["recordedMinor"]) == Decimal("0.2") and fact["amountPrecision"] == "opening-declaration")
    after = ledger(owner)
    require(after["A-01"] == before["A-01"] and after["A-01"]["customerQuantity"] == 3)
    row = after["A-02"]
    require(row["consumedQuantity"] == row["originalQuantity"] == 2)
    require(Decimal(row["consumedItemCost"]) == Decimal(row["originalItemCost"]) == Decimal("0.002"))
    require(not row.get("projectBins") and all(not row[key] for key in (
        "binQuantity", "openQuantity", "unclaimedQuantity", "buildQuantity", "customerQuantity", "shippedQuantity")))
    count = owner.call(history(checkout), headers=CURRENT)
    require(count["movementVersion"] == version and count["position"]["binQuantity"] == 0)
    tray = owner.call(f"receiving/bins/{opening['locationId']}/movements?opening=true", headers=CURRENT)
    require(tray["physicalOnHand"] == 0)
    plan = snapshot(owner, project)
    require(plan["useCommandId"] == command_id and plan["workflow"]["status"] == "completed")
    require(not plan["lines"][0].get("openingReservations") and not plan["lines"][0]["holds"])
    # Change only the projected disposition. The totals still balance, but the
    # declared basis belongs to a personal build and cannot become a shipment.
    lab.sql("""ALTER VIEW brickvault.financial_opening_inventory RENAME TO real_valuation;
               CREATE VIEW brickvault.financial_opening_inventory AS
               SELECT edited.* FROM brickvault.real_valuation v
               CROSS JOIN LATERAL jsonb_populate_record(v, jsonb_build_object(
                   'shipped',v.shipped+v.consumed_units,'consumed_units',0,
                   'shipped_cost',v.shipped_cost+v.consumed_cost,'consumed_cost',0)) edited;
               GRANT SELECT ON brickvault.financial_opening_inventory TO bv_api""", lab.database, "bv_migrator")
    for route in (links.REPORT, f"financial-exports/positions?workspaceId={owner.lineage}"):
        require(owner.call(route, headers=CURRENT, expected=409)["code"] == "opening_valuation_incomplete")
    print("Verified personal use, exact declared costs, customer protection and empty project bin.",
          "Mixed receipt." if mixed else "Opening only.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-opening-personal-") as root:
        for mixed in ((True,) if args.workbench else (False, True)):
            with isolated_instance(Path(root), "mixed" if mixed else "opening", local_port(probe_listener)) as lab:
                verify(lab, mixed, args.workbench)
