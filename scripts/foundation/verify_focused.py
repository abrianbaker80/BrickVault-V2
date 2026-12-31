"""Isolated Workbench startup and selected browser-project qualification."""

from contextlib import contextmanager
from uuid import uuid4

from instance import init
from runtime import start, stop


def opening_workbench(script, *args):
    # Migration verifiers import this module and own their freshly initialized lab.
    from pathlib import Path
    import subprocess
    import sys
    from instance import NO_WINDOW
    check = Path(__file__).resolve().parents[1] / "migration" / script
    subprocess.run([sys.executable, "-B", check, *args], check=True,
                   stdout=sys.stdout, stderr=sys.stderr, creationflags=NO_WINDOW)


@contextmanager
def isolated_instance(lab, label, port):
    instance = init(lab / label, lab / (label + "-keys"), port)
    try:
        start(instance)
        yield instance
    finally:
        stop(instance)


def seed_order_collection_hold(client):
    from verify_customer_demand import seed_catalog, write
    from verify_pooled_offers import FULL_SET

    catalog = seed_catalog(client)
    location = write(client, "locations", 0, code="COLLECTION-BIN", name="Order collection fixture shelf")["entityId"]
    purchase = write(client, "receiving/purchases", 0, reference="COLLECTION-RECEIPT", source="Fictional supplier",
                     currency="USD", orderedQuantity=1, pendingChargeMinor=None)["entityId"]
    receipt = write(client, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog, quantity=1,
                    reference="Inspected train", itemCostMinor=1250, setContents=FULL_SET)["entityId"]
    position = write(client, "receiving/putaway", 2, purchaseId=purchase, deliveryId=receipt, catalogId=catalog,
                     locationId=location, confirmedLocationCode="COLLECTION-BIN", quantity=1,
                     setContents=FULL_SET)["entityId"]
    write(client, "receiving/holds", 3, purchaseId=purchase, positionId=position, locationId=location,
          confirmedLocationCode="COLLECTION-BIN", quantity=1, purpose="Training display", reason="Keep one held train")


