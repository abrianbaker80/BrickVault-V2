"""Follow a Workbench listing intent through the supervised fictional store."""

import json
from uuid import uuid4
from threading import Thread

from publication_simulator import PublicationStore, server_for
from verify_focused import isolated_instance
from runtime import start, stop
from verify_publication import operator, simulator


def qualify_issuer_closure(instance, simulator_port):
    from verify import Browser
    from verify_lot_ownership import signed_in

    client = signed_in(Browser, instance)
    page = "marketplace/inventory-reconciliation"
    original_id = str(uuid4())
    route = f"marketplace/publication/issuer-closures/{original_id}"

    def reconcile(port):
        request = client.call(page, "POST", {"commandId": str(uuid4()), "inventoryId": None})
        result = json.loads(operator(instance, "collect-inventory-reconciliation", "--simulator-port", str(port)))
        assert result["requestId"] == request["id"]
        return client.call(f"{page}/{request['id']}")["attempt"]

    original = {"commandId": original_id, "offerId": str(uuid4()), "token": "former generation authority",
                "operation": "create", "targetQuantity": 1, "reason": "Original lost request for a simulator set",
                "terms": {"description": "Fictional listing"}}
    command = {"reason": "Inspected restored simulator inventory and recorded remaining uncertainty",
               "intentId": None, "originalIntent": original, "originalResolution": None}
    first = reconcile(simulator_port)
    assert first["status"] == "complete"
    command["reconciliationId"] = first["id"]
    instance.sql(f"""
        UPDATE brickvault.sim_inventory_reconciliation_requests SET requested_at=clock_timestamp()-interval '6 minutes'
        WHERE id='{first['id']}';
        UPDATE brickvault.sim_inventory_reconciliation_starts SET started_at=clock_timestamp()-interval '6 minutes'
        WHERE request_id='{first['id']}';
        UPDATE brickvault.sim_inventory_reconciliation_outcomes SET finished_at=clock_timestamp()-interval '6 minutes'
        WHERE request_id='{first['id']}';
    """)
    assert client.call(route, "POST", command, expected=409)["code"] == "publication_issuer_evidence_unqualified"
    fresh = reconcile(simulator_port)
    with simulator(PublicationStore()) as other_port:
        wrong = reconcile(other_port)
    assert wrong["status"] == "partial" and wrong["reason"] == "simulator_identity_unverified"
    command["reconciliationId"] = wrong["id"]
    assert client.call(route, "POST", command, expected=409)["code"] == "publication_issuer_evidence_unqualified"
    command["reconciliationId"] = fresh["id"]
    assert client.call(route, "POST", command, expected=409)["code"] == "publication_issuer_evidence_unqualified"
    fresh = reconcile(simulator_port)
    command["reconciliationId"] = fresh["id"]
    assert client.call(route)["evidence"]["id"] == fresh["id"]
    assert client.call(route, "POST", command, headers={"X-Workspace-Id": str(uuid4())},
                       expected=409)["code"] == "workspace_mismatch"
    receipt = client.call(route, "POST", command)
    assert receipt["externalOutcome"] == "unknown" and receipt["originalIntent"]["offerId"] == original["offerId"]
    assert client.call(route, "POST", command) == receipt
    assert client.call(route)["closure"] == receipt
    recent = client.call("marketplace/publication/issuer-closures")["closures"]
    assert recent[0] == {"commandId": original_id, "recordedAt": receipt["recordedAt"], "reason": command["reason"]}
    assert client.call(route, "POST", {**command, "reason": "A different reason for the same command"},
                       expected=409)["code"] == "publication_issuer_closure_conflict"
    rejection = client.call("marketplace/publication/intents", "POST", original, expected=409)
    assert rejection["code"] == "publication_issuer_closed"

    target_id, review_id = str(uuid4()), str(uuid4())
    review = {"commandId": review_id, "reviewToken": "former review authority", "resolution": "refresh",
              "reason": "Original lost request to review simulator inventory"}
    review_route = f"marketplace/publication/issuer-closures/{review_id}"
    review_receipt = client.call(review_route, "POST", {
        **command, "intentId": target_id, "originalIntent": None, "originalResolution": review,
    })
    assert review_receipt["intentId"] == target_id and review_receipt["originalResolution"] == review
    review_denied = client.call(f"marketplace/publication/{target_id}/resolve", "POST", review, expected=409)
    assert review_denied["code"] == "publication_issuer_closed"
    assert instance.sql("SELECT count(*) FROM brickvault.sim_publication_intents;") == "0"


def qualify_publication_workbench(lab, port, run_tests):
    store = PublicationStore()
    with server_for(store, 0) as server, isolated_instance(lab, "publication-workbench", port) as instance:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            target = ("--simulator-port", str(server.server_port))
            operator(instance, "configure-publication", *target)
            operator(instance, "disable-publication")
            stop(instance)
            # Render the restored runtime's generation, retained pin, and still-running simulator.
            instance.config["publicationStoreId"] = str(store.store_id)
            instance.config["publicationRecovery"] = {"target": instance.database, "generation": str(uuid4())}
            instance.save()
            start(instance)
            operator(instance, "qualify-restored-publisher", *target, "--prior-publisher-stopped",
                     "--reason", "Reconciled retained local simulator after restore")
            qualify_issuer_closure(instance, server.server_port)
            operator(instance, "configure-inventory-reconciliation", *target)
            operator(instance, "configure-publication", *target)
            run_tests(instance, "publication")
            with store.lock:
                assert [request[0] for request in store.requests if request[0] != "GET"] == ["POST"]
                lot, = store.lots.values()
                assert lot["quantity"] == 1 and lot["description"] == "Original box and printed instructions included"
        finally:
            server.shutdown()
            thread.join()
