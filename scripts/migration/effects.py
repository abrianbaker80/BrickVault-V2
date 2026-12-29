"""Offline dispositions for projected V1 operations. Nothing here can dispatch.

A has_* flag is a literal boolean projected inside the source boundary. Use
non-null timestamps and meaningful object evidence, excluding SQL/JSON null
and empty objects. Keep the original requests, results and snapshots in the
restricted archive. A journal_id is stable for one persisted command in one
workstation/profile/backend slot. A later command gets a new journal_id.
Never export the preference key, backend or command.
Project unreadable journal request IDs and absent protocol markers as null.
"""

from collections import Counter
from uuid import UUID


QUEUE = "sync_queue"
RECEIPTS = "inventory_mutation_requests"
STEPS = "order_fulfillment_steps"
ACKS = "inventory_sync_acknowledgements"
WORKBENCH = "inventory_workbench_operations"
CLIENTS = {"client_workbench": WORKBENCH, "client_inventory": RECEIPTS}

FIELDS = {
    QUEUE: (
        "queue_id", "inventory_id", "operation", "status", "retry_count",
        "has_dispatch_attempt", "attempt_operation", "attempt_inventory_id",
        "has_remote_result", "has_processed_at",
    ),
    RECEIPTS: ("request_id", "has_request_payload", "has_response_payload"),
    STEPS: (
        "step_id", "operation_id", "order_id", "action", "state", "attempts",
        "has_remote_result", "has_completed_at",
    ),
    ACKS: (
        "acknowledgement_id", "queue_id", "inventory_id", "source",
        "has_local_snapshot", "has_remote_snapshot",
    ),
    WORKBENCH: ("operation_id", "status", "selection_count", "processed", "succeeded", "failed"),
    "client_workbench": ("journal_id", "request_id"),
    "client_inventory": ("journal_id", "request_id", "receipt_protocol_version"),
}
KEYS = {name: fields[:1] for name, fields in FIELDS.items()}


def _uuid(value):
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _positive(value):
    return type(value) is int and value > 0


def _validate(name, row):
    if not isinstance(row, dict) or row.keys() != set(FIELDS[name]):
        raise ValueError("Invalid operation projection")
    valid_key = _positive if name in (QUEUE, STEPS) else _uuid
    if not valid_key(row[KEYS[name][0]]):
        raise ValueError("Invalid operation identity")
    if any(type(value) is not bool for field, value in row.items() if field.startswith("has_")):
        raise ValueError("Invalid operation evidence flag")


def _action(name, row):
    if name == STEPS:
        return row["action"]
    # A second queued CREATE can turn into a signed UPDATE after the first
    # binds the lot. The durable attempt is the actual outbound intent.
    return row["attempt_operation"] if row["has_dispatch_attempt"] else row["operation"]