def run_project(lab, project, port, browser, run_tests, *, include_recovery=False):
    from verify_lot_ownership import qualify_lot_workspace, signed_in

    if project == "figure-repairs":
        from verify_figure_repairs import check_repairs, seed_figures
        with isolated_instance(lab, "figure-api", port) as instance:
            check_repairs(instance, signed_in(browser, instance))
        with isolated_instance(lab, "figure-workbench", port) as instance:
            seed_figures(instance, signed_in(browser, instance))
            run_tests(instance, "figure-repairs")
        return
    if project == "stock-notes":
        from verify_stock_notes import qualify_stock_notes
        qualify_stock_notes(lab, port, browser, run_tests)
        return
    if project == "bin-locks":
        from verify_bin_locks import qualify_bin_locks
        qualify_bin_locks(lab, port, browser, run_tests)
        return
    if project == "catalog-visuals":
        from verify_catalog_visuals import qualify_catalog_visuals
        from verify_catalog_visual_workbench import qualify_catalog_visual_workbench
        qualify_catalog_visuals(lab, port, browser)
        qualify_catalog_visual_workbench(lab, port, browser, run_tests)
        return
    if project == "add-part-camera":
        from verify_add_part_camera import qualify_add_part_camera
        qualify_add_part_camera(lab, port, browser, run_tests)
        return
    if project == "add-part":
        from verify_add_part import qualify_add_part
        from verify_add_part_workbench import qualify_add_part_workbench
        from verify_unit_costs import qualify_unit_costs
        qualify_add_part(lab, port, browser)
        qualify_unit_costs(lab, port, browser)
        qualify_add_part_workbench(lab, port, browser, run_tests)
        return
    if project == "intake-station":
        from verify_intake_stations import qualify_intake_stations
        qualify_intake_stations(lab, port, browser, include_recovery=include_recovery)
        return
    if project == "intake-receiving":
        from verify_intake_receiving import qualify_intake_receiving
        qualify_intake_receiving(lab, port, browser, run_tests)
        return
    if project == "pricing":
        from verify_pricing import qualify_pricing
        qualify_pricing(lab, port, browser, run_tests, include_recovery=include_recovery)
        return
    if project == "financials":
        from verify_coupon_confirmation import qualify_coupon_confirmation
        from verify_financial_reports import qualify_financial_reports
        from verify_receipt_precision import qualify_receipt_precision
        qualify_financial_reports(lab, port, browser, run_tests, include_recovery=include_recovery)
        qualify_coupon_confirmation(lab, port, browser)
        qualify_receipt_precision(lab, port, browser)
        opening_workbench("verify_opening_financials_workbench.py")
        return
    if project == "fulfillment-orders":
        from verify_fulfillment_orders import qualify_fulfillment_orders
        qualify_fulfillment_orders(lab, port, browser, run_tests)
        opening_workbench("verify_opening_reservations.py", "--workbench")
        return
    if project == "fulfillment-custody":
        from verify_custody_workbench import qualify_custody_workbench
        qualify_custody_workbench(lab, port, browser, run_tests)
        opening_workbench("verify_opening_stock.py", "--workbench")
        opening_workbench("verify_project_opening_links.py", "--workbench")
        opening_workbench("verify_project_opening_reservations.py", "--workbench")
        opening_workbench("verify_opening_personal.py", "--workbench")
        opening_workbench("verify_opening_finished.py", "--workbench")
        opening_workbench("verify_opening_counts.py", "--workbench")
        opening_workbench("verify_opening_recounts.py", "--workbench")
        opening_workbench("verify_opening_picks.py", "--workbench")
        return
    if project == "fulfillment-shipping":
        from verify_fulfillment_shipping import qualify_shipping_workbench
        qualify_shipping_workbench(lab, port, browser, run_tests, include_recovery=include_recovery)
        opening_workbench("verify_opening_shipping_workbench.py")
        opening_workbench("verify_opening_freeze.py", "--workbench")
        return
    if project == "workstation":
        from verify_workstation import qualify_workstation
        qualify_workstation(lab, port, browser, run_tests)
        return
    if project == "inventory-reconciliation":
        from verify_inventory_reconciliation import qualify_inventory_reconciliation
        qualify_inventory_reconciliation(lab, port, browser, run_tests=run_tests)
        return

    if project == "publication":
        from verify_publication_workbench import qualify_publication_workbench
        qualify_publication_workbench(lab, port, run_tests)
        return

    if project == "lot-ownership":
        qualify_lot_workspace(lab, port, init, browser, run_tests)
        return
    if project == "set-lot-readback":
        from verify_set_lot_readback import qualify_set_lot_readback

        qualify_set_lot_readback(lab, port, init, browser, run_tests)
        return

    with isolated_instance(lab, project, port) as instance:
        if project == "management-exports":
            from verify_management_exports import qualify_exports
            qualify_exports(instance, browser, run_tests)
            return
        if project == "set-stock":
            run_tests(instance, project)
            return
        client = signed_in(browser, instance)
        if project == "market-observations":
            from verify_market_observations import qualify_market_observations

            qualify_market_observations(instance, client, run_tests)
        elif project in ("order-discovery", "order-revisions"):
            from verify_order_discovery import qualify_order_discovery

            seed_order_collection_hold(client)
            if project == "order-discovery":
                qualify_order_discovery(instance, client, run_tests)
            else:
                from inventory_simulator import running_simulator
                from order_simulator import SimulatedOrders
                from verify_order_discovery import scan
                from verify_order_revisions import qualify_order_revisions

                with running_simulator(SimulatedOrders()) as simulator_port:
                    assert scan(instance, simulator_port, str(uuid4()))["status"] == "complete"
                qualify_order_revisions(instance, client, run_tests)
        elif project == "customer-demand":
            from verify_customer_demand import exercise

            exercise(instance, client, run_tests)
        elif project == "customer-demand-history":
            from verify_customer_demand import seed_catalog
            from verify_demand_amendments import qualify_amendments

            seed_catalog(client)
            qualify_amendments(instance, client)(client)
            run_tests(instance, project)

    if project == "order-discovery":
        from verify_scheduled_orders import qualify_scheduled_orders

        qualify_scheduled_orders(lab, port, browser)
