"""Check explicit project attribution of already protected opening build holds."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_opening_stock import (Browser, _apply_with_custody, _terms, admit, assess, base_request, bin_with_capacity,
                                  capture, example, isolated_instance, item, local_port, opening_plan, preview,
                                  probe_listener, purchase, require, save, settle_setup, signed_in, snapshot,
                                  start, stop, unique_id, write)

COMMAND = "build-projects/opening-links"
HEADERS = {"X-BrickVault-Project-Holds": "1", "X-BrickVault-Project-Opening-Links": "1"}
REPORT = "financials?from=2026-01-01&through=2026-01-02"


def project(owner, part, name, units):
    return write(owner, "build-projects", 0, id=unique_id(), name=name, priority=5, notes="", archived=False,
                 lines=[dict(catalogId=part, catalogRevision=1, quantity=units)])


def seed(lab):
    bundle = example()
    source = bundle["sources"]
    source["build_projects"]["rows"].append(dict(build_project_id=52))
    holds = source["reserved_inventory"]["rows"]
    holds.append(dict(holds[0], reservation_id=42, inventory_location_id=32))
    holds.append(dict(holds[0], reservation_id=43, build_project_id=52, quantity_reserved=2))
    source["inventory_items"]["rows"][0]["quantity"] += 2
    source["inventory_locations"]["rows"][0]["quantity"] += 2
    plan = opening_plan(snapshot(bundle))
    run = plan["runs"][0]["run_id"]
    _apply_with_custody(lab, lab.database, plan, opening_cost=_terms(plan, "all_listed", "0.001"))
    owner = signed_in(Browser, lab)
    bin_with_capacity(owner, "A-01", 4)
    bin_with_capacity(owner, "A-02", 1)
    part = item(owner, "part", "Fiction-1", "Training plate", 2)
    reviewed = preview(lab, run)
    require(reviewed["included"] == 5)
    admit(lab, run, reviewed["reviewed_sha256"])
    tower = project(owner, part, "Training tower", 3)
    bridge = project(owner, part, "Training bridge", 2)
    settle_setup(owner)
    return owner, part, tower, bridge


def route(project_id, part):
    return f"build-projects/{project_id}/opening-holds?projectRevision=1&catalogId={part}&catalogRevision=1"


def decision(row, plan_id, part, action="link"):
    return dict(commandId=unique_id(), action=action, expectedRevision=row["revision"],
                projectId=plan_id, projectRevision=1, catalogId=part, catalogRevision=1,
                confirmedProjectNumber=row["projectNumber"], confirmedBinCode=row["binCode"],
                reason="Verified original project paperwork",
                **{k: row[k] for k in ("runId", "claimId", "sourceProjectId", "positionId", "locationId", "quantity")})


def claims(owner, project_id, part):
    page = owner.call(route(project_id, part))
    require(page["complete"] and page["nextAfter"] is None and len(page["rows"]) == 3)
    return {r["claimNumber"]: r for r in page["rows"]}


def requirement(owner, plan_id):
    plan, = [p for p in owner.call("build-projects", headers=HEADERS)["projects"] if p["id"] == plan_id]
    line, = plan["lines"]
    return line


def verify(lab):
    owner, part, tower, bridge = seed(lab)
    peer = signed_in(Browser, lab)
    path = route(tower, part)
    Browser(lab).call(path, expected=401)
    require(owner.call(path, headers={"X-Workspace-Id": unique_id()}, expected=409)["code"] == "workspace_mismatch")
    require(owner.call(path.replace("projectRevision=1", "projectRevision=2"), expected=409)["code"] == "revision_conflict")
    page = owner.call(path)
    rows = page["rows"]
    require(owner.call(path + "&after=" + rows[0]["claimId"])["rows"] == rows[1:])
    by_id = claims(owner, tower, part)
    first, second, third = [by_id[str(n)] for n in (41, 42, 43)]
    require(first["projectNumber"] == second["projectNumber"] == "51" and third["projectNumber"] == "52")
    require(first["positionId"] == third["positionId"] != second["positionId"])
    require(first["sourceProjectId"] == second["sourceProjectId"] != third["sourceProjectId"])
    require(all(r["action"] == "link" and not r["revision"] for r in rows))
    before = requirement(owner, tower)
    require(before["openingClaimQuantity"] == 4 and before["missingQuantity"] == 3 and not before["holds"])
    financials = owner.call(REPORT)["openingInventory"]
    request = decision(first, tower, part)
    for change in (dict(confirmedBinCode="A-02"), dict(confirmedProjectNumber="52"), dict(quantity=2),
                   dict(action="unlink"), dict(sourceProjectId=third["sourceProjectId"]), dict(projectRevision=2),
                   dict(claimId=unique_id()), dict(positionId=second["positionId"])):
        owner.call(COMMAND, "POST", dict(request, commandId=unique_id(), **change), expected=409)
    owner.call(COMMAND, "POST", dict(request, reason=""), expected=400)
    owner.call(COMMAND, "POST", request, headers={"X-Workspace-Id": unique_id()}, expected=409)
    baseline = capture(lab)
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(lambda actor: actor.call(COMMAND, "POST", request), (owner, peer))
    require(a == b and a["entityId"] == first["claimId"] and a["revision"] == 1)
    evidence = f"build-projects/{tower}/opening-links/{a['commandId']}"
    saved = owner.call(evidence)
    require(saved["command"] == request and saved["receipt"] == a)
    owner.call(evidence.replace(tower, bridge), expected=404)
    require(owner.call(COMMAND, "POST", dict(request, reason="Different evidence"), expected=409)["code"] == "command_mismatch")
    changed = assess(baseline, capture(lab))
    require(changed["branch"] == "preserve" and set(changed["changed"]) == {"commands", "audit", "project_opening_links"})
    require(owner.call("build-projects", expected=426)["code"] == "project_opening_upgrade_required")
    require(requirement(owner, tower) == dict(before, linkedOpeningQuantity=1))
    require(claims(owner, bridge, part)["42"]["action"] == "review")
    owner.call(COMMAND, "POST", decision(second, bridge, part), expected=409)
    owner.call(COMMAND, "POST", decision(second, tower, part))
    require(claims(owner, tower, part)["43"]["action"] == "review")
    require(owner.call(COMMAND, "POST", decision(third, tower, part), expected=409)["code"] == "project_hold_limit")
    for archive, quantity, status in ((True, 3, "planned"), (False, 1, "planned"), (False, 3, "completed")):
        edit = dict(commandId=unique_id(), id=tower, expectedRevision=1, name="Training tower", notes="",
                    priority=5, workflow=dict(status=status, permanentUse="undecided"), archived=archive,
                    lines=[dict(catalogId=part, catalogRevision=1, quantity=quantity)])
        owner.call("build-projects", "POST", edit, expected=409)
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(owner.call(evidence) == saved and owner.call(COMMAND, "POST", request) == a)
    require(requirement(owner, tower) == dict(before, linkedOpeningQuantity=2))
    for key in ("41", "42"):
        linked = claims(owner, tower, part)[key]
        require(linked["action"] == "unlink" and linked["latestChange"]["action"] == "link")
        owner.call(COMMAND, "POST", decision(linked, tower, part, "unlink"))
    require(owner.call(evidence) == saved and owner.call(COMMAND, "POST", request) == a)
    require(requirement(owner, tower) == before)
    require(owner.call(REPORT)["openingInventory"] == financials)
    require(claims(owner, bridge, part)["41"]["revision"] == 2)
    # Two claims from one original project cannot be silently split between
    # two destination projects, even if both operators reviewed revision two.
    peer = signed_in(Browser, lab)
    left = decision(claims(owner, tower, part)["41"], tower, part)
    right = decision(claims(peer, bridge, part)["42"], bridge, part)
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(lambda client, body: client.call(COMMAND, "POST", body, expected=(200, 409)),
                                 (owner, peer), (left, right)))
    require(sum("commandId" in result for result in outcomes) == 1)
    require(sum(result.get("code") == "project_opening_stale" for result in outcomes) == 1)
    target, key = (tower, "41") if "commandId" in outcomes[0] else (bridge, "42")
    current = claims(owner, target, part)[key]
    owner.call(COMMAND, "POST", decision(current, target, part, "unlink"))
    require(owner.call(REPORT)["openingInventory"] == financials)
    mixed_limits(owner, peer, part, tower, bridge)
    print("Opening claims, exact association, replay, competing plans, combined ceilings and correction verified.", flush=True)


def mixed_limits(owner, peer, part, tower, bridge):
    from verify_opening_counts import closure, history, observation, post
    bin_id = bin_with_capacity(owner, "A-03", 10)
    lot = purchase(owner, "Separate training purchase", 3)
    receipt = save(owner, base_request(part, lot, bin_id, "A-03"))
    command = dict(commandId=unique_id(), purchaseId=lot, expectedRevision=receipt["purchaseRevision"],
                   positionId=receipt["placementId"], locationId=bin_id, confirmedLocationCode="A-03",
                   quantity=2, purpose="Training tower", reason="Protect a receipt",
                   project=dict(id=tower, revision=1))
    third = claims(owner, tower, part)["43"]
    receipt_hold = owner.call("receiving/holds", "POST", command)
    require(owner.call(COMMAND, "POST", decision(third, tower, part), expected=409)["code"] == "project_hold_limit")
    require(claims(owner, tower, part)["43"]["action"] == "review")

    # The same physical position has an original customer claim. Neither the
    # competing plan nor a count dispute may consume or release it.
    route = history(third)
    post(owner, observation(owner.call(route), 2))
    require(claims(owner, bridge, part)["43"]["action"] == "review")
    owner.call(COMMAND, "POST", decision(third, bridge, part), expected=409)
    post(owner, observation(owner.call(route), 4))
    post(owner, closure(owner.call(route)))
    owner.call(COMMAND, "POST", decision(third, bridge, part))
    newer = dict(command, commandId=unique_id(), expectedRevision=receipt_hold["revision"],
                 purpose="Training bridge", quantity=1, project=dict(id=bridge, revision=1))
    require(owner.call("receiving/holds", "POST", newer, expected=409)["code"] == "revision_conflict")
    require(requirement(owner, bridge)["linkedOpeningQuantity"] == 2)
    owner.call("locations/archives", "POST", dict(commandId=unique_id(), locationId=third["locationId"],
               expectedRevision=2, confirmedLabel="A-01", reason="Training bin retired",
               expectedPhysicalQuantity=4, expectedPositionCount=1))
    linked = claims(owner, bridge, part)["43"]
    require(linked["action"] == "unlink")
    owner.call(COMMAND, "POST", decision(linked, bridge, part, "unlink"))
    retired = claims(owner, bridge, part)["43"]
    require(retired["action"] == "review")
    owner.call(COMMAND, "POST", decision(retired, bridge, part), expected=409)
    require("linkedOpeningQuantity" not in requirement(owner, bridge))

    # An independent receipt and an existing reservation compete for the
    # same final requirement. Each is sufficient, only one may succeed.
    last = decision(claims(owner, tower, part)["42"], tower, part)
    final_receipt = dict(command, commandId=unique_id(), quantity=1, expectedRevision=receipt_hold["revision"])
    with ThreadPoolExecutor(2) as pool:
        associating = pool.submit(owner.call, COMMAND, "POST", last, expected=(200, 409))
        reserving = pool.submit(peer.call, "receiving/holds", "POST", final_receipt, expected=(200, 409))
        results = [associating.result(), reserving.result()]
    require(sum("commandId" in result for result in results) == 1)
    require(sum(result.get("code") in ("project_hold_limit", "revision_conflict") for result in results) == 1)
    line = requirement(owner, tower)
    require(sum(h["remainingQuantity"] for h in line["holds"]) + line.get("linkedOpeningQuantity", 0) == 3)

    # A later catalog revision cannot strand an existing association.
    plan_id = tower
    if "commandId" not in results[0]:
        plan_id = project(owner, part, "Training frame", 1)
        owner.call(COMMAND, "POST", decision(claims(owner, plan_id, part)["42"], plan_id, part))
    owner.call("catalog", "POST", dict(commandId=unique_id(), id=part, expectedRevision=1, itemType="part",
               itemNumber="Fiction-1", variant=None, name="Revised training plate", colorId=2, colorState="known",
               condition="used", completeness="complete", source="Fictional intake catalog",
               license="operator-owned", mapping="confirmed"), expected=(200, 201))
    stale = claims(owner, plan_id, part)["42"]
    require(stale["action"] == "unlink")
    owner.call(COMMAND, "POST", decision(stale, plan_id, part, "unlink"))
    require(claims(owner, plan_id, part)["42"]["action"] == "review")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-opening-links-") as root:
        with isolated_instance(Path(root), "links", local_port(probe_listener)) as instance:
            if args.workbench:
                from verify import run_workbench_tests
                operator, catalog, left, right = seed(instance)
                controls = operator.call(REPORT)["openingInventory"]
                run_workbench_tests(instance, "opening-links")
                require(operator.call(REPORT)["openingInventory"] == controls)
                require("linkedOpeningQuantity" not in requirement(operator, left))
            else:
                verify(instance)