def _dispatch(name, row, identify, same_target_actions, repeated=False):
    """A V1 completion is legacy history only, never a fresh provider observation."""
    queue = name == QUEUE
    if queue:
        actions = ("CREATE", "UPDATE", "DELETE")
        action, state, attempts = _action(name, row), row["status"], row["retry_count"]
        target, key = "inventory_items", row["inventory_id"]
        finished = row["has_processed_at"]
    else:
        actions = ("PACK_STATUS", "TRACKING", "SHIP_STATUS", "DRIVE_THRU")
        action, state, attempts = row["action"], row["state"], row["attempts"]
        target, key = "orders", row["order_id"]
        finished = row["has_completed_at"]

    known_states = ("PENDING", "IN_PROGRESS", "REVIEW_REQUIRED", "FAILED", "COMPLETED")
    detail = {
        "action": action if action in actions else "unknown",
        "state": state if state in known_states else "unknown",
        "has_remote_result": row["has_remote_result"],
        "has_completion_time": finished,
    }
    # A missing or contradictory wire record must not hide a known target
    # from binding checks, or erase the source counter and repeat evidence.
    if type(attempts) is int and attempts >= 0:
        detail["attempts"] = attempts
    if _positive(key):
        detail["target"] = identify(target, key)
        if action in actions:
            detail["same_target_actions"] = same_target_actions[name, key, action]
    if queue:
        attempted = row["has_dispatch_attempt"]
        planned, remote = row["operation"], row["attempt_inventory_id"]
        detail["has_dispatch_attempt"] = attempted
        detail["queued_action"] = planned if planned in actions else "unknown"
        # An inconsistent interchange can supply an action while denying
        # the existence of a dispatch. Preserve that contradiction separately.
        if not attempted and row["attempt_operation"] is not None:
            marker = row["attempt_operation"]
            detail["conflicting_action"] = marker if marker in actions else "unknown"
        if _positive(remote):
            detail["attempt_remote_lot"] = str(remote)
        if (planned not in actions
                or (not attempted and (row["attempt_operation"] is not None or remote is not None))
                or (attempted and (action not in actions
                                   or (action != planned and (planned, action) != ("CREATE", "UPDATE"))
                                   or (action == "CREATE" and remote is not None)
                                   or (action != "CREATE" and not _positive(remote))))):
            return "fenced", "invalid_wire_intent", detail
        if not attempted and state == "COMPLETED":
            return "fenced", "missing_wire_intent", detail
    else:
        if _uuid(row["operation_id"]):
            detail["operation"] = identify("fulfillment_operation", row["operation_id"])
        if "operation" not in detail or not isinstance(action, str):
            return "fenced", "invalid_fulfillment_operation", detail
    if "attempts" not in detail or "same_target_actions" not in detail:
        return "fenced", "invalid_dispatch_evidence", detail
    if repeated:
        return "fenced", "duplicate_fulfillment_action", detail
    if state == "COMPLETED":
        if finished and row["has_remote_result"] and attempts > 0:
            return "historical", "legacy_completion_recorded", detail
        return "fenced", "incomplete_completion_evidence", detail
    if detail["same_target_actions"] > 1:
        return "fenced", "possible_repeat_dispatch", detail
    if state == "PENDING" and not (
        attempts or row.get("has_dispatch_attempt") or row["has_remote_result"] or finished
    ):
        return "fenced", "pending_without_send_evidence", detail
    return "fenced", "unresolved_dispatch", detail


def _workbench(row):
    state = row["status"]
    detail = {"state": state if state in ("queued", "running", "completed", "failed") else "unknown"}
    counts = {field: row[field] for field in ("selection_count", "processed", "succeeded", "failed")}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        return "fenced", "invalid_workbench_totals", detail
    detail.update(counts)
    if state != "completed":
        return "fenced", "unresolved_workbench_operation", detail
    if not (
        row["selection_count"] == row["processed"] == row["succeeded"] > 0 and row["failed"] == 0
    ):
        return "fenced", "invalid_workbench_totals", detail
    return "historical", "workbench_completion_recorded", detail


def _acknowledgement(row, queues, identify):
    origin = row["source"]
    detail = {
        "origin": origin if origin in ("dispatch", "reconciliation") else "unknown",
        "has_local_snapshot": row["has_local_snapshot"],
        "has_remote_snapshot": row["has_remote_snapshot"],
    }
    if _positive(row["queue_id"]):
        detail["queue"] = identify(QUEUE, row["queue_id"])
    if _positive(row["inventory_id"]):
        detail["target"] = identify("inventory_items", row["inventory_id"])
    if (
        "queue" not in detail or "target" not in detail
        or queues.get(row["queue_id"]) != row["inventory_id"]
        or detail["origin"] == "unknown"
        or not row["has_local_snapshot"] or not row["has_remote_snapshot"]
    ):
        return "fenced", "unmatched_acknowledgement", detail
    # The snapshots document a matching revision. They cannot clear a queue fence.
    return "historical", "revision_observation_only", detail


