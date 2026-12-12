"""BrickVault isolated foundation operator commands. Run with --help."""

import argparse
import json
import os
import uuid
from pathlib import Path

import setup
from instance import DOTNET, Instance, execute, init
from inventory_reconciliation_worker import configure_inventory_reconciliation, inventory_reconciliation_status
from recovery import activate, backup, restore
from runtime import (
    build,
    configure_lan,
    configure_order_discovery,
    exclusive,
    operation,
    order_discovery_status,
    ready,
    rotate,
    running,
    start,
    stop,
    supervise,
    valid_order_discovery_schedule,
)


FOCUSED_PROJECTS = (
    "fulfillment-orders", "fulfillment-custody", "fulfillment-shipping", "workstation", "pricing", "financials", "management-exports",
    "set-stock", "market-observations", "order-discovery", "order-revisions", "lot-ownership",
    "set-lot-readback", "customer-demand", "customer-demand-history", "publication", "inventory-reconciliation",
    "intake-station", "intake-receiving", "add-part", "add-part-camera", "catalog-visuals", "bin-locks", "stock-notes", "figure-repairs",
)


def marketplace_command(instance, action, options, *, publication=False):
    # Lifecycle changes drain transports, while each native collector arbitrates with its peers.
    transport = action != "configure-marketplace-admission"
    with operation(instance, shared=transport, wait=not action.endswith("-if-due")):
        env = instance.app_env("bv_worker")
        if publication:
            from publication_worker import SETTINGS, publication_status

            if publication_status(instance)["simulatorPort"] != int(options[1]):
                raise ValueError("Enable this exact loopback publication target before running its queue.")
            env["BV_PUBLICATION_CONFIG"] = str(instance.path / SETTINGS)
        return execute([DOTNET, instance.path / "release/BrickVault.Api.dll", action, *options],
                       env=env, cwd=instance.path / "release")


