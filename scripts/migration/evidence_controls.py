"""Independently reconcile each historical observation and local processing decision."""

from collections import Counter, defaultdict
from datetime import datetime
from operator import itemgetter
import re

from history import CACHE, CHANGES, RECOMMENDATIONS
from pending import DETAILS, EVENTS, EVENT_STATES, JOBS, JOB_PHASES, JOB_STATES, WORKBENCH
from source_map import SOURCES
from values import require, uuid_string


def _same(actual, expected):
    # In Python, True == 1. Evidence flags and counters must never interchange.
    require(actual.keys() == expected.keys())
    for key, value in expected.items():
        require(type(actual[key]) is type(value) and actual[key] == value)


class _Evidence:
    def __init__(self, projected, identify):
        self.rows = {r["source"]: r for r in projected["rows"]}
        require(len(self.rows) == len(projected["rows"]))
        self.identify = identify
        self.issues = Counter((r["source"], r["reason"]) for r in projected["exceptions"])
        self.fenced = 0

    def check(self, name, raw, reasons, *, recorded=None, **changes):
        fields = raw.copy()
        source = self.identify(name, fields.pop(SOURCES[name].key[0]))
        for key, value in changes.items():
            if value is ...:
                fields.pop(key)
            else:
                fields[key] = value
        if recorded:
            fields["reason"] = reasons[0] if reasons else recorded
        fields.update(stream=name, source=source, disposition="fenced" if reasons else "historical")
        require(source in self.rows)
        _same(self.rows.pop(source), fields)
        self.fenced += int(bool(reasons))
        for reason in reasons:
            self.issues[source, reason] -= 1

    def finish(self, totals, **expected):
        require(not self.rows and not any(self.issues.values()))
        _same(totals, expected)


def _queue_reason(raw, fact):
    # Check the permitted transitions independently of the dispatch mapper.
    # Only a queued CREATE can turn into a different outbound operation.
    if raw["has_dispatch_attempt"]:
        pair = fact["queued_action"], fact["action"]
        if pair == ("CREATE", "CREATE"):
            valid = raw["attempt_inventory_id"] is None
        else:
            valid = ("attempt_remote_lot" in fact
                     and pair in (("CREATE", "UPDATE"), ("UPDATE", "UPDATE"), ("DELETE", "DELETE")))
        if not valid:
            return "invalid_wire_intent"
    else:
        if (fact["queued_action"] == "unknown" or raw["attempt_operation"] is not None
                or raw["attempt_inventory_id"] is not None):
            return "invalid_wire_intent"
        if raw["status"] == "COMPLETED":
            return "missing_wire_intent"
    if "target" not in fact or "attempts" not in fact:
        return "invalid_dispatch_evidence"
    if raw["status"] == "COMPLETED":
        if raw["has_remote_result"] and raw["has_processed_at"] and raw["retry_count"] > 0:
            return "legacy_completion_recorded"
        return "incomplete_completion_evidence"
    if fact["same_target_actions"] > 1:
        return "possible_repeat_dispatch"
    if raw["status"] == "PENDING" and not any(raw[k] for k in (
            "retry_count", "has_dispatch_attempt", "has_remote_result", "has_processed_at")):
        return "pending_without_send_evidence"
    return "unresolved_dispatch"


