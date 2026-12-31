"""Reserve and release opening units for a build in a fictional store and a disposable V2 instance."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import verify_opening_freeze as market
import verify_project_opening_links as links
from verify_opening_reservations import session
from values import require
from verify_opening_counts import closure, history, observation, post
from verify_opening_stock import (Browser, assess, capture, isolated_instance, local_port, probe_listener,
                                  settle_setup, signed_in, start, stop, unique_id)

COMMAND = "build-projects/opening-reservations"
HEADERS = {**links.HEADERS, "X-BrickVault-Project-Opening-Reservations": "1"}


def fixture(lab, *, workbench=False):
    owner, _, _, part, _ = market.setup(lab, second_bin_units=2)
    tower = links.write(owner, "build-projects", 0, id=unique_id(), name="Training tower", priority=5,
                        notes="", archived=False, workflow=dict(status="planned", permanentUse="resale"),
                        lines=[dict(catalogId=part, catalogRevision=1, quantity=3)])
    bridge = None if workbench else links.project(owner, part, "Training bridge", 2)
    settle_setup(owner)
    orders = market.SimulatedOrders()
    orders.filed.clear()
    market.record(orders, 501, 1, 3, filed=False)
    return owner, tower, bridge, part, orders, market.Market()


def observe(lab, owner, orders, store, scope, *, first=False, color=2, units=3, revision=1, failed=False):
    # Expose the same exact listing under different provider states. A provider
    # balance is never a second source of physical units.
    lot = market.provider_lot(999, "Fiction-1", "Fictional plate", "Training", 2, "4.0000", scope)
    lot["item"]["type"] = "PART"
    lot.update(provider_scope=scope, color_id=color, completeness=None)
    with store.lock:
        store.lots = {999: lot} if scope else {}
        store.read_failure = failed
    with market.running_simulator(orders) as port, market.simulator(store) as inventory_port:
        market.discover(lab, owner, orders, port, filed=False)
        market.read_order(lab, owner, orders, port, 501, revision, units, "accepted" if first else "unchanged")
        key = unique_id()
        offset = len(store.requests)
        result = market.observe(lab, inventory_port, key)
        store.check_reads(offset)
        require(result["status"] == ("incomplete" if failed else "complete"))
        lots = market.detail(owner, key)["lots"]
        if not failed and scope:
            row, = lots
            require((row["inventoryId"], row["scope"], row["isStockRoom"], row["colorId"]) ==
                    ("999", scope, scope == "S", color))
        else:
            require(not lots)
    require(all(request[0] == "GET" for request in store.requests + orders.requests))


def stock(owner, tower, part, *, ready=True):
    route = links.route(tower, part).replace("opening-holds", "opening-stock")
    page = owner.call(route, headers=HEADERS)
    require(page["complete"] and len(page["rows"]) == 2)
    first, second = sorted(page["rows"], key=lambda row: row["position"]["binCode"])
    require("reservationProof" not in first and ("reservationProof" in second) == ready)
    if ready:
        require("expiresAt" in second["reservationProof"] and not second["demandReview"])
    return second


def hold(row, tower, part, quantity=2):
    position = row["position"]
    key = unique_id()
    return dict(commandId=key, holdId=key, expectedRevision=0, action="hold", projectId=tower, projectRevision=1,
                catalogId=part, catalogRevision=1, quantity=quantity, confirmedBinCode=position["binCode"],
                reason="Reserve verified training pieces", reviewToken=row["reservationProof"]["reviewToken"],
                **{k: position[k] for k in ("runId", "positionId", "locationId", "inventoryId")})


def release(command, quantity, revision):
    return dict(command, commandId=unique_id(), expectedRevision=revision, action="release", reviewToken=None,
                quantity=quantity, reason="Release selected pieces after checking the bin")


def requirement(owner, project):
    plan, = [p for p in owner.call("build-projects", headers=HEADERS)["projects"] if p["id"] == project]
    line, = plan["lines"]
    return line


def assert_ledger(owner, reserved):
    rows = owner.call(links.REPORT)["openingInventory"]
    require(sum(Decimal(row["remainingItemCost"]) for row in rows) == Decimal("0.006"))
    require([sum(p[key] for p in rows) for key in ("customerQuantity", "buildQuantity", "unclaimedQuantity")] ==
            [3, 1 + reserved, 2 - reserved])


def proof(owner, body, saved):
    route = f"build-projects/{body['projectId']}/opening-reservations/{body['commandId']}"
    evidence = owner.call(route, headers=HEADERS)
    require(evidence["command"] == body and evidence["receipt"] == saved)
    require(saved["entityId"] == body["holdId"] and saved["revision"] == body["expectedRevision"] + 1)
    require(owner.call(COMMAND, "POST", body) == saved)


def under_buyer_lock(lab, owner, route, body):
    # A buyer release already owns the order/allocation locks when it asks for
    # the same project. An opening writer waiting for that buyer cannot own it.
    with session(lab, "bv_cluster_admin") as sql, ThreadPoolExecutor(1) as pool:
        sql.stdin.write("BEGIN; SELECT pg_advisory_xact_lock(471139,65); SELECT pg_backend_pid();\n")
        sql.stdin.flush()
        sql.stdout.readline()
        pid = int(sql.stdout.readline())
        try:
            posting = pool.submit(owner.call, route, "POST", body)
            end = monotonic() + 7
            while lab.sql(f"""SELECT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory'
                          AND classid=471139 AND objid=65 AND NOT granted AND {pid}=ANY(pg_blocking_pids(pid)))""",
                          lab.database) != "t":
                require(not posting.done() and monotonic() < end)
                sleep(.04)
            sql.stdin.write(f"SELECT pg_try_advisory_xact_lock(8503,hashtext('{body['projectId']}'));\n")
            sql.stdin.flush()
            require(sql.stdout.readline().strip() == "t")
        finally:
            sql.stdin.write("ROLLBACK;\n")
            sql.stdin.close()
            require(sql.wait(timeout=5) == 0)
        return posting.result(timeout=10)


def material_basis(owner, project, quantity, *, mixed=False, credited=True):
    path = f"build-projects/{project}/material-costs?revision=1"
    owner.call(path, expected=426)
    costs = owner.call(path + "&saleCurrency=USD&saleMinor=1000", headers=HEADERS)
    require(len(costs["receipts"]) == int(mixed))
    declared, = costs["openingMaterials"]
    hold, = requirement(owner, project)["openingReservations"]
    require(declared == dict(holdId=hold["holdId"], revision=hold["revision"], quantity=quantity,
                             currency="USD", credited=credited, itemCostMinor=f"0.{quantity}"))
    split = costs["resale"]
    require(split["unallocatedMinor"] == 1000 and split["purchases"] == [] and split["reason"] != "allocated")


def verify(lab, workbench):
    owner, tower, bridge, part, orders, store = fixture(lab, workbench=workbench)
    args = lab, owner, orders, store

    def read(ready=True):
        return stock(owner, tower, part, ready=ready)

    if workbench:
        observe(*args, "S", first=True)
        observe(*args, "S")
        read()
        from verify import run_workbench_tests
        run_workbench_tests(lab, "opening-reservations-project")
        assert_ledger(owner, 0)
        require("openingReservations" not in requirement(owner, tower))
        return

    assert_ledger(owner, 0)
    read(False)
    for i, (scope, color) in enumerate((("Y", 2), ("Y", 2), ("", 2), ("", 2), ("S", 3), ("S", 3), ("S", 2))):
        observe(*args, scope, color=color, first=i == 0)
        read(False)
    observe(*args, "S")
    row = read()
    require(row["position"]["unclaimedQuantity"] == 2)
    choice = hold(row, tower, part)
    require("reservationProof" not in next(r for r in owner.call(links.route(tower, part).replace(
        "opening-holds", "opening-stock"))["rows"] if r["position"]["binCode"] == "A-02"))
    Browser(lab).call(COMMAND, "POST", choice, expected=401)
    owner.call(COMMAND, "POST", choice, headers={"X-Workspace-Id": unique_id()}, expected=409)
    for change in (dict(holdId=unique_id()), dict(expectedRevision=1), dict(reason=""), dict(quantity=0),
                   dict(reviewToken=None), dict(reviewToken="anything")):
        owner.call(COMMAND, "POST", dict(choice, **change), expected=400)
    for change in (dict(confirmedBinCode="A-01"), dict(projectRevision=2), dict(catalogRevision=2),
                   dict(locationId=unique_id()), dict(inventoryId="998"), dict(reviewToken="0" * 64), dict(quantity=3)):
        owner.call(COMMAND, "POST", dict(choice, **change), expected=409)

    # Even a fresh selection is stale after a new count on another bin of this listing.
    legacy, = owner.call(links.route(tower, part))["rows"]
    bin_one = history(legacy)
    post(owner, observation(owner.call(bin_one), 3))
    read(False)
    post(owner, observation(owner.call(bin_one), 4))
    post(owner, closure(owner.call(bin_one)))
    owner.call(COMMAND, "POST", choice, expected=409)
    choice = hold(read(), tower, part)
    peer = signed_in(Browser, lab)
    baseline = capture(lab)
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(lambda actor: actor.call(COMMAND, "POST", choice), (owner, peer))
    require(a == b)
    proof(owner, choice, a)
    change = assess(baseline, capture(lab))
    require(change["branch"] == "preserve" and set(change["changed"]) ==
            {"commands", "audit", "project_opening_reservations"})
    require(owner.call(COMMAND, "POST", dict(choice, reason="Changed"), expected=409)["code"] == "command_mismatch")
    owner.call(f"build-projects/{bridge}/opening-reservations/{choice['commandId']}", expected=404)
    require(owner.call("build-projects", headers=links.HEADERS, expected=426)["code"] == "project_opening_upgrade_required")
    line = requirement(owner, tower)
    require(line["missingQuantity"] == 1 and line["openingClaimQuantity"] == 1 and not line["holds"])
    reservation, = line["openingReservations"]
    require(reservation["remainingQuantity"] == 2 and reservation["credited"] and reservation["holdId"] == a["entityId"])
    require(requirement(peer, bridge)["missingQuantity"] == 2)
    assert_ledger(owner, 2)
    material_basis(owner, tower, 2)
    read(False)
    for change in (dict(projectId=bridge), dict(quantity=3), dict(expectedRevision=2), dict(confirmedBinCode="A-01")):
        owner.call(COMMAND, "POST", dict(release(choice, 1, 1), **change), expected=409)
    for archive, quantity, status in ((True, 3, "planned"), (False, 1, "planned"), (False, 3, "completed")):
        edit = dict(commandId=unique_id(), id=tower, expectedRevision=1, name="Training tower", notes="",
                    priority=5, workflow=dict(status=status, permanentUse="undecided"), archived=archive,
                    lines=[dict(catalogId=part, catalogRevision=1, quantity=quantity)])
        owner.call("build-projects", "POST", edit, expected=409)

    # The original protected claim and the new hold coexist and share the plan ceiling.
    under_buyer_lock(lab, owner, links.COMMAND, links.decision(legacy, tower, part))
    require(requirement(owner, tower)["linkedOpeningQuantity"] == 1)
    partial = release(choice, 1, 1)
    part_receipt = under_buyer_lock(lab, owner, COMMAND, partial)
    require(requirement(owner, tower)["missingQuantity"] == 2)
    assert_ledger(owner, 1)
    stop(lab)
    start(lab)
    owner, peer = (signed_in(Browser, lab) for _ in range(2))
    args = lab, owner, orders, store
    proof(owner, choice, a)
    proof(owner, partial, part_receipt)
    owner.call(COMMAND, "POST", release(choice, 1, 1), expected=409)
    target = history(choice)
    post(owner, observation(owner.call(target), 1))
    require(not requirement(owner, tower)["openingReservations"][0]["credited"])
    require(requirement(owner, tower)["missingQuantity"] == 3)
    material_basis(owner, tower, 1, credited=False)
    owner.call(COMMAND, "POST", release(choice, 1, 2), expected=409)
    post(owner, observation(owner.call(target), 2))
    post(owner, closure(owner.call(target)))
    require(requirement(owner, tower)["openingReservations"][0]["credited"])
    last = release(choice, 1, 2)
    proof(owner, last, owner.call(COMMAND, "POST", last))
    assert_ledger(owner, 0)
    require("openingReservations" not in requirement(owner, tower))
    stale = hold(read(), tower, part, 1)
    proof(owner, stale, under_buyer_lock(lab, owner, COMMAND, stale))
    undo = release(stale, 1, 1)
    proof(owner, undo, owner.call(COMMAND, "POST", undo))
    same = unique_id()
    owner.call(COMMAND, "POST", dict(stale, holdId=same, commandId=same), expected=409)

    # Two projects compete for the same pair. Exactly one can claim it.
    row = read()
    left, right = hold(row, tower, part), hold(row, bridge, part)
    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(owner.call, COMMAND, "POST", left, expected=(200, 409))
        two = pool.submit(peer.call, COMMAND, "POST", right, expected=(200, 409))
        results = [one.result(), two.result()]
    require(sum("commandId" in result for result in results) == 1)
    winner = left if "commandId" in results[0] else right
    assert_ledger(owner, 2)
    owner.call(COMMAND, "POST", release(winner, 2, 1))
    # The existing association leaves two slots. Reserve one on this listing
    # and the other from a receipt. Neither other origin can bypass that cap.
    one = hold(read(), tower, part, 1)
    owner.call(COMMAND, "POST", one)
    bin_id = links.bin_with_capacity(owner, "A-03", 10)
    purchase = links.purchase(owner, "Training receipt", 3)
    receipt = links.save(owner, links.base_request(part, purchase, bin_id, "A-03"))
    command = dict(commandId=unique_id(), purchaseId=purchase, expectedRevision=receipt["purchaseRevision"],
                   positionId=receipt["placementId"], locationId=bin_id, confirmedLocationCode="A-03",
                   quantity=2, purpose="Training tower", reason="Reserve receipt pieces", project=dict(id=tower, revision=1))
    conflict = owner.call("receiving/holds", "POST", command, expected=409)
    require(conflict["code"] == "revision_conflict" and "remaining project requirement" in conflict["message"])
    owner.call("receiving/holds", "POST", dict(command, quantity=1))
    second = hold(read(), tower, part, 1)
    require(owner.call(COMMAND, "POST", second, expected=409)["code"] == "project_hold_limit")
    material_basis(owner, tower, 1, mixed=True)
    # A relisted or disputed piece remains physically protected. Only the
    # feasibility credit is removed. The owner must still choose the release.
    selected = hold(read(), bridge, part, 1)
    observe(*args, "Y")
    read(False)
    require(not requirement(owner, tower)["openingReservations"][0]["credited"])
    owner.call(COMMAND, "POST", selected, expected=409)
    assert_ledger(owner, 1)
    observe(*args, "S")
    observe(*args, "S")
    require(requirement(owner, tower)["openingReservations"][0]["credited"])
    selected = hold(read(), bridge, part, 1)
    lab.sql(f"INSERT INTO brickvault.sim_order_collection_hints(id,order_id) VALUES ('{unique_id()}',501)",
            lab.database, "bv_worker")
    read(False)
    owner.call(COMMAND, "POST", selected, expected=409)
    require(not requirement(owner, tower)["openingReservations"][0]["credited"])
    market.record(orders, 501, 2, 4, filed=False)
    observe(*args, "S", first=True, units=4, revision=2)
    observe(*args, "S", units=4, revision=2)
    read(False)
    material_basis(owner, tower, 1, mixed=True, credited=False)
    assert_ledger(owner, 1)
    owner.call(COMMAND, "POST", release(one, 1, 1))
    assert_ledger(owner, 0)
    print("Off-sale proof, buyer priority, count and journal conflicts, project limits, replay and release verified.")


def verify_custody(lab):
    from verify_bin_locks import LOCKS, lock
    from verify_management_exports import download
    from verify_opening_recounts import PREVIEWS, request

    owner, tower, _, part, orders, store = fixture(lab)
    destination = links.bin_with_capacity(owner, "P-01", 2)
    owner.call(LOCKS, "POST", lock(destination, 0, part))
    observe(lab, owner, orders, store, "S", first=True)
    observe(lab, owner, orders, store, "S")
    choice = hold(stock(owner, tower, part), tower, part)
    headers = {**HEADERS, "X-BrickVault-Project-Opening-Custody": "1"}
    journal = f"build-projects/{tower}/opening-reservations"
    register = "inventory/positions?opening=true"
    source = choice["locationId"]
    require(choice["confirmedBinCode"] == "A-02")

    def revision(bin_id):
        return owner.call(f"locations/{bin_id}/registry")["bin"]["location"]["revision"]

    def book():
        rows = owner.call(links.REPORT, headers=headers, parse_float=Decimal)["openingInventory"]
        require(len(rows) == 2 and {r["currency"] for r in rows} == {"USD"})
        return {r["binCode"]: r for r in rows}

    buyer_stock = book()["A-01"]
    require(buyer_stock["customerQuantity"] == 3)

    def reconcile(out):
        ledger = book()
        require(ledger["A-01"] == buyer_stock)
        original = ledger["A-02"]
        require(original["positionId"] == choice["positionId"] and original["openQuantity"] == 2)
        require((original["binQuantity"], original["buildQuantity"], original["unclaimedQuantity"]) ==
                (2 - out, out, 2 - out))
        require(Decimal(original["remainingItemCost"]) == Decimal("0.002"))
        require(sum(Decimal(row["remainingItemCost"]) for row in ledger.values()) == Decimal("0.006"))
        bins = [dict(holdId=choice["holdId"], projectId=tower, locationId=destination,
                     binCode="P-01", quantity=out)] if out else []
        require(original.get("projectBins", []) == bins)

        require(owner.call(register, headers=headers)["matchingUnits"] == 6)
        rows = download(owner, "positions")
        require(sum(int(r["bin_units"]) for r in rows) == 6)
        require(sum(int(r["build_hold_units"]) for r in rows) == 1 + out)
        require(sum(int(r["buyer_reserved_in_bins"]) for r in rows) == 3)
        require(sum(Decimal(r["known_item_basis_minor"]) for r in rows) == Decimal("0.6"))
        require([(r["position_id"], int(r["bin_units"])) for r in rows if r["origin"] == "opening-project"]
                == ([(choice["holdId"], out)] if out else []))

        # Follow one shared ascending cursor, including holds that sort before their sources.
        keys = sorted(r["position_id"] for r in rows)
        cursor = ""
        for index, key in enumerate(keys):
            page = owner.call(f"{register}&limit=1{cursor}", headers=headers)
            require([r["positionId"] for r in page["opening"]["rows"]] == [key])
            require(page.get("nextAfter") == (key if index < len(keys) - 1 else None))
            require(page["opening"].get("matchingProjectPositions", 0) == int(out > 0))
            cursor = f"&after={key}"
        locked = owner.call(f"storage-rules/lock-history?locationId={destination}&version=1", headers=headers)
        project_bin, = [row for row in locked["positions"] if row["origin"] == "opening-project"]
        require((project_bin["positionId"], project_bin["locationId"], project_bin["introduced"], project_bin["remaining"])
                == (checkout["commandId"], destination, 2, out))
        for location, amount in ((source, 2 - out), (destination, out)):
            bin_page = owner.call(f"receiving/bins/{location}/movements?opening=true", headers=headers)
            require(bin_page["physicalOnHand"] == amount and bin_page["freeToBackQuantity"] == 0)
        source_page = owner.call(f"{register}&locationId={source}&positionId={choice['positionId']}", headers=headers)
        require(source_page["matchingUnits"] == 2 - out)
        source_row, = source_page["opening"]["rows"]
        require(source_row["positionId"] == choice["positionId"] and source_row["binQuantity"] == 2 - out)
        dest_page = owner.call(f"{register}&locationId={destination}", headers=headers, parse_float=Decimal)
        require(dest_page["matchingUnits"] == out and dest_page["matchingPositions"] == int(out > 0))
        if out:
            moved, = dest_page["opening"]["rows"]
            require((moved["positionId"], moved["sourcePositionId"], moved["projectId"], moved["locationId"],
                     moved["binCode"], moved["binQuantity"], moved["buildQuantity"], moved["customerQuantity"]) ==
                    (choice["holdId"], choice["positionId"], tower, destination, "P-01", out, out, 0))
            require(Decimal(moved["remainingItemCost"]) == Decimal("0.001") * out)

        plan, = [p for p in owner.call("build-projects", headers=headers)["projects"] if p["id"] == tower]
        line, = plan["lines"]
        require(line["missingQuantity"] == 3 - out)
        if out:
            active, = line["openingReservations"]
            require(active["credited"] and active["holdId"] == choice["holdId"] and
                    active["checkedOut"] == active["remainingQuantity"] == out and
                    active["projectLocationId"] == destination and active["projectBinCode"] == "P-01")
        else:
            require(not line.get("openingReservations"))

    held = owner.call(COMMAND, "POST", choice, headers=headers)
    checkout = dict(release(choice, 2, 1), action="checkout", locationRevision=revision(source),
                    projectLocationId=destination, projectLocationRevision=revision(destination),
                    confirmedProjectBinCode="P-01", inspected=False, reason="Move both pieces to the project tray")
    owner.call(COMMAND, "POST", checkout, headers=HEADERS, expected=426)
    for changed in (dict(confirmedProjectBinCode="A-02"), dict(confirmedBinCode="P-01"),
                    dict(locationRevision=checkout["locationRevision"] + 1),
                    dict(projectLocationRevision=checkout["projectLocationRevision"] + 1)):
        owner.call(COMMAND, "POST", dict(checkout, commandId=unique_id(), **changed), headers=headers, expected=409)
    moved = owner.call(COMMAND, "POST", checkout, headers=headers)
    for path in (links.REPORT, "build-projects", f"{register}&locationId={destination}",
                 journal, f"{journal}/{checkout['commandId']}"):
        owner.call(path, headers=HEADERS, expected=426)
    reconcile(2)
    for scope in (request(locationId=destination), request(choice["holdId"]), request(q=part),
                  request(q=part.upper().replace("-", "")), request(q="{" + part + "}"), request(q="(" + part + ")")):
        require(owner.call(PREVIEWS, "POST", scope, headers=headers,
                           expected=409)["code"] == "opening_project_stock_in_scope")
    owner.call(COMMAND, "POST", release(choice, 1, 2), headers=headers, expected=409)
    partial = dict(checkout, commandId=unique_id(), action="return", expectedRevision=2, quantity=1,
                   inspected=True, reason="Inspected one piece and returned it to the original bin")
    owner.call(COMMAND, "POST", dict(partial, inspected=False), headers=headers, expected=400)

    count = owner.call(history(choice), headers=headers)
    require(count["position"]["binQuantity"] == 0)
    owner.call("inventory/opening-counts", "POST", observation(count, 0), headers=headers)
    # Discard the first response and recover the receipt by retrying the exact saved command in a new session.
    owner.call(COMMAND, "POST", partial, headers=headers)
    peer = signed_in(Browser, lab)
    recovered = peer.call(COMMAND, "POST", partial, headers=headers)
    require(peer.call(f"{journal}/{partial['commandId']}", headers=headers)["receipt"] == recovered)
    reconcile(1)
    last = dict(partial, commandId=unique_id(), expectedRevision=3, reason="Inspected the last piece and returned it")
    returned = owner.call(COMMAND, "POST", last, headers=headers)
    reconcile(0)
    require(peer.call(COMMAND, "POST", partial, headers=headers) == recovered)
    entries = owner.call(journal, headers=headers)
    require(entries["projectId"] == tower and entries["nextAfter"] is None)
    expected = [(last, returned), (partial, recovered), (checkout, moved), (choice, held)]
    require([(e["command"], e["receipt"]) for e in entries["rows"]] == expected)
    require([receipt["revision"] for _, receipt in expected] == [4, 3, 2, 1])
    require(all(receipt["entityId"] == choice["holdId"] for _, receipt in expected))
    older = owner.call(f"{journal}?after={partial['commandId']}", headers=headers)
    require(older["rows"] == entries["rows"][2:] and older["nextAfter"] is None)
    # Movement versions protect counts without permanently excluding inspected pieces.
    post(owner, observation(owner.call(history(choice), headers=headers), 2))
    observe(lab, owner, orders, store, "S")
    observe(lab, owner, orders, store, "S")
    again = hold(stock(owner, tower, part), tower, part, 1)
    owner.call(COMMAND, "POST", again, headers=headers)
    owner.call(COMMAND, "POST", release(again, 1, 1), headers=headers)
    reconcile(0)

    from verify_opening_reservations import ORDER, send
    market.record(orders, 502, 1, 1, filed=True)
    with store.lock:
        lot = market.provider_lot(999, "Fiction-1", "Fictional plate", "Training", 1, "4.0000", "Y")
        lot["item"]["type"] = "PART"
        lot.update(provider_scope="Y", color_id=2, completeness=None)
        store.lots = {999: lot}
    with market.running_simulator(orders) as port, market.simulator(store) as inventory_port:
        for step in range(2):
            market.discover(lab, owner, orders, port, filed=True)
            market.read_order(lab, owner, orders, port, 502, 1, 1, "unchanged" if step else "accepted")
            market.read_order(lab, owner, orders, port, 501, 1, 3, "unchanged")
            market.listing(lab, owner, store, inventory_port, 1)
    buyer, = owner.call(ORDER)["reservationChoices"]
    require(buyer["positionId"] == choice["positionId"] and buyer["quantity"] == 1)
    send(owner, dict(buyer, commandId=unique_id()))
    require(book()["A-02"]["customerQuantity"] == 1 and book()["A-01"] == buyer_stock)
    print("Opening checkout, source count, inspected returns, replay and fresh project and buyer reservations verified.")


def verify_name_review(lab):
    from verify_bin_locks import LOCKS, lock

    owner, tower, _, part, orders, store = fixture(lab)
    destination = links.bin_with_capacity(owner, "P-01", 2)
    observe(lab, owner, orders, store, "S", first=True)
    observe(lab, owner, orders, store, "S")
    choice = hold(stock(owner, tower, part), tower, part)
    source = choice["locationId"]
    headers = {**HEADERS, "X-BrickVault-Project-Opening-Custody": "1"}

    def revision(location):
        return owner.call(f"locations/{location}/registry")["bin"]["location"]["revision"]

    owner.call(LOCKS, "POST", lock(source, 0, part))
    owner.call(COMMAND, "POST", choice, headers=headers)
    checkout = dict(release(choice, 2, 1), action="checkout", locationRevision=revision(source),
                    projectLocationId=destination, projectLocationRevision=revision(destination),
                    confirmedProjectBinCode="P-01", inspected=False)
    owner.call(COMMAND, "POST", checkout, headers=headers)
    item = dict(id=part, itemType="part", itemNumber="Fiction-1", variant=None, name="Reidentified plate",
                colorId=2, colorState="known", condition="used", completeness="complete",
                source="Fictional intake catalog", license="operator-owned", mapping="confirmed")
    links.write(owner, "catalog", 1, **item)
    path = (f"storage-rules/check?locationId={source}&catalogId={part}&quantity=1"
            "&catalogRevision=1&reviewedCatalogRevision=")
    require(owner.call(path + "2", headers=headers)["allowed"])
    owner.call(path + "3", headers=headers, expected=409)
    returning = dict(checkout, commandId=unique_id(), expectedRevision=2, inspected=True, action="return", quantity=1)
    owner.call(COMMAND, "POST", returning, headers=headers, expected=409)
    reviewed = dict(returning, reviewedCatalogRevision=2)
    owner.call(COMMAND, "POST", reviewed, headers=headers)
    proof = owner.call(f"build-projects/{tower}/opening-reservations/{reviewed['commandId']}", headers=headers)
    require(proof["command"] == reviewed)
    links.write(owner, "catalog", 2, **dict(item, colorId=3))
    for version in ("2", "3"):
        owner.call(path + version, headers=headers, expected=409)
    owner.call(COMMAND, "POST", dict(returning, commandId=unique_id(), expectedRevision=3,
                                    reviewedCatalogRevision=3), headers=headers, expected=409)
    print("Reviewed name-only return, locked bin preview and conflicting color rejection verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-project-reservation-") as root:
        with isolated_instance(Path(root), "project", local_port(probe_listener)) as instance:
            verify(instance, args.workbench)
        if not args.workbench:
            with isolated_instance(Path(root), "custody", local_port(probe_listener)) as instance:
                verify_custody(instance)
            with isolated_instance(Path(root), "rename", local_port(probe_listener)) as instance:
                verify_name_review(instance)
