"""Qualification routing and exact-tree evidence checks without GitHub or test lab access."""

import copy
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

import ci_verification as ci


BASE, HEAD, TESTED, MERGED, TREE = (digit * 40 for digit in "12345")
REPO, PR, RUN, WORKFLOW, ATTEMPT = 321, 75, 555, 765, 2
OBSERVATIONS = "src/workbench/src/InventoryObservations.vue"
READBACK = "src/workbench/src/LotReadback.vue"
ORDERS = "src/workbench/src/OrderRevisionLine.vue"
PREVIEW = "src/workbench/src/OfferTargetPreview.vue"
FOCUSED = ci.Route("focused", ("market-observations", "set-lot-readback"))


def success(**fields):
    return {"status": "completed", "conclusion": "success", **fields}


def server(profile=FOCUSED):
    head = {"repo": {"id": REPO}, "sha": HEAD, "ref": "edit-observations"}
    base = {"repo": {"id": REPO}, "ref": "main", "sha": BASE}
    run_path = f"actions/workflows/{WORKFLOW}/runs"
    marker = ci.evidence_name(ATTEMPT, PR, TESTED, TREE, profile)
    run = success(event="pull_request", head_sha=HEAD, path=ci.WORKFLOW, head_branch=head["ref"],
                  workflow_id=WORKFLOW, repository={"id": REPO}, head_repository={"id": REPO},
                  run_number=5, run_attempt=ATTEMPT, id=RUN, pull_requests=[])
    job = success(name=ci.JOB, run_id=RUN, head_sha=HEAD,
                  steps=[success(name=ci.TEST_STEP[profile.profile]), success(name=ci.PROOF_STEP)])
    return {
        f"commits/{MERGED}/pulls": [{"number": PR}],
        f"pulls/{PR}": {"number": PR, "merged": True, "merge_commit_sha": MERGED, "head": head, "base": base},
        "actions/workflows/m2-foundation.yml": {"id": WORKFLOW, "path": ci.WORKFLOW},
        run_path: {"total_count": 1, "workflow_runs": [run]},
        f"actions/runs/{RUN}/artifacts": {"total_count": 1, "artifacts": [
            {"name": marker, "expired": False, "size_in_bytes": 302, "digest": "sha256:" + "6" * 64},
        ]},
        f"actions/runs/{RUN}/attempts/{ATTEMPT}/jobs": {"total_count": 1, "jobs": [job]},
        f"git/commits/{TESTED}": {"sha": TESTED, "tree": {"sha": TREE}, "parents": [{"sha": BASE}, {"sha": HEAD}]},
    }


