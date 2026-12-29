"""Qualify workspace policy, per-bin locks and placement integrity on isolated stock."""

from concurrent.futures import ThreadPoolExecutor

from verify_add_part import ADD_PART, CAPACITY, base_request, bin_with_capacity
from verify_focused import isolated_instance
from verify_intake_receiving import item, purchase, signed_in, write
from verify_intake_stations import unique_id

LOCKS = "bin-locks"
POLICY = LOCKS + "/policy"
MODERN = {**CAPACITY, "X-BV-Bin-Locks": "1"}


def lock(bin_id, version, part=None):
    return dict(commandId=unique_id(), locationId=bin_id, expectedVersion=version,
                catalogId=part, catalogRevision=1 if part else None)


def policy(version, enabled):
    return dict(commandId=unique_id(), expectedVersion=version, enabled=enabled)


def seed(owner):
    part = item(owner, "part", "BX-01", "Training brick", 0)
    other = item(owner, "part", "BX-01", "Training brick", 7)
    a = bin_with_capacity(owner, "LOCK-A", 12)
    b = bin_with_capacity(owner, "LOCK-B", 20)
    return part, other, a, b


def check_controls(instance, browser):
    owner, peer = signed_in(browser, instance), signed_in(browser, instance)
    part, other, a, b = seed(owner)
    assert owner.call(LOCKS) == {"policy": {"commandId": None, "version": 0, "enabled": True}, "locks": []}
    browser(instance).call(LOCKS, expected=401)
    owner.call(LOCKS, headers={"X-Workspace-Id": unique_id()}, expected=409)
    for route, action in ((LOCKS, lock(a, 0, part)), (POLICY, policy(0, False))):
        owner.call(route, "POST", action, expected=403, headers={"X-CSRF-Token": "invalid"})
        owner.call(route, "POST", action, expected=403, headers={"Origin": "https://elsewhere.invalid"})
        owner.call(route, "POST", action, expected=409, headers={"X-Workspace-Id": unique_id()})
    owner.call(LOCKS, "POST", {**lock(a, 0), "catalogRevision": 1}, expected=400)
    figure = item(owner, "minifigure", "FIG-04", "Training figure")
    for invalid in (lock(a, 0, figure), {**lock(a, 0, part), "catalogRevision": 2}):
        assert owner.call(LOCKS, "POST", invalid, expected=409)["code"] == "bin_lock_identity"
    withdrawn = bin_with_capacity(owner, "LOCK-C", None)
    owner.call("locations/archives", "POST", dict(commandId=unique_id(), locationId=withdrawn, expectedRevision=1,
        confirmedLabel="LOCK-C", reason="Withdrawn", expectedPhysicalQuantity=0, expectedPositionCount=0))
    assert owner.call(LOCKS, "POST", lock(withdrawn, 0, part), expected=409)["code"] == "bin_lock_archived"
    initial = base_request(part, purchase(owner, "Locked placement", 6), a, "LOCK-A")
    initial["lockBin"] = {"expectedVersion": 0}
    receipt = owner.call(ADD_PART, "POST", initial, headers=MODERN)
    assert peer.call(ADD_PART, "POST", initial, headers=MODERN) == receipt
    denied = {k: v for k, v in initial.items() if k != "lockBin"}
    assert peer.call(ADD_PART, "POST", denied, expected=409)["code"] == "command_mismatch"
    row, = peer.call(LOCKS)["locks"]
    assert row["locationId"] == a and row["version"] == 1 and row["part"] == {
        "catalogId": part, "source": "Fictional intake catalog", "itemNumber": "BX-01", "variant": None, "colorId": 0}
    assert owner.call(LOCKS, "POST", lock(a, 1, other), expected=409)["code"] == "bin_lock_state"

    def suggested(catalog):
        rows = owner.call(f"{ADD_PART}/bins?catalogId={catalog}&catalogRevision=1&quantity=1")["bins"]
        return {r["location"]["id"] for r in rows}

    assert suggested(part) == {a, b} and suggested(other) == suggested(figure) == {b}
    for change, allowed in (({"source": "Another catalog"}, False), ({"variant": "x"}, False),
                            ({"condition": "new"}, True), ({"itemNumber": "BX-02"}, False)):
        fields = dict(itemNumber="BX-01", colorId=0, itemType="part", name="Training brick", variant=None,
                      colorState="known", condition="used", completeness="complete",
                      source="Fictional intake catalog", license="operator-owned", mapping="confirmed")
        alternate = write(owner, "catalog", 0, **{**fields, **change})
        assert (a in suggested(alternate)) == allowed

    second = purchase(owner, "Retry policy", 20)
    wrong = base_request(other, second, a, "LOCK-A")
    assert peer.call(ADD_PART, "POST", wrong, headers=MODERN, expected=409)["code"] == "bin_lock_conflict"
    assert peer.call(ADD_PART, "POST", wrong, headers=CAPACITY, expected=409)["code"] == "bin_confirmation_mismatch"
    stale = {**wrong, "catalogId": part, "lockBin": {"expectedVersion": 0},
             "draftPrice": {"currency": "USD", "unitPriceMinor": 100}}
    assert owner.call(ADD_PART, "POST", stale, headers=MODERN, expected=409)["code"] == "bin_lock_stale"
    assert instance.sql(f"""
        SELECT revision,(SELECT count(*) FROM brickvault.deliveries WHERE purchase_id=p.id),
            (SELECT count(*) FROM brickvault.placements WHERE purchase_id=p.id),
            (SELECT count(*) FROM brickvault.offers WHERE purchase_id=p.id)
        FROM brickvault.purchases p WHERE id='{second}'
    """) == "1|0|0|0"
    other_receipt = owner.call(ADD_PART, "POST", {**wrong, "locationId": b, "confirmedLocationCode": "LOCK-B"})
    transfer = dict(commandId=unique_id(), purchaseId=second, expectedRevision=3,
                    sourcePlacementId=other_receipt["placementId"], sourceLocationId=b, confirmedSourceLocationCode="LOCK-B",
                    destinationLocationId=a, confirmedDestinationLocationCode="LOCK-A", quantity=1,
                    reason="Training transfer", backing=[])
    move = "receiving/transfers"
    assert peer.call(move, "POST", transfer, headers=MODERN, expected=409)["code"] == "bin_lock_conflict"
    off = policy(0, False)
    disabled = owner.call(POLICY, "POST", off)
    assert peer.call(LOCKS) == {"policy": disabled, "locks": [row]} and suggested(other) == {a, b}
    assert peer.call(POLICY, "POST", policy(0, True), expected=409)["code"] == "bin_lock_policy_stale"
    assert owner.call(LOCKS, "POST", lock(b, 0, other), expected=409)["code"] == "bin_lock_disabled"
    moved = peer.call(move, "POST", transfer, headers=MODERN)
    assert moved["revision"] == 4
    oversized = {**wrong, "commandId": unique_id(), "expectedRevision": 4, "quantity": 9}
    assert owner.call(ADD_PART, "POST", oversized, headers=MODERN, expected=409)["code"] == "location_capacity_exceeded"
    accepted = owner.call(ADD_PART, "POST", {**oversized, "quantity": 1}, headers=MODERN)
    assert accepted["purchaseRevision"] == 6
    on = peer.call(POLICY, "POST", policy(1, True))
    assert owner.call(POLICY, "POST", off) == disabled
    assert owner.call(LOCKS) == {"policy": on, "locks": [row]} and suggested(other) == {b}
    assert owner.call(move, "POST", transfer, headers=MODERN) == moved
    onward = {**transfer, "commandId": unique_id(), "expectedRevision": 6}
    assert owner.call(move, "POST", onward, headers=MODERN, expected=409)["code"] == "bin_lock_conflict"
    # A lock never prevents removing mismatched pieces that predate enforcement.
    returned = {**onward, "sourcePlacementId": moved["entityId"], "sourceLocationId": a,
                "confirmedSourceLocationCode": "LOCK-A", "destinationLocationId": b, "confirmedDestinationLocationCode": "LOCK-B"}
    assert owner.call(move, "POST", returned, headers=MODERN)["revision"] == 7
    assert owner.call(LOCKS, "POST", lock(a, 0), expected=409)["code"] == "bin_lock_stale"
    release = lock(a, 1)
    unlocked = owner.call(LOCKS, "POST", release)
    assert unlocked["version"] == 2 and unlocked["part"] is None and suggested(other) == {a, b}
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda pair: pair[0].call(LOCKS, "POST", lock(a, 2, pair[1]), expected=(200, 409)),
                                [(owner, part), (peer, other)]))
    assert sum(r.get("version") == 3 for r in results) == 1
    assert sum(r.get("code") == "bin_lock_stale" for r in results) == 1
    assert peer.call(LOCKS, "POST", release) == unlocked
    assert owner.call(LOCKS)["locks"][0]["version"] == 3
    assert instance.sql("""
        SELECT count(*),count(a.command_id),count(j.command_id) FROM brickvault.commands c
        LEFT JOIN brickvault.audit a USING(command_id) LEFT JOIN brickvault.jobs j USING(command_id)
        WHERE c.kind IN ('bin-lock','bin-lock-policy')
    """) == "5|5|0"
    print("Bin locks, retained policy, placement rollback, transfer, capacity and concurrent changes passed.", flush=True)


def qualify_bin_locks(lab, port, browser, run_tests):
    with isolated_instance(lab, "bin-lock-controls", port) as instance:
        check_controls(instance, browser)
    with isolated_instance(lab, "bin-lock-ui", port) as instance:
        owner = signed_in(browser, instance)
        _, other, _, b = seed(owner)
        purchase(owner, "Bench practice", 10)
        owner.call(ADD_PART, "POST", base_request(other, purchase(owner, "Move practice", 3), b, "LOCK-B"))
        run_tests(instance, "bin-locks")
