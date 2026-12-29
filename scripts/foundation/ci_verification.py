"""Route foundation verification using the checked-out tree and GitHub qualification evidence."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


WORKFLOW = ".github/workflows/m2-foundation.yml"
PROTOTYPE_WORKFLOW = ".github/workflows/m1-prototype.yml"
JOB = "M2 foundation checks"
TEST_STEP = {"routine": "Full qualification", "focused": "Focused qualification"}
PROOF_STEP = "Retain tested tree evidence"
SHA = re.compile(r"[0-9a-f]{40}")
PATH = re.compile(r"[A-Za-z0-9_./-]+")
PLAIN_DOC = re.compile(r"docs/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md")
SCREENS = {
    "AddPart.vue": ("add-part", "add-part-camera", "bin-locks", "catalog-visuals", "figure-repairs", "stock-notes"),
    "FigureInspection.vue": ("figure-repairs",),
    "FigureThumbnail.vue": ("figure-repairs",),
    "FigureValues.vue": ("figure-repairs",),
    "FigureRepair.vue": ("figure-repairs",),
    "AwaitingParts.vue": ("figure-repairs",),
    "StockNotesEntry.vue": ("stock-notes",),
    "BinLockSettings.vue": ("bin-locks",),
    "LocationBinLock.vue": ("bin-locks",),
    "CatalogReferences.vue": ("catalog-visuals",),
    "CatalogThumbnail.vue": ("catalog-visuals",),
    "AddPartBins.vue": ("add-part", "add-part-camera", "bin-locks"),
    "Pricing.vue": ("pricing",),
    "PricingLotEvidence.vue": ("pricing",),
    "Financials.vue": ("financials",),
    "OpeningValuation.vue": ("financials",),
    "FinancialSettlement.vue": ("financials",),
    "FinancialInvoiceAllocation.vue": ("financials",),
    "FulfillmentCustodyForm.vue": ("financials", "fulfillment-custody", "workstation"),
    "ManagementExports.vue": ("management-exports",),
    "FulfillmentOrders.vue": ("fulfillment-orders",),
    "FulfillmentOrder.vue": ("fulfillment-orders",),
    "FulfillmentCustody.vue": ("fulfillment-custody", "workstation"),
    "FulfillmentShipping.vue": ("fulfillment-shipping", "workstation"),
    "IssuedDocumentPrint.vue": ("fulfillment-shipping", "workstation"),
    "ShipmentReview.vue": ("fulfillment-shipping",),
    "InventoryObservations.vue": ("market-observations", "set-lot-readback"),
    "LotReadback.vue": ("market-observations", "set-lot-readback"),
    "OrderDiscovery.vue": ("order-discovery", "order-revisions"),
    "OrderRevisions.vue": ("order-revisions", "lot-ownership", "customer-demand-history"),
    "OrderRevisionLine.vue": ("order-revisions", "lot-ownership", "customer-demand-history"),
    "OfferTargetPreview.vue": ("set-stock", "stock-notes"),
    "MarketplaceAdmission.vue": ("order-discovery",),
    "InventoryReconciliation.vue": ("inventory-reconciliation",),
    "Publication.vue": ("publication",),
    "PublicationEditor.vue": ("publication",),
    "PublicationListingEvidence.vue": ("publication",),
}
ERRORS = (AttributeError, KeyError, TypeError, ValueError, IndexError, OSError, URLError, subprocess.SubprocessError)


@dataclass(frozen=True)
class Change:
    path: str
    status: str = "M"
    plain: bool = True


@dataclass(frozen=True)
class Route:
    profile: str
    projects: tuple[str, ...] = ()


def is_documentation(change):
    path = change.path
    return change.plain and (
        path in {"README.md", "CHANGELOG.md"}
        or (PLAIN_DOC.fullmatch(path) and path != "docs/verification/codex-native-fixture.md")
    )


def prototype_code(path):
    return path.startswith("prototypes/m1/") or path == PROTOTYPE_WORKFLOW


def classify(changes):
    projects = set()
    for change in changes:
        path = change.path
        if not PATH.fullmatch(path) or not change.plain:
            return Route("routine")
        if is_documentation(change) or path.startswith("prototypes/m1/"):
            continue
        screen = path.removeprefix("src/workbench/src/")
        if path == screen or change.status != "M" or screen not in SCREENS:
            return Route("routine")
        projects.update(SCREENS[screen])
    return Route("focused", tuple(sorted(projects))) if projects else Route("skip")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, timeout=15).stdout


def sha(value):
    if not SHA.fullmatch(value):
        raise ValueError("Expected a full object ID.")
    return value


def changes_between(base, head):
    output = git("diff", "--raw", "--no-renames", "--no-ext-diff", "--no-textconv", "-z", sha(base), sha(head), "--")
    if not output:
        return []
    fields = output.rstrip(b"\0").split(b"\0")
    changes = []
    for metadata, path in zip(fields[::2], fields[1::2], strict=True):
        old_mode, mode, _, _, status = metadata.decode("ascii").split()
        plain_modes = {"000000", "100644"}
        plain = old_mode.removeprefix(":") in plain_modes and mode in plain_modes and status in {"A", "M", "D"}
        changes.append(Change(os.fsdecode(path), status, plain))
    return changes


def parents_of(commit):
    return git("show", "-s", "--format=%P", sha(commit), "--").decode("ascii").split()


def inspect_checkout(event, payload):
    commit = sha(os.environ["GITHUB_SHA"])
    if git("rev-parse", "HEAD").decode("ascii").strip() != commit:
        raise ValueError("Checkout differs from the event commit.")
    if event == "pull_request":
        pr = payload["pull_request"]
        base, head = sha(pr["base"]["sha"]), sha(pr["head"]["sha"])
        if pr["base"]["ref"] != "main" or parents_of(commit) != [base, head]:
            raise ValueError("PR checkout lacks the expected integrated tree.")
    elif event == "push" and payload["ref"] == "refs/heads/main" and payload["after"] == commit:
        base = sha(payload["before"])
    else:
        raise ValueError("This event requires full verification.")
    tree = sha(git("rev-parse", f"{commit}^{{tree}}").decode("ascii").strip())
    return base, commit, tree, changes_between(base, commit)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def github_get(repo, token):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not token:
        raise ValueError("GitHub evidence is unavailable.")
    opener = build_opener(NoRedirect)

    def get(endpoint, **query):
        url = "https://api.github.com/repos/" + repo + "/" + endpoint
        if query:
            url += "?" + urlencode(query)
        request = Request(url, headers={"Authorization": "Bearer " + token,
                          "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        with opener.open(request, timeout=5) as response:
            data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("GitHub evidence response exceeded its limit.")
        return json.loads(data)

    return get


def positive_id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Expected a positive GitHub identifier.")
    return value


def successful(record):
    return record["status"] == "completed" and record["conclusion"] == "success"


def same_repositories(pr, repository):
    return (pr["head"]["repo"]["id"] == pr["base"]["repo"]["id"] == repository and pr["base"]["ref"] == "main")


def evidence_name(attempt, number, commit, tree, route):
    scope = ".".join((route.profile, *route.projects))
    return f"m2-qualified-v1-{positive_id(attempt)}-{positive_id(number)}-{sha(commit)}-{sha(tree)}-{scope}"


def exact_qualification(get, repository, before, integrated, tree, route):
    """Use only the latest associated exact-head run and its completed test/attestation steps."""
    linked = get(f"commits/{sha(integrated)}/pulls", per_page=2)
    if len(linked) != 1:
        return False
    number = positive_id(linked[0]["number"])
    pr = get(f"pulls/{number}")
    if (pr["number"] != number or pr["merged"] is not True or pr["merge_commit_sha"] != integrated
            or not same_repositories(pr, repository)):
        return False
    head = sha(pr["head"]["sha"])
    workflow = get("actions/workflows/m2-foundation.yml")
    if workflow["path"] != WORKFLOW:
        return False
    workflow_id = positive_id(workflow["id"])
    results = get(f"actions/workflows/{workflow_id}/runs", event="pull_request", head_sha=head, per_page=8)
    if not 1 <= results["total_count"] <= 8 or len(results["workflow_runs"]) != results["total_count"]:
        return False
    run = max(results["workflow_runs"], key=lambda item: positive_id(item["run_number"]))
    if (not successful(run) or run["event"] != "pull_request" or run["head_sha"] != head
            or run["head_branch"] != pr["head"]["ref"]
            or run["path"].split("@", 1)[0] != WORKFLOW or run["workflow_id"] != workflow_id
            or run["repository"]["id"] != repository or run["head_repository"]["id"] != repository):
        return False
    # GitHub can omit run-side PR links after merge. The integrated commit association,
    # canonical PR head and server-retained PR-numbered test evidence are still required.
    links = run["pull_requests"]
    if (not isinstance(links, list) or (links and
            (len(links) != 1 or links[0]["number"] != number or not same_repositories(links[0], repository)
             or links[0]["head"]["sha"] != head))):
        return False
    run_id, attempt = positive_id(run["id"]), positive_id(run["run_attempt"])
    artifacts = get(f"actions/runs/{run_id}/artifacts", per_page=40)
    if artifacts["total_count"] != len(artifacts["artifacts"]):
        return False
    prefix = f"m2-qualified-v1-{attempt}-{number}-"
    candidates = [item for item in artifacts["artifacts"] if item["name"].startswith(prefix)]
    if len(candidates) != 1:
        return False
    artifact = candidates[0]
    digest = artifact.get("digest")
    if (artifact["expired"] is not False or positive_id(artifact["size_in_bytes"]) > 4096
            or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        return False
    tested = sha(artifact["name"][len(prefix):].split("-", 1)[0])
    profiles = [route, Route("routine")]
    selected = next((candidate for candidate in profiles if artifact["name"] == evidence_name(attempt, number, tested, tree, candidate)), None)
    if selected is None:
        return False
    jobs = get(f"actions/runs/{run_id}/attempts/{attempt}/jobs", per_page=2)
    if jobs["total_count"] != 1 or len(jobs["jobs"]) != 1:
        return False
    job = jobs["jobs"][0]
    if (job["name"] != JOB or job["run_id"] != run_id or job["head_sha"] not in {head, tested} or not successful(job)):
        return False
    passed = {step["name"] for step in job["steps"] if successful(step)}
    if not {TEST_STEP[selected.profile], PROOF_STEP} <= passed:
        return False
    tested_commit = get(f"git/commits/{tested}")
    return (tested_commit["sha"] == tested and tested_commit["tree"]["sha"] == tree
            and [parent["sha"] for parent in tested_commit["parents"]] == [sha(before), head])


def select(event, payload, area):
    try:
        before, commit, tree, changes = inspect_checkout(event, payload)
    except ERRORS:
        return Route("routine"), "", ""
    if area == "m1":
        active = any(prototype_code(change.path) or change.path == "scripts/foundation/ci_verification.py" for change in changes)
        return Route("routine" if active else "skip"), "", ""
    route = classify(changes)
    if route.profile == "skip":
        return route, "", ""
    if event == "pull_request":
        pr = payload["pull_request"]
        name = ""
        try:
            if same_repositories(pr, payload["repository"]["id"]):
                name = evidence_name(int(os.environ["GITHUB_RUN_ATTEMPT"]), pr["number"], commit, tree, route)
        except ERRORS:
            pass  # The tests still qualify the PR. A main push without a receipt runs the full suite.
        return route, name, ""
    try:
        if before in parents_of(commit):
            get = github_get(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
            if exact_qualification(get, payload["repository"]["id"], before, commit, tree, route):
                return Route("smoke"), "", "exact integrated PR tree"
    except ERRORS:
        pass
    return Route("routine"), "", ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area", choices=("m1", "m2"))
    args = parser.parse_args()
    event = os.environ["GITHUB_EVENT_NAME"]
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    route, artifact, evidence = select(event, payload, args.area)
    print("Verification route: " + route.profile + (f" ({evidence})" if evidence else ""))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8", newline="\n") as output:
        output.write(f"profile={route.profile}\nprojects={' '.join(route.projects)}\nevidence_artifact={artifact}\n")


if __name__ == "__main__":
    main()