class RoutingTests(unittest.TestCase):
    def test_add_part_screen_includes_camera_review_once(self):
        changes = [ci.Change("src/workbench/src/" + name) for name in ("AddPart.vue", "AddPartBins.vue")]
        self.assertEqual(ci.classify(changes), ci.Route("focused", ("add-part", "add-part-camera", "bin-locks", "catalog-visuals", "figure-repairs", "stock-notes")))
        self.assertEqual(ci.classify([ci.Change("src/workbench/src/BinLockSettings.vue")]), ci.Route("focused", ("bin-locks",)))
        self.assertEqual(ci.classify([ci.Change("src/workbench/src/CatalogReferences.vue")]),
                         ci.Route("focused", ("catalog-visuals",)))

    def test_docs_and_prototype_changes_skip_foundation(self):
        self.assertEqual(ci.classify([ci.Change("README.md"), ci.Change("docs/a/verification.md")]), ci.Route("skip"))
        self.assertEqual(ci.classify([ci.Change("prototypes/m1/src/App.vue")]), ci.Route("skip"))
        self.assertEqual(ci.classify([ci.Change("docs/verification/codex-native-fixture.md")]), ci.Route("routine"))
        self.assertEqual(ci.classify([ci.Change("docs/verification/fixture.py")]), ci.Route("routine"))

    def test_opening_valuation_uses_the_installed_financial_workflow(self):
        self.assertEqual(ci.classify([ci.Change("src/workbench/src/OpeningValuation.vue")]),
                         ci.Route("focused", ("financials",)))

    def test_only_mapped_modified_screens_use_focused_coverage(self):
        changes = [ci.Change(READBACK), ci.Change(OBSERVATIONS), ci.Change("docs/update.md")]
        self.assertEqual(ci.classify(changes), FOCUSED)
        mixed = ci.classify(changes + [ci.Change(ORDERS), ci.Change(PREVIEW)])
        self.assertEqual(mixed.projects, ("customer-demand-history", "lot-ownership", "market-observations",
                                          "order-revisions", "set-lot-readback", "set-stock", "stock-notes"))
        for path in ("OpenAPI.yaml", "scripts/foundation/manage.py", "tests/something.py", ci.WORKFLOW,
                     "src/workbench/src/App.vue", "src/workbench/src/CustomerDemandLine.vue",
                     "src/workbench/src/PurchaseInvoice.vue", "src/workbench/src/api.ts"):
            self.assertEqual(ci.classify(changes + [ci.Change(path)]), ci.Route("routine"))
        for status in ("A", "D"):
            self.assertEqual(ci.classify([ci.Change(READBACK, status)]), ci.Route("routine"))

    def test_weird_names_and_type_changes_fail_closed(self):
        for path in ("docs/hello world.md", "docs/foo\nREADME.md", "docs/café.md", "DOCS/style.md", "docs/fixture.sh"):
            self.assertEqual(ci.classify([ci.Change(path)]), ci.Route("routine"))
        self.assertEqual(ci.classify([ci.Change("README.md", "T", plain=False)]), ci.Route("routine"))

    def test_raw_diff_keeps_both_rename_paths_and_all_nul_safe_paths(self):
        raw = (b":100644 000000 1234567 0000000 D\0src/workbench/src/LotReadback.vue\0"
               b":000000 100644 0000000 1234567 A\0docs/renamed.md\0"
               b":100644 100644 1234567 1234567 M\0docs/weird\nname.md\0")
        with patch.object(ci, "git", return_value=raw) as git:
            changes = ci.changes_between(BASE, HEAD)
        self.assertEqual(changes, [ci.Change(READBACK, "D"), ci.Change("docs/renamed.md", "A"), ci.Change("docs/weird\nname.md")])
        self.assertIn("--no-renames", git.call_args.args)
        self.assertEqual(ci.classify(changes), ci.Route("routine"))

    def test_docs_route_does_not_query_github_and_missing_git_diff_uses_full(self):
        event = {"repository": {"id": REPO}}
        with patch.object(ci, "inspect_checkout", return_value=(BASE, MERGED, TREE, [ci.Change("README.md")])), \
             patch.object(ci, "github_get") as github:
            self.assertEqual(ci.select("push", event, "m2")[0], ci.Route("skip"))
            self.assertEqual(ci.select("push", event, "m1")[0], ci.Route("skip"))
            github.assert_not_called()
        with patch.object(ci, "inspect_checkout", side_effect=subprocess.CalledProcessError(1, "git")):
            self.assertEqual(ci.select("push", event, "m2")[0], ci.Route("routine"))

    def test_main_requires_one_integrated_push_and_usable_provider_evidence(self):
        event = {"repository": {"id": REPO}}
        with patch.dict(os.environ, GITHUB_REPOSITORY="test/repo", GITHUB_TOKEN="mock"), \
             patch.object(ci, "inspect_checkout", return_value=(BASE, MERGED, TREE, [ci.Change(READBACK)])), \
             patch.object(ci, "parents_of", return_value=[BASE]) as parent, patch.object(ci, "github_get") as github:
            github.return_value = Mock(side_effect=lambda endpoint, **kwargs: server()[endpoint])
            self.assertEqual(ci.select("push", event, "m2")[0], ci.Route("smoke"))
            github.side_effect = OSError
            self.assertEqual(ci.select("push", event, "m2")[0], ci.Route("routine"))
            github.reset_mock()
            parent.return_value = ["7" * 40]
            self.assertEqual(ci.select("push", event, "m2")[0], ci.Route("routine"))
            github.assert_not_called()

    def test_ci_change_requires_full_pr_coverage_and_reuses_only_exact_full_proof(self):
        event = {"repository": {"id": REPO}, "pull_request": server()[f"pulls/{PR}"]}
        changed = [ci.Change(ci.WORKFLOW), ci.Change(READBACK)]
        with patch.dict(os.environ, GITHUB_REPOSITORY="test/repo", GITHUB_TOKEN="mock", GITHUB_RUN_ATTEMPT=str(ATTEMPT)), \
             patch.object(ci, "inspect_checkout", return_value=(BASE, TESTED, TREE, changed)), \
             patch.object(ci, "parents_of", return_value=[BASE]), patch.object(ci, "github_get") as github:
            self.assertEqual(ci.select("pull_request", event, "m2"),
                             (ci.Route("routine"), ci.evidence_name(ATTEMPT, PR, TESTED, TREE, ci.Route("routine")), ""))
            github.assert_not_called()
        with patch.dict(os.environ, GITHUB_REPOSITORY="test/repo", GITHUB_TOKEN="mock"), \
             patch.object(ci, "inspect_checkout", return_value=(BASE, MERGED, TREE, changed)), \
             patch.object(ci, "parents_of", return_value=[BASE]), patch.object(ci, "github_get") as github:
            github.return_value = Mock(side_effect=lambda endpoint, **kwargs: server()[endpoint])
            self.assertEqual(ci.select("push", event, "m2")[0], ci.Route("routine"))
            full = server(ci.Route("routine"))
            github.return_value = Mock(side_effect=lambda endpoint, **kwargs: full[endpoint])
            self.assertEqual(ci.select("push", event, "m2")[0], ci.Route("smoke"))