def _check_queue(queue, projected, identify):
    actions = ("CREATE", "UPDATE", "DELETE")
    states = ("PENDING", "IN_PROGRESS", "REVIEW_REQUIRED", "FAILED", "COMPLETED")
    rows = {r["source"]: r for r in projected["rows"] if r["stream"] == "sync_queue"}
    repeats = Counter()
    for raw in queue:
        action = raw["attempt_operation"] if raw["has_dispatch_attempt"] else raw["operation"]
        local = raw["inventory_id"]
        if type(local) is int and local > 0 and action in actions:
            repeats[local, action] += 1
    for raw in queue:
        source = identify("sync_queue", raw["queue_id"])
        queued, state = raw["operation"], raw["status"]
        action = raw["attempt_operation"] if raw["has_dispatch_attempt"] else queued
        local, remote, retries = raw["inventory_id"], raw["attempt_inventory_id"], raw["retry_count"]
        expected = dict(source=source, stream="sync_queue", state=state if state in states else "unknown",
                        queued_action=queued if queued in actions else "unknown",
                        action=action if action in actions else "unknown",
                        has_dispatch_attempt=raw["has_dispatch_attempt"], has_remote_result=raw["has_remote_result"],
                        has_completion_time=raw["has_processed_at"])
        if not raw["has_dispatch_attempt"] and raw["attempt_operation"] is not None:
            observed = raw["attempt_operation"]
            expected["conflicting_action"] = observed if observed in actions else "unknown"
        if type(local) is int and local > 0:
            expected["target"] = identify("inventory_items", local)
            if action in actions:
                expected["same_target_actions"] = repeats[local, action]
        if type(remote) is int and remote > 0:
            expected["attempt_remote_lot"] = str(remote)
        if type(retries) is int and retries >= 0:
            expected["attempts"] = retries
        reason = _queue_reason(raw, expected)
        expected.update(reason=reason, disposition="historical" if reason == "legacy_completion_recorded" else "fenced")
        require(source in rows)
        _same(rows.pop(source), expected)
    require(not rows)


def _check_acknowledgements(tables, projected, identify):
    name = "inventory_sync_acknowledgements"
    rows = {r["source"]: r for r in projected["rows"] if r["stream"] == name}
    bindings = {r["queue_id"]: r["inventory_id"] for r in tables["sync_queue"]
                if type(r["inventory_id"]) is int and r["inventory_id"] > 0}
    for raw in tables.get(name, []):
        source = identify(name, raw["acknowledgement_id"])
        origin, queue, local = raw["source"], raw["queue_id"], raw["inventory_id"]
        expected = dict(source=source, stream=name,
                        origin=origin if origin in ("dispatch", "reconciliation") else "unknown",
                        has_local_snapshot=raw["has_local_snapshot"], has_remote_snapshot=raw["has_remote_snapshot"])
        if type(queue) is int and queue > 0:
            expected["queue"] = identify("sync_queue", queue)
        if type(local) is int and local > 0:
            expected["target"] = identify("inventory_items", local)
        if ("queue" in expected and "target" in expected and bindings.get(queue) == local
                and expected["origin"] != "unknown" and raw["has_local_snapshot"] and raw["has_remote_snapshot"]):
            expected.update(disposition="historical", reason="revision_observation_only")
        else:
            expected.update(disposition="fenced", reason="unmatched_acknowledgement")
        require(source in rows)
        _same(rows.pop(source), expected)
    require(not rows)


def _check_receipts(receipts, projected, identify):
    name = "inventory_mutation_requests"
    rows = {r["source"]: r for r in projected["rows"] if r["stream"] == name}
    incomplete = Counter()
    for raw in receipts:
        source = identify(name, raw["request_id"])
        expected = dict(source=source, stream=name, disposition="historical", reason="local_mutation_receipt")
        if not (raw["has_request_payload"] is True and raw["has_response_payload"] is True):
            expected.update(disposition="fenced", reason="incomplete_mutation_receipt")
            incomplete[source] += 1
        require(source in rows)
        _same(rows[source], expected)
    require(incomplete == Counter(e["source"] for e in projected["exceptions"]
                                  if e["reason"] == "incomplete_mutation_receipt"))


