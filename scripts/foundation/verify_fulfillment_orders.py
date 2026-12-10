"""Exercise M5 fulfillment queues and private order terms through the signed-in workspace."""
from copy import deepcopy
import json
from uuid import uuid4

from inventory_simulator import running_simulator
from order_simulator import SimulatedOrders, order_documents
from verify_focused import isolated_instance
from verify_lot_ownership import signed_in
from verify_order_discovery import scan
from verify_order_revisions import collect


def qualify_fulfillment_orders(lab, port, browser_type, run_tests):
    with isolated_instance(lab, "fulfillment-orders", port) as instance:
        client = signed_in(browser_type, instance)
        orders_route = "fulfillment/orders"
        browser_type(instance).call(orders_route, expected=401)
        assert client.call(orders_route)["counts"]["all"] == 0
        store = SimulatedOrders()
        store.filed.clear()
        ids = [71061, 71062, 71063, 71064]
        for order in ids:
            store.record(order, filed=False)
        documents = {order: order_documents(order) for order in ids}
        del documents[71061][0]["data"]["shipping"]["address"]["full"]
        documents[71062][0]["data"]["shipping"]["method"] = "Local pickup"
        documents[71064][0]["data"]["status"] = "SHIPPED"
        for order, pair in documents.items():
            store.set_documents(order, *pair)
        tested = 71063
        route = f"{orders_route}/{tested}"

        def reload(version, *, street=None, payment=None):
            header, items = deepcopy(documents[tested])
            if street is not None:
                header["data"]["shipping"]["address"]["full"] = street
            if payment is not None:
                header["data"]["payment"]["status"] = payment
            for doc in (header, items):
                doc["meta"]["simulator_revision"] = version
            store.set_documents(tested, header, items)
            return collect(instance, simulator_port, order_id=tested)

        with running_simulator(store) as simulator_port:
            scan(instance, simulator_port, str(uuid4()))
            assert client.call(route)["order"]["nextAction"] == "await-contents"
            for order in ids:
                assert collect(instance, simulator_port, order_id=order)["status"] == "accepted"
            received = client.call(route)
            assert received["order"]["addressState"] == "original" and received["effectiveAddress"]["recipient"] == "Training Recipient"
            assert received["terms"]["paymentMethod"] == "Training payment" and received["terms"]["paymentCurrency"] == "USD"
            assert len(received["lines"]) == 2 and received["timeline"]
            assert client.call(orders_route + "/71061")["order"]["addressState"] == "missing"
            assert client.call(orders_route + "/71064")["order"]["nextAction"] == "review-handoff"
            first = client.call(orders_route + "?limit=2")
            second = client.call(orders_route + "?limit=2&before=" + first["nextBefore"])
            assert [int(r["orderId"]) for r in first["orders"] + second["orders"]] == list(reversed(ids))
            for key, count in first["counts"].items():
                page = client.call(orders_route + "?filter=" + key)
                assert count == len(page["orders"]) and page["counts"] == first["counts"]
            assert [r["orderId"] for r in client.call(orders_route + "?filter=pickup")["orders"]] == ["71062"]
            assert "Training Recipient" not in json.dumps(first)
            assert "Training Recipient" not in json.dumps(client.call(f"marketplace/orders/{tested}/revisions"))
            client.call(orders_route + "?filter=unknown", expected=400)
            client.call(orders_route + "?before=0", expected=400)
            client.call(route + "?before=intake." + str(uuid4()), expected=400)
            new_street = "8 Fictional Road\nExample Borough"
            assert reload(2, street=new_street)["status"] == "accepted"
            changed = client.call(route)
            assert changed["order"]["revision"] == 2 and changed["order"]["addressState"] == "changed"
            assert changed["effectiveAddress"] is None and changed["originalAddress"] == received["originalAddress"]
            assert changed["terms"]["address"]["full"] == new_street
            cmd = dict(commandId=str(uuid4()), orderId=str(tested), revision=2, expectedReviewId=None,
                       action="approve", address=None, reason="Compared the updated fictional destination")
            receipt = client.call("fulfillment/address-reviews", "POST", cmd)
            assert client.call("fulfillment/address-reviews", "POST", cmd) == receipt
            assert client.call("fulfillment/address-reviews", "POST", {**cmd, "reason": "Different reason"}, expected=409)["code"] == "command_mismatch"
            stale = {**cmd, "commandId": str(uuid4())}
            assert client.call("fulfillment/address-reviews", "POST", stale, expected=409)["code"] == "address_review_stale"
            approved = client.call(route)
            assert approved["effectiveAddress"]["full"] == new_street and approved["order"]["addressState"] == "approved"
            assert approved["addressReview"]["commandId"] == cmd["commandId"]
            assert reload(3, street=new_street, payment="Settled")["status"] == "accepted"
            assert client.call(route)["addressReview"]["commandId"] == cmd["commandId"]
            assert reload(3, street=new_street, payment="Disputed")["status"] == "review"
            assert client.call(route)["order"]["nextAction"] == "review-contents"
            stale.update(revision=3, expectedReviewId=cmd["commandId"])
            assert client.call("fulfillment/address-reviews", "POST", stale, expected=409)["code"] == "address_review_stale"
            assert reload(4)["status"] == "accepted"
            reverted = client.call(route)
            assert reverted["order"]["addressState"] == "changed" and reverted["addressReview"] is None
            assert reverted["terms"]["address"] == received["originalAddress"]
            assert any(e["kind"] == "address" and e["address"]["full"] == new_street for e in reverted["timeline"])
        if run_tests:
            run_tests(instance, "fulfillment-orders")
        for name in ("api.log", "worker.log", "gateway.log", "postgres.log"):
            log = (instance.path / name).read_text(encoding="utf-8", errors="replace")
            assert not any(private in log for private in ("Training Recipient", "8 Fictional Road", "15 Fixture Park")), name
        assert instance.sql("""
            SELECT NOT has_column_privilege('bv_worker','brickvault.fulfillment_order_terms','terms','SELECT')
               AND NOT has_table_privilege('bv_worker','brickvault.fulfillment_order_queue','SELECT')
               AND NOT has_table_privilege('bv_worker','brickvault.fulfillment_address_reviews','SELECT')
               AND NOT has_table_privilege('bv_api','brickvault.fulfillment_address_reviews','UPDATE,DELETE')
        """) == "t"
        print("Signed-in fulfillment queues, pagination, original terms, revision-scoped address review and private history passed.", flush=True)