class ReuseTests(unittest.TestCase):
    def qualifies(self, data, route=FOCUSED):
        return ci.exact_qualification(lambda endpoint, **params: data[endpoint], REPO, BASE, MERGED, TREE, route)

    def test_exact_tree_can_reuse_current_focused_or_routine(self):
        self.assertTrue(self.qualifies(server()))
        self.assertTrue(self.qualifies(server(ci.Route("routine"))))
        self.assertFalse(self.qualifies(server(), ci.Route("focused", ("market-observations",))))
        self.assertFalse(self.qualifies(server(), ci.Route("routine")))

    def test_missing_or_mismatched_proof_does_not_reuse_a_pass(self):
        paths = {
            (f"commits/{MERGED}/pulls",): [],
            (f"pulls/{PR}", "merged"): False,
            (f"pulls/{PR}", "merge_commit_sha"): "8" * 40,
            (f"pulls/{PR}", "head", "repo", "id"): REPO + 1,
            ("actions/workflows/m2-foundation.yml", "path"): ".github/workflows/other.yml",
            (f"actions/workflows/{WORKFLOW}/runs", "workflow_runs", 0, "head_sha"): "8" * 40,
            (f"actions/workflows/{WORKFLOW}/runs", "workflow_runs", 0, "head_branch"): "other-branch",
            (f"actions/workflows/{WORKFLOW}/runs", "workflow_runs", 0, "conclusion"): "failure",
            (f"actions/workflows/{WORKFLOW}/runs", "workflow_runs", 0, "workflow_id"): WORKFLOW + 1,
            (f"actions/workflows/{WORKFLOW}/runs", "workflow_runs", 0, "pull_requests"): [{"number": PR + 1}],
            (f"actions/runs/{RUN}/artifacts", "artifacts", 0, "expired"): True,
            (f"actions/runs/{RUN}/artifacts", "artifacts", 0, "digest"): None,
            (f"actions/runs/{RUN}/artifacts", "artifacts", 0, "name"): ci.evidence_name(1, PR, TESTED, TREE, FOCUSED),
            (f"actions/runs/{RUN}/attempts/{ATTEMPT}/jobs", "jobs", 0, "run_id"): RUN + 1,
            (f"actions/runs/{RUN}/attempts/{ATTEMPT}/jobs", "jobs", 0, "steps", 0, "conclusion"): "skipped",
            (f"git/commits/{TESTED}", "tree", "sha"): "8" * 40,
            (f"git/commits/{TESTED}", "parents", 0, "sha"): "8" * 40,
            (f"git/commits/{TESTED}", "parents", 1, "sha"): "8" * 40,
        }
        for path, replacement in paths.items():
            with self.subTest(path=path):
                data = server()
                selected = data
                for part in path[:-1]:
                    selected = selected[part]
                selected[path[-1]] = replacement
                self.assertFalse(self.qualifies(data))

    def test_newest_failed_run_cannot_be_bypassed_with_older_success(self):
        data = server()
        runs = data[f"actions/workflows/{WORKFLOW}/runs"]
        newer = copy.deepcopy(runs["workflow_runs"][0])
        newer.update(id=RUN + 1, run_number=newer["run_number"] + 1, conclusion="cancelled")
        runs["workflow_runs"].append(newer)
        runs["total_count"] = 2
        self.assertFalse(self.qualifies(data))


if __name__ == "__main__":
    unittest.main()