def _step_reason(raw, fact, links, actions):
    operation, action = raw["operation_id"], raw["action"]
    if "operation" not in fact or type(action) is not str:
        return "invalid_fulfillment_operation"
    if None in links[operation] or len(links[operation]) != 1:
        return "inconsistent_fulfillment_order"
    if "attempts" not in fact or "same_target_actions" not in fact:
        return "invalid_dispatch_evidence"
    if actions[operation, action] > 1:
        return "duplicate_fulfillment_action"
    if fact["state"] == "COMPLETED":
        if fact["has_completion_time"] and fact["has_remote_result"] and fact["attempts"]:
            return "legacy_completion_recorded"
        return "incomplete_completion_evidence"
    if fact["same_target_actions"] > 1:
        return "possible_repeat_dispatch"
    if fact["state"] == "PENDING" and not (fact["attempts"] or fact["has_remote_result"] or fact["has_completion_time"]):
        return "pending_without_send_evidence"
    return "unresolved_dispatch"


def _check_steps(steps, projected, identify):
    name = "order_fulfillment_steps"
    known = ("PACK_STATUS", "TRACKING", "SHIP_STATUS", "DRIVE_THRU")
    states = ("PENDING", "IN_PROGRESS", "REVIEW_REQUIRED", "FAILED", "COMPLETED")
    rows = {r["source"]: r for r in projected["rows"] if r["stream"] == name}
    # Count order-level repeats even when the operation link is unusable.
    # Within a single operation, any missing or conflicting order fences the group.
    links, actions, repeats = defaultdict(set), Counter(), Counter()
    facts = []
    for raw in steps:
        order, operation, action = raw["order_id"], raw["operation_id"], raw["action"]
        state, attempts = raw["state"], raw["attempts"]
        require(type(raw["has_remote_result"]) is bool and type(raw["has_completed_at"]) is bool)
        fact = dict(source=identify(name, raw["step_id"]), stream=name, action=action if action in known else "unknown",
                    state=state if state in states else "unknown", has_remote_result=raw["has_remote_result"],
                    has_completion_time=raw["has_completed_at"])
        if type(attempts) is int and attempts >= 0:
            fact["attempts"] = attempts
        if type(order) is int and order > 0:
            fact["target"] = identify("orders", order)
            if action in known:
                repeats[order, action] += 1
        if type(operation) is str and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", operation):
            fact["operation"] = identify("fulfillment_operation", operation)
            if type(action) is str:
                links[operation].add(order if "target" in fact else None)
                actions[operation, action] += 1
        facts.append((raw, fact))
    for raw, fact in facts:
        if "target" in fact and fact["action"] in known:
            fact["same_target_actions"] = repeats[raw["order_id"], fact["action"]]
        reason = _step_reason(raw, fact, links, actions)
        fact.update(reason=reason, disposition="historical" if reason == "legacy_completion_recorded" else "fenced")
        require(fact["source"] in rows)
        _same(rows.pop(fact["source"]), fact)
    require(not rows)


def _check_workbench(operations, projected, identify):
    rows = {r["source"]: r for r in projected["rows"] if r["stream"] == WORKBENCH}
    # A parent receipt can exist without child detail rows. Check it in its own right.
    for raw in operations:
        source = identify(WORKBENCH, raw["operation_id"])
        status = raw["status"]
        state = status if status in ("queued", "running", "completed", "failed") else "unknown"
        expected = dict(source=source, stream=WORKBENCH, state=state,
                        disposition="fenced", reason="invalid_workbench_totals")
        counts = {key: raw[key] for key in ("selection_count", "processed", "succeeded", "failed")}
        if all(type(value) is int and value >= 0 for value in counts.values()):
            expected.update(counts)
            selected = counts["selection_count"]
            if state != "completed":
                expected["reason"] = "unresolved_workbench_operation"
            elif selected > 0 and (counts["processed"], counts["succeeded"], counts["failed"]) == (selected, selected, 0):
                expected.update(disposition="historical", reason="workbench_completion_recorded")
        require(source in rows)
        _same(rows.pop(source), expected)
    require(not rows)


