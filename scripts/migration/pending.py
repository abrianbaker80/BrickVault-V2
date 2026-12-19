"""Preserve local processing evidence, with no notification, sync or job replay."""

from collections import Counter

from values import integer, require, uuid_string

WORKBENCH = "inventory_workbench_operations"
DETAILS = "inventory_workbench_operation_rows"
JOBS = "inventory_repricing_jobs"
EVENTS = "bricklink_notification_events"
COUNTERS = ("total_items", "processed_items", "succeeded_items", "failed_items", "skipped_items", "attempt_count")
JOB_STATES = ("queued", "running", "completed", "completed_with_errors", "failed", "cancelled")
JOB_PHASES = ("queued", "claiming", "previewing", "applying", "finalizing", "completed", "failed", "cancelled")
EVENT_STATES = ("received", "processed", "ignored", "error")
FIELDS = {
    DETAILS: ("row_id", "operation_id", "inventory_id", "success", "has_before_state",
              "has_after_state", "has_sync_result"),
    JOBS: ("job_id", "status", "phase", *COUNTERS, "has_terminal_result", "has_completed_at"),
    EVENTS: ("notification_event_row_id", "processing_status"),
}


def _projection(tables, name):
    fields = FIELDS[name]
    incoming = tables.get(name, [])
    require(isinstance(incoming, list))
    records = {}
    for row in incoming:
        require(isinstance(row, dict) and row.keys() == set(fields))
        key = row[fields[0]]
        if name == JOBS:
            uuid_string(key)
        else:
            integer(key)
        require(key not in records)
        for field in fields:
            if field.startswith("has_") or field == "success":
                require(type(row[field]) is bool)
        records[key] = row
    return [records[key] for key in sorted(records)]


def _operation_evidence(tables, records):
    parents = {}
    for row in tables.get(WORKBENCH, []):
        key = uuid_string(row["operation_id"])
        require(key not in parents)
        parents[key] = row
    seen, successes, targets = Counter(), Counter(), Counter()
    for row in records:
        key = uuid_string(row["operation_id"])
        seen[key] += 1
        successes[key] += row["success"]
        if row["inventory_id"] is not None:
            targets[key, integer(row["inventory_id"])] += 1

    # Check every observed group against the parent. Do not synthesize a
    # child for an operation whose only evidence is its parent receipt.
    problems = {}
    for key, count in seen.items():
        parent = parents.get(key)
        if parent is None:
            problems[key] = "missing_workbench_parent"
            continue
        expected = (count, count, successes[key], count - successes[key])
        actual = tuple(integer(parent[k], 0) for k in ("selection_count", "processed", "succeeded", "failed"))
        if actual != expected:
            problems[key] = "workbench_row_totals_disagree"
        elif parent["status"] != "completed" or parent["failed"]:
            problems[key] = "unsettled_workbench_parent"
    for (key, _), count in targets.items():
        if count > 1:
            problems.setdefault(key, "repeated_workbench_target")
    return problems


def _workbench(row, problems, inventory, identify):
    key, target = row["operation_id"], row["inventory_id"]
    evidence = {k: row[k] for k in ("success", "has_before_state", "has_after_state", "has_sync_result")}
    evidence["operation"] = identify(WORKBENCH, key)
    if target is not None:
        evidence["target"] = identify("inventory_items", target)
    if key in problems:
        return "fenced", problems[key], evidence
    if target is None or target not in inventory:
        return "fenced", "unresolved_workbench_target", evidence
    if not row["success"] or not row["has_before_state"] or not row["has_after_state"]:
        return "fenced", "incomplete_workbench_row", evidence
    # Sync evidence may be absent on a local-only operation. Neither its
    # presence nor a successful local row establishes remote completion.
    return "historical", "workbench_row_recorded", evidence


def _job(row):
    status = row["status"] if row["status"] in JOB_STATES else "unknown"
    phase = row["phase"] if row["phase"] in JOB_PHASES else "unknown"
    counts = {k: integer(row[k], 0) for k in COUNTERS}
    detail = dict(status=status, phase=phase, has_terminal_result=row["has_terminal_result"],
                  has_completed_at=row["has_completed_at"], **counts)
    if status != "completed" or phase != "completed":
        return "fenced", "unsettled_repricing_job", detail
    if not (row["has_terminal_result"] and row["has_completed_at"] and counts["attempt_count"]):
        return "fenced", "incomplete_repricing_evidence", detail
    accounted = counts["succeeded_items"] + counts["skipped_items"]
    if counts["failed_items"] or not counts["total_items"] == counts["processed_items"] == accounted:
        return "fenced", "repricing_totals_disagree", detail
    return "historical", "repricing_completion_recorded", detail


def _notification(row):
    state = row["processing_status"]
    if state not in EVENT_STATES:
        state = "unknown"
    if state in ("processed", "ignored"):
        return "historical", "notification_disposition_recorded", {"processing_status": state}
    return "fenced", "unsettled_notification", {"processing_status": state}


def stage_pending(tables, identify):
    """One disposition per projected workbench detail, repricing job or notification."""
    records = {name: _projection(tables, name) for name in FIELDS}
    problems = _operation_evidence(tables, records[DETAILS])
    inventory = {integer(row["inventory_id"]) for row in tables.get("inventory_items", [])}
    rows, issues, seen = [], [], set()
    for name, items in records.items():
        for row in items:
            source = identify(name, row[FIELDS[name][0]])
            require(source not in seen)
            seen.add(source)
            if name == DETAILS:
                disposition, reason, detail = _workbench(row, problems, inventory, identify)
            elif name == JOBS:
                disposition, reason, detail = _job(row)
            else:
                disposition, reason, detail = _notification(row)
            rows.append(dict(source=source, stream=name, disposition=disposition, reason=reason, **detail))
            if disposition == "fenced":
                issues.append(dict(source=source, reason=reason))
    controls = dict(total=len(rows), historical=len(rows) - len(issues), fenced=len(issues),
                    workbench_rows=len(records[DETAILS]),
                    workbench_successes=sum(r["success"] for r in records[DETAILS]),
                    repricing_jobs=len(records[JOBS]),
                    repricing_processed=sum(r["processed_items"] for r in records[JOBS]),
                    notifications=len(records[EVENTS]))
    return dict(rows=rows, exceptions=issues, controls=controls)
