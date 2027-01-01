"""Qualify read-only finished draft comparison against a built release and loopback simulator."""

from decimal import Decimal
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from inventory_simulator import BOXED, PATH, provider_lot
from publication_simulator import PublicationStore
from recovery import row_signatures
from verify_customer_demand import write
from verify_focused import isolated_instance
from verify_lot_ownership import LOTS, STOCK, command as bind_command, selection, signed_in
from verify_market_observations import observe
from verify_pooled_offers import CAPABILITIES
from verify_publication import simulator


ITEM = "TRAIN-COMPARE-1"
BIN = "BUILD-COMPARE-1"
LOT = 41821
PRICE = 1950
CONTENTS = dict(includesBox=True, includesInstructions=False)
HEADERS = {**CAPABILITIES, "X-BrickVault-Project-Holds": "1", "X-BrickVault-Project-Workflow": "1",
           "X-BrickVault-Project-Custody": "1", "X-BrickVault-Project-Use": "1", "X-BrickVault-Finished-Stock": "1",
           "X-BrickVault-Finished-Inspections": "1", "X-BrickVault-Finished-Drafts": "1"}
FACTS = (*STOCK, "commands", "project_outputs", "current_project_outputs", "project_output_inspections",
         "finished_draft_events", "sim_lot_bindings", "sim_lot_binding_retirements", "sim_publication_intents",
         "sim_publication_events", "sim_publication_reads", "sim_inventory_reconciliation_requests",
         "physical_stock_positions")


def make_id():
    return str(uuid4())


def catalog(owner, kind, number):
    return write(owner, "catalog", 0, itemType=kind, itemNumber=number, name="Fictional train assembly", variant=None,
                 colorId=7 if kind == "part" else None, colorState="known" if kind == "part" else "not-applicable",
                 condition="used", completeness="complete", source="Training catalog", license="operator-owned",
                 mapping="confirmed")["entityId"]


def receive(owner, item, code, **contents):
    location = write(owner, "locations", 0, code=code, name="Fictional stock shelf")["entityId"]
    purchase = write(owner, "receiving/purchases", 0, reference=code, source="Fictional seller", currency="USD",
                     orderedQuantity=1, pendingChargeMinor=None)["entityId"]
    delivery = write(owner, "receiving/deliveries", 1, purchaseId=purchase, catalogId=item, quantity=1,
                     reference=code, itemCostMinor=300, **contents)["entityId"]
    placement = write(owner, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=item,
                      locationId=location, confirmedLocationCode=code, quantity=1, **contents)
    return location, purchase, placement


def build_draft(owner):
    part = catalog(owner, "part", "TRAIN-BRACKET-1")
    item = catalog(owner, "set", ITEM)
    source, purchase, placement = receive(owner, part, "SOURCE-COMPARE-1")
    location = write(owner, "locations", 0, code=BIN, name="Fictional build shelf")["entityId"]
    project, position, offer = (make_id() for _ in range(3))
    name = "Training train assembly"
    owner.call("build-projects", "POST", dict(commandId=make_id(), id=project, expectedRevision=0, name=name,
               priority=5, notes="", archived=False, workflow=dict(status="in-progress", permanentUse="resale"),
               lines=[dict(catalogId=part, catalogRevision=1, quantity=1)]), headers=HEADERS, expected=(200, 201))
    hold = write(owner, "receiving/holds", placement["revision"], purchaseId=purchase, positionId=placement["entityId"],
                 locationId=source, confirmedLocationCode="SOURCE-COMPARE-1", quantity=1, purpose=name,
                 reason="Reserve the inspected bracket", project=dict(id=project, revision=1))
    write(owner, "build-projects/custody", hold["revision"], projectId=project, projectRevision=1,
          purchaseId=purchase, holdId=hold["entityId"], sourcePlacementId=placement["entityId"], sourceLocationId=source,
          confirmedSourceLocationCode="SOURCE-COMPARE-1", destinationLocationId=location,
          confirmedDestinationLocationCode=BIN, quantity=1, action="checkout", inspected=False)
    plan, = owner.call("build-projects", headers=HEADERS)["projects"]
    checked_out, = plan["lines"][0]["holds"]
    assert checked_out["credited"] and checked_out["checkedOut"] and checked_out["locationId"] == location
    output = dict(catalogId=item, catalogRevision=1, locationId=location, confirmedLocationCode=BIN, setContents=CONTENTS)
    owner.call("build-projects/use", "POST", dict(commandId=position, projectId=project, projectRevision=1,
               confirmed=True, inputs=[dict(holdId=checked_out["holdId"], positionId=checked_out["positionId"],
               purchaseId=purchase, expectedRevision=checked_out["purchaseRevision"], locationId=location,
               confirmedLocationCode=BIN, quantity=1)], output=output), headers=HEADERS, expected=(200, 201))
    draft = dict(commandId=offer, positionId=position, action="create", expectedRevision=1, expectedInspectionVersion=0,
                 expectedDraftVersion=0, offerId=offer, currency="USD", unitPriceMinor=PRICE,
                 reason="Reviewed the exact finished set", confirmed=True, **output)
    return project, draft