def check_journals(tables, projected, identify):
    """Verify each dispatch, receipt and pending client command against the original evidence."""
    _check_queue(tables["sync_queue"], projected, identify)
    _check_steps(tables["order_fulfillment_steps"], projected, identify)
    _check_workbench(tables[WORKBENCH], projected, identify)
    _check_acknowledgements(tables, projected, identify)
    _check_receipts(tables["inventory_mutation_requests"], projected, identify)
    servers = {
        "client_inventory": ("inventory_mutation_requests", "request_id"),
        "client_workbench": ("inventory_workbench_operations", "operation_id"),
    }
    requests = Counter(uuid_string(row["request_id"]) for name in servers for row in tables[name]
                       if row["request_id"] is not None)
    rows = {r["source"]: r for r in projected["rows"] if r["stream"] in servers}
    for name, (server, key) in servers.items():
        receipts = {r[key] for r in tables[server]}
        for raw in tables[name]:
            source = identify(name, raw["journal_id"])
            request = raw["request_id"]
            expected = dict(source=source, stream=name, disposition="fenced", reason="unidentified_client_request")
            if request is not None:
                expected.update(request=identify("client_request", request), reason="pending_client_request")
                if request in receipts:
                    expected["candidate_receipt"] = identify(server, request)
                if name == "client_inventory":
                    version = raw["receipt_protocol_version"]
                    expected["receipt_protocol_v1"] = type(version) is int and version == 1
                    if not expected["receipt_protocol_v1"]:
                        expected["reason"] = "unverified_receipt_protocol"
                if requests[request] > 1:
                    expected["reason"] = "duplicate_client_request"
            require(source in rows)
            _same(rows.pop(source), expected)
    require(not rows)
    fenced = Counter((r["source"], r["reason"]) for r in projected["rows"] if r["disposition"] == "fenced")
    require(fenced == Counter((r["source"], r["reason"]) for r in projected["exceptions"]))
    total = len(projected["rows"])
    _same(projected["counts"], dict(total=total, fenced=fenced.total(), historical=total - fenced.total()))


def check_history(tables, projected, identify):
    evidence = _Evidence(projected, identify)
    scope = itemgetter("item_type", "item_no", "color_id", "condition")
    lots = {r["inventory_id"]: r for r in tables["inventory_items"]}
    counts = Counter(scope(r) for r in lots.values())
    bound = defaultdict(list)
    for row in lots.values():
        if row["bl_inventory_id"] is not None:
            bound[row["bl_inventory_id"]].append(row)

    for row in tables[CHANGES]:
        local = row["inventory_id"]
        reasons = [] if local in lots else ["unmatched_price_change"]
        evidence.check(CHANGES, row, reasons, inventory_id=..., lot=identify("inventory_items", local), currency=None)
    for row in tables[RECOMMENDATIONS]:
        matches = counts[scope(row)]
        reasons = [] if matches else ["unmatched_price_recommendation"]
        pending = row["review_status"] == "pending"
        if pending and row["review_required"]:
            reasons.append("pending_price_review")
        reviewed = row["reviewed_at"]
        if (pending != (reviewed is None) or
                reviewed and datetime.fromisoformat(reviewed) < datetime.fromisoformat(row["recorded_at"])):
            reasons.append("inconsistent_price_review")
        evidence.check(RECOMMENDATIONS, row, reasons, matching_lots=matches)

    matched = 0
    for row in tables[CACHE]:
        remote = row["bl_inventory_id"]
        candidates = bound.pop(remote, [])
        lot = recorded = None
        if len(candidates) == 1:
            matched += 1
            lot = identify("inventory_items", candidates[0]["inventory_id"])
            recorded = candidates[0]["quantity"]
            reasons = [] if recorded == row["quantity"] else ["cached_quantity_difference"]
        else:
            reasons = ["ambiguous_cached_binding" if candidates else "unmatched_cached_binding"]
        evidence.check(CACHE, row, reasons, bl_inventory_id=str(remote), lot=lot, recorded_quantity=recorded)

    missing = Counter()
    for candidates in bound.values():
        for row in candidates:
            kind = "positive" if row["quantity"] else "zero"
            missing[kind] += 1
            if tables[CACHE]:
                source = identify("inventory_items", row["inventory_id"])
                evidence.issues[source, "missing_cached_binding_" + kind] -= 1
    evidence.finish(projected["controls"], price_changes=len(tables[CHANGES]),
                    recommendations=len(tables[RECOMMENDATIONS]), cache_observations=len(tables[CACHE]),
                    matched_cache_rows=matched, bound_lots=sum(r["bl_inventory_id"] is not None for r in lots.values()),
                    missing_cache_positive=missing["positive"], missing_cache_zero=missing["zero"],
                    fenced_rows=evidence.fenced)