def _journal(name, row, requests, server_keys, identify):
    detail = {}
    request = row["request_id"]
    if not _uuid(request):
        return "fenced", "unidentified_client_request", detail
    detail["request"] = identify("client_request", request)
    server = CLIENTS[name]
    if request in server_keys:
        # ID agreement cannot verify that the original command was identical.
        detail["candidate_receipt"] = identify(server, request)
    if name == "client_inventory":
        version = row["receipt_protocol_version"]
        detail["receipt_protocol_v1"] = type(version) is int and version == 1
    if requests[request] > 1:
        return "fenced", "duplicate_client_request", detail
    if detail.get("receipt_protocol_v1") is False:
        return "fenced", "unverified_receipt_protocol", detail
    return "fenced", "pending_client_request", detail


def stage_effects(tables, identify):
    """Classify each projected source once, in deterministic order. No replay path."""
    keys = {name: set() for name in FIELDS}
    for name in FIELDS:
        if not isinstance(tables.get(name, []), list):
            raise ValueError("Invalid operation collection")
        for row in tables.get(name, []):
            _validate(name, row)
            key = row[KEYS[name][0]]
            if key in keys[name]:
                raise ValueError("Duplicate operation identity")
            keys[name].add(key)

    queues = {
        row["queue_id"]: row["inventory_id"] for row in tables.get(QUEUE, [])
        if _positive(row["inventory_id"])
    }
    same_target_actions = Counter(
        (name, row[key], _action(name, row))
        for name, key in ((QUEUE, "inventory_id"), (STEPS, "order_id"))
        for row in tables.get(name, []) if _positive(row[key]) and isinstance(_action(name, row), str)
    )
    actions = Counter()
    order_for_operation = {}
    conflicting_orders = set()
    for step in tables.get(STEPS, []):
        operation, order = step["operation_id"], step["order_id"]
        if _uuid(operation) and isinstance(step["action"], str):
            actions[operation, step["action"]] += 1
            if not _positive(order) or order_for_operation.setdefault(operation, order) != order:
                conflicting_orders.add(operation)
    client_requests = Counter(
        row["request_id"] for name in CLIENTS for row in tables.get(name, []) if _uuid(row["request_id"])
    )

    rows = []
    sources = set()
    exceptions = []
    for name in FIELDS:
        for row in sorted(tables.get(name, []), key=lambda item: item[KEYS[name][0]]):
            source = identify(name, row[KEYS[name][0]])
            if source in sources:
                raise ValueError("Conflicting operation source IDs")
            sources.add(source)
            if name == QUEUE:
                result = _dispatch(name, row, identify, same_target_actions)
            elif name == STEPS:
                valid = _uuid(row["operation_id"]) and isinstance(row["action"], str)
                repeated = valid and actions[row["operation_id"], row["action"]] > 1
                result = _dispatch(name, row, identify, same_target_actions, repeated)
                if valid and row["operation_id"] in conflicting_orders:
                    result = "fenced", "inconsistent_fulfillment_order", result[2]
            elif name == RECEIPTS:
                if row["has_request_payload"] and row["has_response_payload"]:
                    result = "historical", "local_mutation_receipt", {}
                else:
                    result = "fenced", "incomplete_mutation_receipt", {}
            elif name == ACKS:
                result = _acknowledgement(row, queues, identify)
            elif name == WORKBENCH:
                result = _workbench(row)
            else:
                result = _journal(name, row, client_requests, keys[CLIENTS[name]], identify)
            disposition, reason, detail = result
            rows.append({
                "source": source, "stream": name, "disposition": disposition, "reason": reason, **detail,
            })
            if disposition == "fenced":
                exceptions.append({"reason": reason, "source": source})

    counts = {"total": len(rows), "fenced": len(exceptions), "historical": len(rows) - len(exceptions)}
    return {"rows": rows, "counts": counts, "exceptions": exceptions}
