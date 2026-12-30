"""Exercise opening admissions against the actual Workbench API in an empty lab."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from effect_boundary import assess, capture
from ledger import _apply_with_custody, local_port
from opening_stock import admit, preview
from values import require
from verify_batch import Browser, isolated_instance, probe_listener, signed_in, start, stop
from verify_opening_cost import _terms
from verify_opening_register import REGISTER, verify_pages, verify_register
from verify_opening_custody import example, opening_plan, snapshot

from verify import poll
from verify_add_part import ADD_PART, base_request, bin_with_capacity, save
from verify_bin_locks import LOCKS, lock
from verify_intake_receiving import item, purchase
from verify_intake_stations import unique_id, write
from verify_location_registry import detail
from verify_management_exports import download
from verify_receiving import post


def mixed(extra=1):
    bundle = example()
    lots = bundle["sources"]["inventory_items"]["rows"]
    places = bundle["sources"]["inventory_locations"]["rows"]
    for index in range(extra):
        lots.append(dict(lots[0], inventory_id=14 + index, quantity=2, bl_inventory_id=1014 + index))
        places.append(dict(places[0], inventory_location_id=35 + index, inventory_id=14 + index))
    return opening_plan(snapshot(bundle))


def rejects(sql, statement, constraint):
    require(sql(f"""
        CREATE TEMP TABLE rejection (name text);
        DO $check$
        DECLARE label text;
        BEGIN
            {statement};
            RAISE EXCEPTION 'Opening write should have been rejected';
        EXCEPTION WHEN check_violation THEN
            GET STACKED DIAGNOSTICS label = CONSTRAINT_NAME;
            INSERT INTO rejection VALUES(label);
        END $check$;
        SELECT name FROM rejection
    """) == constraint)


def insert(run_id, digest, change=""):
    return f"""
        WITH roster AS (
            SELECT jsonb_agg(to_jsonb(c) ORDER BY c.position_id) AS positions
            FROM brickvault.opening_stock_candidates c WHERE c.run_id='{run_id}'
        ), proposed AS (SELECT positions {change} AS body FROM roster)
        INSERT INTO brickvault.opening_stock_admissions(run_id,positions,reviewed_sha256)
        SELECT '{run_id}',body,{digest} FROM proposed
    """


def settle_setup(owner):
    # Reference commands enqueue durable work. Its acknowledgement and processing
    # receipt are ledger changes, so finish setup before comparing two samples.
    state = poll(lambda: owner.call("diagnostics"), lambda d: d["pendingJobs"] == 0)
    require(state["blockedJobs"] == 0 and state["completedJobs"] > 0)


def check_bin(owner, location, positions, quantity, receipt=None):
    opening = [p for p in positions if p["locationId"] == location]
    require(opening and sum(p["binQuantity"] for p in opening) + (2 if receipt else 0) == quantity)
    for suffix, name in (("", "layers"), ("/movements", "positions")):
        path = f"receiving/bins/{location}{suffix}"
        require(owner.call(path, expected=409)["code"] == "opening_stock_in_scope")
        require(owner.call(path + "?opening=false", expected=409)["code"] == "opening_stock_in_scope")
        path += "?opening=true&quarantine=true"
        require(owner.call(path, headers={"X-Workspace-Id": unique_id()}, expected=409)["code"] == "workspace_mismatch")
        result = owner.call(path)
        require(result["complete"] and result["location"]["id"] == location)
        require(result["physicalOnHand"] == quantity and result["openingInventory"] == opening)
        require(result["backedQuantity"] == 0 and result["unbackedQuantity"] == (2 if receipt else 0))
        require(result["freeToBackQuantity"] == (2 if receipt else 0))
        if receipt:
            row, = result[name]
            layer = row["layer"] if suffix else row
            require(layer["quantity"] == 2 and layer["placementId"] == receipt["placementId"])
            require(layer["receiptItemCostMinor"] is None)
        else:
            require(not result[name])
        if suffix:
            require(not result["movements"])


def project_route(owner, part):
    project = write(owner, "build-projects", 0, id=unique_id(), name="Training tower", priority=5,
                    notes="", archived=False, lines=[dict(catalogId=part, catalogRevision=1, quantity=9)])
    return f"build-projects/{project}/opening-stock?projectRevision=1&catalogId={part}&catalogRevision=1"


def project_review(owner, part, other, opening):
    route = project_route(owner, part)
    require(owner.call(route, headers={"X-Workspace-Id": unique_id()}, expected=409)["code"] == "workspace_mismatch")
    for invalid in (route.replace(part, other), route.replace("Revision=1", "Revision=2")):
        require(owner.call(invalid, expected=409)["code"] == "revision_conflict")
    headers = {"X-BrickVault-Project-Holds": "1"}
    before = owner.call("build-projects", headers=headers)["projects"]
    line, = before[0]["lines"]
    require((line["availableQuantity"], line["missingQuantity"], line["holds"]) == (2, 7, []))
    page = owner.call(route)
    require(page["complete"] and page["matchingPositions"] == len(opening) and page["nextAfter"] is None)
    ordered = sorted(opening, key=lambda row: row["positionId"])
    require([row["position"] for row in page["rows"]] == ordered)
    require(not any(row["archived"] for row in page["rows"]))
    rest = owner.call(route + "&after=" + ordered[0]["positionId"])
    require(rest["matchingPositions"] == len(opening) and rest["rows"] == page["rows"][1:])
    require(owner.call("build-projects", headers=headers)["projects"] == before)
    return route


def verify(lab, *, workbench=False):
    def sql(query):
        return lab.sql(query, lab.database, "bv_migrator")

    plan = mixed()
    run = plan["runs"][0]["run_id"]
    _apply_with_custody(lab, lab.database, plan, opening_cost=_terms(plan, "all_listed", "0.001"))
    owner = signed_in(Browser, lab)
    a = bin_with_capacity(owner, "A-01", 3)
    other = item(owner, "part", "Fiction-1", "External color number", 22)
    require(not preview(lab, run)["positions"])
    part = item(owner, "part", "Fiction-1", "Training plate", 2)
    # One missing destination keeps the entire split lot out of the proposal.
    require(preview(lab, run)["included"] == 2)
    b = bin_with_capacity(owner, "A-02", 1)
    spare = bin_with_capacity(owner, "SPARE", 9)
    first = preview(lab, run)
    require((first["included"], first["excluded"], len(first["positions"])) == (5, 2, 3))
    require(sum(p["recorded_cost"] for p in first["positions"]) == Decimal("0.005"))
    require([sum(p[key] for p in first["positions"]) for key in
             ("build_units", "customer_units", "unclaimed_units")] == [1, 1, 3])
    require(detail(owner, a)["bin"]["physicalQuantity"] == 0)
    require(not owner.call("inventory/positions")["rows"])
    digest = "encode(sha256(convert_to(body::text,'UTF8')),'hex')"
    valid = insert(run, digest)
    rejects(sql, insert(run, "'"+("0"*64)+"'"), "opening_stock_review")
    rejects(sql, insert(run, digest, "- 0"), "opening_stock_changed")
    rejects(sql, insert(run, digest, "|| positions"), "opening_stock_changed")
    rejects(sql, valid, "location_capacity_exceeded")
    require(sql("SELECT count(*) FROM brickvault.physical_stock_positions") == "0")
    owner.call("locations/capacities", "POST", dict(commandId=unique_id(), expectedRevision=2,
               locationId=a, pieceLimit=6, reason="Rechecked the training bin"))
    rejects(sql, insert(run, f"'{first['reviewed_sha256']}'"), "opening_stock_review")
    owner.call(LOCKS, "POST", lock(b, 0, other))
    rejects(sql, valid, "opening_stock_bin_lock")
    owner.call(LOCKS, "POST", lock(b, 1))
    second = preview(lab, run)
    reviewed = second["reviewed_sha256"]
    require(reviewed != first["reviewed_sha256"])
    settle_setup(owner)
    before = capture(lab)
    require(before["gates"]["active_jobs"] == 0)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: admit(lab, run, reviewed), range(2)))
    after = capture(lab)
    require(before["gates"]["opening_stock_admissions"] == 0 and after["gates"]["opening_stock_admissions"] == 1)
    admission = assess(before, after)
    require(admission["branch"] == "preserve" and admission["changed"] == ["opening_stock_admissions"])
    require(assess(after, capture(lab))["reasons"] == ["baseline_not_clear", "current_not_clear"])
    require(sql("SELECT count(*) FROM brickvault.opening_stock_admissions") == "1")
    for action in ("UPDATE brickvault.opening_stock_admissions SET positions=positions",
                   "DELETE FROM brickvault.opening_stock_admissions", "TRUNCATE brickvault.opening_stock_admissions"):
        rejects(sql, action, "immutable_opening_stock")
    require(sql("SELECT count(*) FROM brickvault.purchases") == "0")
    require(sql("SELECT count(*) FROM brickvault.offers") == "0")
    require(sql("SELECT count(*) FROM brickvault.deliveries") == "0")
    require(sql("SELECT sum(quantity),count(*) FROM brickvault.physical_stock_positions") == "5|3")
    measured = detail(owner, a)["bin"]
    require((measured["physicalQuantity"], measured["positionCount"]) == (4, 2))
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    route = f"{ADD_PART}/bins?catalogId={part}&catalogRevision=1&quantity=2"
    bins = owner.call(route)["bins"]
    require([r["location"]["id"] for r in bins] == [a, spare])
    require((bins[0]["matchingQuantity"], bins[0]["physicalQuantity"], bins[0]["remainingQuantity"]) == (4, 4, 2))
    for path in ("inventory/positions", f"receiving/bins/{a}", f"receiving/bins/{a}/movements",
                 f"receiving/bins/{a}/counts"):
        require(owner.call(path, expected=409)["code"] == "opening_stock_in_scope")
    # Valuation covers only the admitted positions, including held stock.
    report_path = "financials?from=2026-01-01&through=2026-01-02"
    opening = owner.call(report_path)
    rows = opening["openingInventory"]
    require(len(rows) == 3 and not opening["inventory"] and not opening["estimates"])
    require({r["positionId"] for r in rows} == {str(r["position_id"]) for r in first["positions"]})
    require([sum(p[key] for p in rows) for key in
             ("buildQuantity", "customerQuantity", "unclaimedQuantity", "shippedQuantity")] == [1, 1, 3, 0])
    require(sum(Decimal(p["remainingItemCost"]) for p in rows) == Decimal("0.005"))
    check_bin(owner, a, rows, 4)
    check_bin(owner, b, rows, 1)
    require("openingInventory" not in owner.call(f"receiving/bins/{spare}/movements?opening=true"))
    Browser(lab).call(f"receiving/bins/{a}/movements?opening=true", expected=401)
    request = dict(previewId=unique_id(), scope="matching", positionIds=[], q=None, itemType=None, locationId=a)
    require(owner.call("inventory/recounts/previews", "POST", request, expected=409)["code"] == "opening_stock_in_scope")
    require(owner.call(f"receiving/bins/{spare}")["complete"])
    require(owner.call(f"inventory/positions?locationId={spare}")["complete"])
    # Keep generated delivery references from randomly matching listing numbers in text searches.
    intake = dict(base_request(part, purchase(owner, "Independent test receipt", 3), a, "A-01"),
                  reference="Training carton")
    refusal = save(owner, intake, expected=409)
    require(refusal["code"] == "location_capacity_exceeded" and refusal["capacity"]["remainingQuantity"] == 2)
    saved = save(owner, dict(intake, quantity=2))
    report = owner.call(report_path)
    receipt, = report["inventory"]
    require((receipt["purchaseId"], receipt["openQuantity"]) == (saved["purchaseId"], 2))
    require(report["openingInventory"] == rows)
    check_bin(owner, a, rows, 6, saved)
    Browser(lab).call(REGISTER, expected=401)
    verify_register(owner, rows, saved, a, b, spare, part, other)
    project_path = project_review(owner, part, other, rows)
    Browser(lab).call(project_path, expected=401)
    if workbench:
        from verify import run_workbench_tests
        settle_setup(owner)
        before = capture(lab)
        run_workbench_tests(lab, "opening-bins")
        require(assess(before, capture(lab))["reasons"] == ["baseline_not_clear", "current_not_clear"])
        check_bin(owner, a, rows, 6, saved)
        return
    exported = download(owner, "positions")
    require(len(exported) == 4 and all(r["catalog_details_available"] == "true" for r in exported))
    native, = [r for r in exported if r["origin"] == "receipt"]
    require(native["purchase_id"] == saved["purchaseId"] and native["bin_units"] == "2")
    require(native["opening_run_id"] == native["opening_inventory_id"] == "")
    migrated = [r for r in exported if r["origin"] == "opening"]
    require({r["position_id"] for r in migrated} == {r["positionId"] for r in rows})
    require(sum(Decimal(r["known_item_basis_minor"]) for r in migrated) == Decimal("0.5"))
    require(sum(int(r["bin_units"]) for r in exported if r["location_id"] == a) == 6)
    # Reopen the same count by either saved identifier, without first knowing
    # its position. A workspace-wide or bin-wide count is still incomplete.
    sent, count = post(owner, "receiving/counts", saved["purchaseRevision"], purchaseId=saved["purchaseId"],
                       positionId=saved["placementId"], locationId=a, confirmedLocationCode="A-01",
                       countedQuantity=2, reason="Witnessed the new delivery separately")
    counts = f"receiving/bins/{a}/counts"
    for selector in ("observationId=" + count["entityId"], "commandId=" + sent["commandId"]):
        exact = owner.call(counts + "?" + selector)
        observation, = exact["observations"]
        require(exact["complete"] and observation["id"] == count["entityId"])
        require(exact["positionId"] == saved["placementId"] and len(exact["positions"]) == 1)
    require(owner.call(counts, expected=409)["code"] == "opening_stock_in_scope")
    require([r["location"]["id"] for r in owner.call(route)["bins"]] == [spare])
    archive = dict(commandId=unique_id(), locationId=a, expectedRevision=3, confirmedLabel="A-01",
                   reason="Training bin retired", expectedPhysicalQuantity=2, expectedPositionCount=1)
    require(owner.call("locations/archives", "POST", archive, expected=409)["code"] == "location_archive_stock_changed")
    owner.call("locations/archives", "POST", dict(archive, commandId=unique_id(),
               expectedPhysicalQuantity=6, expectedPositionCount=3))
    archived = owner.call(project_path)["rows"]
    require(len(archived) == 3 and all(row["archived"] == (row["position"]["locationId"] == a) for row in archived))
    admit(lab, run, reviewed)
    require(sql("SELECT origin,sum(quantity) FROM brickvault.physical_stock_positions GROUP BY origin ORDER BY origin")
            == "opening|5\nreceipt|2")

    check_bin(owner, a, rows, 6, saved)
    require([{k: v for k, v in r.items() if k != "snapshot_utc"} for r in download(owner, "positions")] ==
            [{k: v for k, v in r.items() if k != "snapshot_utc"} for r in exported])
    owner.call("catalog", "POST", dict(commandId=unique_id(), id=part, expectedRevision=1, itemType="part",
               itemNumber="Fiction-1", variant=None, name="Training plate", colorId=2, colorState="known",
               condition="used", completeness="complete", source="Fictional intake catalog",
               license="restricted", mapping="confirmed"), expected=(200, 201))
    require(owner.call(project_path, expected=409)["code"] == "revision_conflict")
    verify_pages(owner, rows, saved, q="Fiction-1")
    require(owner.call(REGISTER + "&q=Training%20plate")["opening"]["matchingPositions"] == 0)
    redacted = download(owner, "positions")
    require(len(redacted) == 4 and all(r["catalog_id"] == part and r["catalog_details_available"] == "false"
                                      for r in redacted))
    require(all(r["item_number"] == r["condition"] == r["color_id"] == "" for r in redacted))
    csv_path = f"financial-exports/positions?workspaceId={owner.lineage}"

    # Simulate a projection dropping a row or misstating cost in this disposable
    # database. A partial report must not be presented as the complete valuation.
    sql("""ALTER VIEW brickvault.financial_opening_inventory RENAME TO complete_inventory;
           CREATE VIEW brickvault.financial_opening_inventory AS
               SELECT * FROM brickvault.complete_inventory ORDER BY position_id LIMIT 2;
           GRANT SELECT ON brickvault.financial_opening_inventory TO bv_api""")
    require(owner.call(report_path, expected=409)["code"] == "opening_valuation_incomplete")
    require(owner.call(csv_path, expected=409)["code"] == "opening_valuation_incomplete")
    require(owner.call(REGISTER + "&q=absent", expected=409)["code"] == "opening_valuation_incomplete")
    sql("""CREATE OR REPLACE VIEW brickvault.financial_opening_inventory AS
           SELECT run_id,position_id,location_id,code,listing,item_number,color_id,condition_code,currency,
                  quantity,on_hand,shipped,build_units,customer_units,unclaimed_units,unit_cost,recorded_cost,
                  on_hand_cost+0.001 AS on_hand_cost,shipped_cost
           FROM brickvault.complete_inventory""")
    require(owner.call(report_path, expected=409)["code"] == "opening_valuation_incomplete")
    require(owner.call(csv_path, expected=409)["code"] == "opening_valuation_incomplete")
    require(owner.call(REGISTER + "&limit=1", expected=409)["code"] == "opening_valuation_incomplete")
    for path in (f"receiving/bins/{a}", f"receiving/bins/{a}/movements"):
        require(owner.call(path + "?opening=true", expected=409)["code"] == "opening_valuation_incomplete")


def project_pages(lab):
    plan = mixed(extra=25)
    run = plan["runs"][0]["run_id"]
    _apply_with_custody(lab, lab.database, plan, opening_cost=_terms(plan, "all_listed", "0.001"))
    owner = signed_in(Browser, lab)
    bin_with_capacity(owner, "A-01", 52)
    bin_with_capacity(owner, "A-02", 1)
    part = item(owner, "part", "Fiction-1", "Training plate", 2)
    proposal = preview(lab, run)
    admit(lab, run, proposal["reviewed_sha256"])
    route = project_route(owner, part)
    first = owner.call(route)
    require(first["matchingPositions"] == 27 and len(first["rows"]) == 25)
    require(first["nextAfter"] == first["rows"][-1]["position"]["positionId"])
    last = owner.call(route + "&after=" + first["nextAfter"])
    require(last["matchingPositions"] == 27 and len(last["rows"]) == 2 and last["nextAfter"] is None)
    require([r["position"]["positionId"] for r in first["rows"] + last["rows"]] ==
            sorted(str(p["position_id"]) for p in proposal["positions"]))
    # A missing valuation on page two invalidates page one too.
    lab.sql("""ALTER VIEW brickvault.financial_opening_inventory RENAME TO complete_inventory;
               CREATE VIEW brickvault.financial_opening_inventory AS
                   SELECT * FROM brickvault.complete_inventory ORDER BY position_id LIMIT 26;
               GRANT SELECT ON brickvault.financial_opening_inventory TO bv_api""", lab.database, "bv_migrator")
    require(owner.call(route, expected=409)["code"] == "opening_valuation_incomplete")
    # Keep every valid valuation and add a mismatched twin of one selected position.
    lab.sql("""CREATE OR REPLACE VIEW brickvault.financial_opening_inventory AS
               SELECT * FROM brickvault.complete_inventory UNION ALL
               (SELECT run_id,position_id,location_id,code,listing,item_number,color_id+1,condition_code,currency,
                       quantity,on_hand,shipped,build_units,customer_units,unclaimed_units,unit_cost,recorded_cost,
                       on_hand_cost,shipped_cost
                FROM brickvault.complete_inventory ORDER BY position_id LIMIT 1)""", lab.database, "bv_migrator")
    require(owner.call(route, expected=409)["code"] == "opening_valuation_incomplete")


def race(lab):
    # Either writer can take the last space. A part receipt has its own
    # transaction and must contend with the entire two-bin opening.
    plan = mixed()
    run = plan["runs"][0]["run_id"]
    _apply_with_custody(lab, lab.database, plan, opening_cost=_terms(plan, "all_listed", "0.001"))
    owner = signed_in(Browser, lab)
    a = bin_with_capacity(owner, "A-01", 5)
    b = bin_with_capacity(owner, "A-02", 1)
    part = item(owner, "part", "Fiction-1", "Training plate", 2)
    intake = base_request(part, purchase(owner, "Concurrent test receipt", 2), a, "A-01")
    receipt = preview(lab, run)
    statement = insert(run, f"'{receipt['reviewed_sha256']}'")
    with ThreadPoolExecutor(2) as pool:
        opening = pool.submit(lab.sql, f"""
            CREATE TEMP TABLE verdict(name text);
            DO $attempt$
            DECLARE label text;
            BEGIN
                {statement};
                INSERT INTO verdict VALUES('admitted');
            EXCEPTION WHEN check_violation THEN
                GET STACKED DIAGNOSTICS label = CONSTRAINT_NAME;
                INSERT INTO verdict VALUES(label);
            END $attempt$;
            SELECT name FROM verdict
        """, lab.database, "bv_migrator")
        receiving = save(owner, dict(intake, quantity=2), expected=(200, 409))
        outcome = (opening.result(), receiving.get("code"))
    actual = [detail(owner, bin_id)["bin"]["physicalQuantity"] for bin_id in (a, b)]
    if outcome == ("admitted", "location_capacity_exceeded"):
        require(actual == [4, 1])
    else:
        require(outcome == ("location_capacity_exceeded", None) and "deliveryId" in receiving)
        require(actual == [2, 0])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-m8-stock-") as root:
        with isolated_instance(Path(root), "admission", local_port(probe_listener)) as instance:
            verify(instance, workbench=args.workbench)
        if not args.workbench:
            with isolated_instance(Path(root), "concurrent", local_port(probe_listener)) as peer:
                race(peer)
            with isolated_instance(Path(root), "project-pages", local_port(probe_listener)) as projects:
                project_pages(projects)
    if args.workbench:
        print("Mixed receipt and opening bin inspection verified in Workbench.")
    else:
        print("Mixed inventory search reconciled receipt and opening pages.")
        print("Mixed bin positions matched opening valuation and independent receipt quantities.")
        print("Reviewed opening stock, protected custody, mixed capacity and archive confirmed.")