def show_lot(store, scope="Y", **changes):
    with store.lock:
        store.lots[LOT] = dict(provider_lot(LOT, ITEM, "Fictional train", BOXED, 1, "19.5000", scope),
                               provider_scope=scope, **changes)


def ledger(instance):
    # Worker status may change independently. A comparison must not enqueue anything.
    return (row_signatures(instance, instance.database, FACTS),
            instance.sql("SELECT command_id FROM brickvault.jobs ORDER BY command_id"))


def verify(instance, owner, store, port):
    project, draft = build_draft(owner)
    position = draft["positionId"]

    def route(offer):
        return f"finished-drafts/{position}/comparison?offerId={offer}&inventoryId={LOT}"

    def sweep(status="complete"):
        attempt = observe(instance, port, make_id())
        assert attempt["status"] == status and [scope["scope"] for scope in attempt["scopes"]] == ["Y", "S"], attempt
        return attempt

    def compare(issues, *, attempt=None, observed=False, inspection=0, expected=200, match_issues=True):
        with store.lock:
            wire_before = list(store.requests)
        report = owner.call(route(draft["offerId"]), headers=HEADERS, expected=expected)
        with store.lock:
            assert store.requests == wire_before, "Comparison contacted the simulator"
        if expected != 200:
            assert report["code"] == "finished_draft_conflict", report
            return report
        assert report["source"] == "bricklink-simulator" and report["asOf"], report
        expected_versions = (draft["expectedDraftVersion"] + 1, 1, inspection)
        assert (report["positionId"], report["projectId"], report["offerId"]) == (position, project, draft["offerId"]), report
        assert (report["draftVersion"], report["stockRevision"], report["inspectionVersion"]) == expected_versions, report
        assert all(report[key] == draft[key] for key in ("catalogId", "catalogRevision", "locationId", "currency",
                                                        "unitPriceMinor", "setContents")), report
        assert report["inventoryId"] == str(LOT) and report.get("attempt") == attempt, report
        assert (report.get("lot") is not None) == observed, report
        actual_issues = set(report["issues"])
        assert (actual_issues == issues if match_issues else issues <= actual_issues), report
        assert {"selectionToken", "bindingToken", "ready"}.isdisjoint(report), report
        return report

    receipt = owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    assert receipt["entityId"] == position and receipt["revision"] == 1, receipt
    before = ledger(instance)
    absent = compare({"no_sweep"})
    assert absent["owners"] == [], absent
    show_lot(store)
    current = sweep()
    basic = {"set_contents_unverified", "description_review_required"}
    match = compare(basic, attempt=current, observed=True)
    seen = match["lot"]
    assert (seen["itemType"], seen["itemNumber"], seen["condition"], seen["scope"], seen["quantity"],
            seen["description"], Decimal(seen["unitPrice"])) == ("SET", ITEM, "U", "Y", 1, BOXED, Decimal("19.50")), seen
    assert match["owners"] == [] and {"setContents", "includesBox", "includesInstructions", "remarks"}.isdisjoint(seen), match

    with store.lock:
        del store.lots[LOT]
    compare({"lot_not_observed"}, attempt=sweep())
    show_lot(store, "S", quantity=2, unit_price="21.75", new_or_used="N")
    wrong = compare({"stockroom_only", "quantity_mismatch", "unit_price_mismatch", "catalog_identity_mismatch"},
                    attempt=sweep(), observed=True, match_issues=False)
    assert wrong["lot"]["stockRoomId"] == "A" and wrong["lot"]["quantity"] == 2, wrong
    show_lot(store, unit_price=None, description="")
    unknown = compare({"set_contents_unverified", "observed_price_unknown"}, attempt=sweep(), observed=True)
    assert unknown["lot"].get("unitPrice") is None and unknown["lot"]["description"] == "", unknown
    assert ledger(instance) == before

    show_lot(store)
    previous = sweep()
    count = dict(commandId=make_id(), positionId=position, expectedRevision=1, expectedInspectionVersion=0,
                 locationId=draft["locationId"], confirmedLocationCode=BIN, countedQuantity=1, assessment="match",
                 observedContents=CONTENTS, reason="Rechecked the complete train and its box", closeReview=False)
    owner.call("finished-inspections", "POST", count, headers=HEADERS, expected=(200, 201))
    before = ledger(instance)
    compare({"sweep_predates_item"}, attempt=previous, inspection=1)
    current = sweep()
    compare(basic, attempt=current, observed=True, inspection=1)
    assert ledger(instance) == before

    # Another receipt's active or retired ownership is evidence, never authority to bind this draft.
    contents = dict(setContents=CONTENTS)
    _, purchase, placement = receive(owner, draft["catalogId"], "OFFER-COMPARE-1", **contents)
    other = write(owner, "receiving/offers", placement["revision"], purchaseId=purchase, catalogId=draft["catalogId"],
                  currency="USD", unitPriceMinor=PRICE, backing=[dict(placementId=placement["entityId"], quantity=1)],
                  **contents)["entityId"]
    selected = selection(owner, str(LOT), other)
    assert selected["reasons"] == [], selected
    owner.call(LOTS + "/bind", "POST", bind_command(selected, other, CONTENTS), expected=(200, 201))
    binding, = selection(owner, str(LOT), other)["bindings"]
    before = ledger(instance)
    active = compare(basic | {"lot_already_bound", "lot_has_other_owner"}, attempt=current, observed=True, inspection=1)
    active_owner, = active["owners"]
    assert (active_owner["offerId"], active_owner["effectiveAt"], active_owner.get("retiredAt")) == (
        other, binding["effectiveAt"], None), active
    assert ledger(instance) == before
    owner.call(LOTS + "/retire", "POST", dict(commandId=make_id(), bindingId=binding["id"], reason="End training ownership"),
               expected=(200, 201))
    retired, = selection(owner, str(LOT), other)["bindings"]
    before = ledger(instance)
    result = compare(basic | {"lot_has_other_owner"}, attempt=current, observed=True, inspection=1)
    assert result["owners"] == [dict(offerId=other, effectiveAt=binding["effectiveAt"], retiredAt=retired["retiredAt"])], result
    assert retired["retiredAt"] and ledger(instance) == before

    owner.call("finished-drafts", "POST", dict(draft, commandId=make_id(), action="withdraw", expectedDraftVersion=1,
               expectedInspectionVersion=1), headers=HEADERS, expected=(200, 201))
    before = ledger(instance)
    compare(set(), expected=409)
    assert ledger(instance) == before

    # A sweep current for the previous draft predates the replacement draft.
    replacement = make_id()
    draft = dict(draft, commandId=replacement, offerId=replacement, expectedDraftVersion=2, expectedInspectionVersion=1)
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    before = ledger(instance)
    stale = compare({"sweep_predates_item"}, attempt=current, inspection=1, match_issues=False)
    assert "lot_not_observed" not in stale["issues"], stale

    # A failed stockroom read starts the admission cooldown. Keep it last and
    # prove the preceding complete read cannot stand in for the latest attempt.
    retired_issues = basic | {"lot_has_other_owner"}
    compare(retired_issues, attempt=sweep(), observed=True, inspection=1)
    with store.lock:
        store.read_failure = True
    partial = sweep("incomplete")
    assert [scope["status"] for scope in partial["scopes"]] == ["read", "failed"], partial
    compare({"incomplete_sweep", "lot_has_other_owner"}, attempt=partial, inspection=1)
    assert ledger(instance) == before
    with store.lock:
        assert store.requests and all(method == "GET" and target in (f"{PATH}?status=Y", f"{PATH}?status=S")
                                      and peer == "127.0.0.1" for method, target, _, peer in store.requests)


def qualify_finished_comparison(lab, port, browser):
    store = PublicationStore()
    with simulator(store) as simulator_port, isolated_instance(lab, "finished-comparison", port) as instance:
        verify(instance, signed_in(browser, instance), store, simulator_port)
    print("Verified current, stale, absent and incomplete finished draft comparisons without changing stock, ownership or jobs.")


if __name__ == "__main__":
    from instance import probe_listener
    from verify import Browser
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "migration"))
    from rehearsal import local_port

    with TemporaryDirectory(prefix="bv-finished-comparison-") as root:
        qualify_finished_comparison(Path(root), local_port(probe_listener), Browser)