def _operation_failure(parent, group):
    if parent is None:
        return "missing_workbench_parent"
    total = len(group)
    ok = sum(r["success"] for r in group)
    if (parent["selection_count"], parent["processed"], parent["succeeded"], parent["failed"]) != (
            total, total, ok, total - ok):
        return "workbench_row_totals_disagree"
    if parent["status"] != "completed" or total != ok:
        return "unsettled_workbench_parent"
    targets = [r["inventory_id"] for r in group if r["inventory_id"] is not None]
    if len(targets) != len(set(targets)):
        return "repeated_workbench_target"


def _job_failures(row):
    if row["status"] != "completed" or row["phase"] != "completed":
        return ["unsettled_repricing_job"]
    if not (row["has_completed_at"] and row["has_terminal_result"] and row["attempt_count"] > 0):
        return ["incomplete_repricing_evidence"]
    if (row["failed_items"] or row["processed_items"] != row["total_items"]
            or row["processed_items"] - row["skipped_items"] != row["succeeded_items"]):
        return ["repricing_totals_disagree"]
    return []


def check_pending(tables, projected, identify):
    evidence = _Evidence(projected, identify)
    lots = {r["inventory_id"] for r in tables["inventory_items"]}
    parents = {r["operation_id"]: r for r in tables[WORKBENCH]}
    groups = defaultdict(list)
    for row in tables[DETAILS]:
        groups[row["operation_id"]].append(row)
    for key, children in groups.items():
        failure = _operation_failure(parents.get(key), children)
        for row in children:
            target = row["inventory_id"]
            reasons = [failure] if failure else []
            if not reasons and target not in lots:
                reasons.append("unresolved_workbench_target")
            if not reasons and not (row["success"] and row["has_before_state"] and row["has_after_state"]):
                reasons.append("incomplete_workbench_row")
            link = {} if target is None else {"target": identify("inventory_items", target)}
            evidence.check(DETAILS, row, reasons, recorded="workbench_row_recorded", operation_id=...,
                           inventory_id=..., operation=identify(WORKBENCH, key), **link)

    for row in tables[JOBS]:
        evidence.check(JOBS, row, _job_failures(row), recorded="repricing_completion_recorded",
                       status=row["status"] if row["status"] in JOB_STATES else "unknown",
                       phase=row["phase"] if row["phase"] in JOB_PHASES else "unknown")
    for row in tables[EVENTS]:
        state = row["processing_status"]
        reasons = [] if state in ("ignored", "processed") else ["unsettled_notification"]
        evidence.check(EVENTS, row, reasons, recorded="notification_disposition_recorded",
                       processing_status=state if state in EVENT_STATES else "unknown")
    total = sum(len(tables[name]) for name in (DETAILS, JOBS, EVENTS))
    evidence.finish(projected["controls"], total=total, historical=total - evidence.fenced, fenced=evidence.fenced,
                    workbench_rows=len(tables[DETAILS]), workbench_successes=sum(r["success"] for r in tables[DETAILS]),
                    repricing_jobs=len(tables[JOBS]), repricing_processed=sum(r["processed_items"] for r in tables[JOBS]),
                    notifications=len(tables[EVENTS]))