def main():
    default = (
        Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/state")
        / "BrickVault-V2"
    )
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=[
            "setup",
            "build",
            "init",
            "start",
            "stop",
            "status",
            "backup",
            "restore",
            "rotate",
            "refresh-grants",
            "stage-upgrade",
            "supervise",
            "verify",
            "activate",
            "configure-lan",
            "observe-inventory",
            "discover-orders",
            "discover-orders-if-due",
            "collect-orders-if-due",
            "configure-order-discovery",
            "configure-marketplace-admission",
            "hint-simulated-order",
            "qualify-restored-publisher",
            "configure-publication",
            "disable-publication",
            "publish-simulator",
            "configure-inventory-reconciliation",
            "disable-inventory-reconciliation",
            "collect-inventory-reconciliation",
            "disable-order-discovery",
            "read-order",
        ],
    )
    p.add_argument("--state", type=Path, default=default / "foundation")
    keys = p.add_mutually_exclusive_group()
    keys.add_argument("--recovery", type=Path)
    keys.add_argument(
        "--recipient", help="External public X25519 age backup recipient."
    )
    p.add_argument("--port", type=int, default=49420)
    p.add_argument("--profile", choices=("smoke", "focused", "routine", "major-milestone"),
                   help="Qualification profile for verify (default: routine). Build the release and install Playwright Firefox first.")
    p.add_argument("--project", action="append", choices=FOCUSED_PROJECTS, default=[],
                   help="Playwright project for focused qualification; repeat to select multiple projects.")
    p.add_argument(
        "--lan-origin",
        help="Canonical HTTPS origin for the guest's private LAN gateway.",
    )
    p.add_argument("--file", type=Path)
    p.add_argument("--output", type=Path, help="New private container for stage-upgrade.")
    p.add_argument("--release", type=Path, help="Built Workbench directory for stage-upgrade.")
    p.add_argument("--identity", type=Path)
    p.add_argument("--target")
    p.add_argument("--simulator-port", type=int, help="Port of the local fictional store simulator.")
    p.add_argument("--interval-seconds", type=int, help="Simulator order discovery cadence (10–86400 seconds).")
    p.add_argument("--collect-contents", action="store_true", help="Also collect and revalidate known simulated order contents.")
    p.add_argument("--daily-limit", type=int, help="Maximum simulated store calls in a UTC or rolling 24-hour day.")
    p.add_argument("--order-reserve", type=int, help="Daily headroom reserved for simulated orders.")
    p.add_argument("--confirm-restored-policy", action="store_true",
                   help="Confirm the current store policy for a restored instance with unknown admission history.")
    p.add_argument("--sweep-id", type=uuid.UUID, help="Stable ID for this sweep or its replay.")
    p.add_argument("--order-id", type=int, help="Discovered received order to read.")
    p.add_argument("--request-id", type=uuid.UUID, help="Stable ID for this order read or its replay.")
    p.add_argument("--hint-id", type=uuid.UUID, help="Stable fictional notification ID, reused on replay.")
    p.add_argument("--intent-id", type=uuid.UUID, help="Limit a simulator queue check to the selected intent.")
    p.add_argument("--prior-publisher-stopped", action="store_true", help="Confirm the former publisher and its transport are stopped.")
    p.add_argument("--reason", help="Operator reason for simulator publisher recovery.")
    args = p.parse_args()
    if args.action == "qualify-restored-publisher":
        if not args.prior_publisher_stopped or not args.reason or not args.reason.strip() or len(args.reason) > 200:
            p.error("Identify the recovery reason and confirm --prior-publisher-stopped.")
    elif args.prior_publisher_stopped or args.reason is not None:
        p.error("Recovery attestation applies only to qualify-restored-publisher.")
    scan = args.action in ("observe-inventory", "discover-orders")
    schedule = args.action in ("discover-orders-if-due", "collect-orders-if-due", "configure-order-discovery")
    reconcile = args.action in ("configure-inventory-reconciliation", "collect-inventory-reconciliation")
    if scan or schedule or reconcile or args.action in ("read-order", "configure-publication", "publish-simulator", "qualify-restored-publisher"):
        if args.simulator_port is None or not 1024 <= args.simulator_port <= 65535:
            p.error(f"{args.action} requires --simulator-port (1024-65535)")
    elif args.simulator_port is not None:
        p.error("--simulator-port applies to the simulator collectors and publisher")
    if args.intent_id is not None and (args.action != "publish-simulator" or not args.intent_id.int):
        p.error("--intent-id selects a nonempty publication intent for publish-simulator")
    if schedule and not valid_order_discovery_schedule(args.simulator_port, args.interval_seconds):
        p.error(f"{args.action} requires --interval-seconds (10-86400)")
    if not schedule and args.interval_seconds is not None:
        p.error("--interval-seconds applies to simulator order discovery scheduling")
    if args.collect_contents and args.action != "configure-order-discovery":
        p.error("--collect-contents applies to configure-order-discovery")
    if args.action == "configure-marketplace-admission":
        if args.daily_limit is None or args.order_reserve is None or not 2 <= args.daily_limit <= 100000 or not 0 <= args.order_reserve < args.daily_limit:
            p.error("Set --daily-limit (2-100000) and --order-reserve (zero or more, below the daily limit)")
    elif args.daily_limit is not None or args.order_reserve is not None or args.confirm_restored_policy:
        p.error("Budget and restore confirmation options apply to configure-marketplace-admission")
    if scan and (not args.sweep_id or not args.sweep_id.int):
        p.error(f"{args.action} requires a nonempty --sweep-id")
    if not scan and args.sweep_id is not None:
        p.error("--sweep-id applies to observe-inventory or discover-orders")
    if args.action == "read-order":
        if not args.request_id or not args.request_id.int or not args.order_id or not 1 <= args.order_id < 2**63:
            p.error("read-order requires a positive 64-bit --order-id and a nonempty --request-id")
    elif args.action == "hint-simulated-order":
        if args.request_id is not None or not args.hint_id or not args.hint_id.int or not args.order_id or not 1 <= args.order_id < 2**63:
            p.error("hint-simulated-order requires a positive 64-bit --order-id and a nonempty --hint-id")
    elif args.order_id is not None or args.request_id is not None:
        p.error("--order-id and --request-id apply to read-order")
    if args.action != "hint-simulated-order" and args.hint_id is not None:
        p.error("--hint-id applies to hint-simulated-order")
    if args.action == "stage-upgrade" and not args.output:
        p.error("stage-upgrade requires --output")
    if args.action != "stage-upgrade" and (args.output or args.release):
        p.error("--output and --release apply to stage-upgrade")
    if args.recipient is not None and args.action != "init":
        p.error("--recipient applies to init")
    if args.lan_origin is not None and args.action not in ("init", "configure-lan"):
        p.error("--lan-origin applies to init or configure-lan")
    if args.profile is not None and args.action != "verify":
        p.error("--profile applies to verify")
    if args.project and (args.action != "verify" or args.profile != "focused"):
        p.error("--project requires verify --profile focused")
    if args.profile == "focused" and not args.project:
        p.error("verify --profile focused requires at least one --project")
    if args.action == "setup":
        setup.install()
    elif args.action == "build":
        build()
    elif args.action == "init":
        recovery = (
            None
            if args.recipient is not None
            else args.recovery or default / "recovery"
        )
        init(
            args.state,
            recovery,
            args.port,
            lan_origin=args.lan_origin,
            recipient=args.recipient,
        )
        print(
            "Foundation initialized. The initial operator sign-in is in the private owner-login.txt file."
        )
    elif args.action == "verify":
        from verify import verify

        verify(args.port, profile=args.profile or "routine", projects=args.project)
    else:
        s = Instance(args.state)
        if args.action == "configure-lan":
            if not args.lan_origin:
                p.error("configure-lan requires --lan-origin")
            configure_lan(s, args.lan_origin)
            print("Private LAN gateway configured. Start the instance to apply it.")
        elif args.action == "configure-order-discovery":
            configure_order_discovery(s, args.simulator_port, args.interval_seconds, args.collect_contents)
            print("Simulator order discovery schedule saved.")
        elif args.action == "disable-order-discovery":
            configure_order_discovery(s)
            print("Simulator order discovery schedule disabled.")
        elif args.action == "configure-inventory-reconciliation":
            configure_inventory_reconciliation(s, args.simulator_port)
            print("Simulator inventory reconciliation enabled for operator requests.")
        elif args.action == "disable-inventory-reconciliation":
            configure_inventory_reconciliation(s)
            print("Simulator inventory reconciliation disabled.")
        elif args.action == "collect-inventory-reconciliation":
            print(marketplace_command(s, args.action, ["--port", str(args.simulator_port)]))
        elif args.action == "qualify-restored-publisher":
            from publication_worker import qualify_restored_publisher

            qualify_restored_publisher(s, args.simulator_port, args.reason.strip())
            print("Restored simulator evidence recorded. Publication can now be enabled for the qualified store.")
        elif args.action in ("configure-publication", "disable-publication"):
            from publication_worker import configure_publication

            configure_publication(s, args.simulator_port)
            print("Fictional simulator publication target saved." if args.simulator_port else "Simulator publication disabled.")
        elif args.action == "publish-simulator":
            options = ["--intent-id", str(args.intent_id)] if args.intent_id else []
            print(marketplace_command(s, args.action, ["--port", str(args.simulator_port), *options], publication=True))
        elif args.action == "configure-marketplace-admission":
            options = ["--daily-limit", str(args.daily_limit), "--order-reserve", str(args.order_reserve)]
            if args.confirm_restored_policy:
                options.append("--confirm-restored-policy")
            marketplace_command(s, args.action, options)
            print("Restored store policy confirmed." if args.confirm_restored_policy else "Simulator admission policy saved.")
        elif args.action == "hint-simulated-order":
            print(execute([DOTNET, s.path / "release/BrickVault.Api.dll", args.action, "--order-id", str(args.order_id),
                           "--hint-id", str(args.hint_id)], env=s.app_env("bv_worker"), cwd=s.path / "release"))
        elif args.action == "start":
            start(s)
            print("Private Workbench ready at " + s.origin)
        elif args.action == "stop":
            stop(s)
        elif args.action == "status":
            from publication_worker import publication_status

            print(
                json.dumps(
                    {"origin": s.origin, "running": running(s), "ready": ready(s),
                     "orderDiscovery": order_discovery_status(s), "publication": publication_status(s),
                     "inventoryReconciliation": inventory_reconciliation_status(s)}
                )
            )
        elif scan or args.action in ("read-order", "discover-orders-if-due", "collect-orders-if-due"):
            if scan:
                options = ["--sweep-id", str(args.sweep_id)]
            elif args.action == "read-order":
                options = ["--order-id", str(args.order_id), "--request-id", str(args.request_id)]
            else:
                options = ["--interval-seconds", str(args.interval_seconds)]
            print(marketplace_command(s, args.action, ["--port", str(args.simulator_port), *options]))
        elif args.action == "rotate":
            rotate(s)
            print("Operator login and session credentials rotated.")
        elif args.action == "refresh-grants":
            with operation(s), exclusive(s.path / "supervisor.lock"):
                s.pg_start()
                try:
                    s.grants()
                finally:
                    s.pg_stop()
            print("Database grants and row policies refreshed. Start the instance.")
        elif args.action == "stage-upgrade":
            from instance import RELEASE
            from upgrade import stage_upgrade

            stage_upgrade(s, args.output, args.release or RELEASE)
            print("Verified upgrade staged in the output directory's instance folder.")
        elif args.action == "supervise":
            supervise(s)
        elif args.action == "backup":
            if not args.file:
                p.error("backup requires --file")
            with operation(s):
                backup(s, args.file)
            print("Encrypted backup written.")
        elif args.action == "activate":
            if not args.target:
                p.error("activate requires --target")
            activate(s, args.target)
            print("Verified recovery selected. Start this instance to sign in.")
        elif args.action == "restore":
            if not (args.file and args.target and args.identity):
                p.error("restore requires --file, --identity and --target")
            with operation(s):
                online = running(s)
                if not online:
                    s.pg_start()
                try:
                    restore(s, args.file, args.identity, args.target)
                finally:
                    if not online:
                        s.pg_stop()
            print("Isolated restore verified. Active database selection preserved.")


if __name__ == "__main__":
    main()
