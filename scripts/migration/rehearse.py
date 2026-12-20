"""Create a fictional extract or rehearse it in an isolated output file."""

import argparse
import os
from pathlib import Path
import sys

from examples import changed_asks_example, deletion_example, delta_example, example, listing_example, packing_example
from snapshot import encode, rehearse
from values import require


def external(path):
    # No outputs inside a checkout, even when invoked from elsewhere.
    parent = path.parent.resolve(strict=True)
    require(parent.is_dir() and all(not (d / ".git").exists() for d in (parent, *parent.parents)))
    require(path.name and ":" not in path.name and not path.is_symlink())
    return parent / path.name


class RehearsalParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally uses exit 2 and may repeat a private path. Only
        # a successfully written report awaiting review may return that code.
        raise ValueError("invalid rehearsal arguments")


def _input(path):
    source = external(path)
    require(source.is_file())
    return source


def _cost_options(args):
    path, pin = getattr(args, "opening_decision", None), getattr(args, "decision_sha256", None)
    require((path is None) == (pin is None))
    if path is None:
        return {}
    from opening_costs import OpeningDecision
    return dict(opening_cost=OpeningDecision(data=_input(path).read_bytes(), expected_sha256=pin))


def main(argv=None):
    parser = RehearsalParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("example")
    cases = sample.add_mutually_exclusive_group()
    cases.add_argument("--interrupted", action="store_true")
    cases.add_argument("--shipped", action="store_true")
    cases.add_argument("--wrong-bin", action="store_true")
    cases.add_argument("--listings", action="store_true")
    cases.add_argument("--purchases", action="store_true")
    cases.add_argument("--deletions", action="store_true")
    cases.add_argument("--changed-asks", action="store_true", help="revised selling prices with sparse history")
    cases.add_argument("--figures", action="store_true", help="two held units sharing an intake")
    cases.add_argument("--figures-later", action="store_true", help="one repair and a new arrival")
    cases.add_argument("--packing", action="store_true", help="earlier capture of historical packing")
    cases.add_argument("--packing-later", action="store_true", help="later capture of historical packing")
    compare = commands.add_parser("compare", help="reconcile two fictional snapshots by lot and placement")
    reconcile = commands.add_parser("reconcile", help="prepare an offline operator report from two fictional snapshots")
    reconcile.add_argument("--comparison", type=Path, help="require an exact saved compare report from the same inputs")
    register = commands.add_parser("review-register", help="list pending cases from two fictional snapshots")
    register.add_argument("--comparison", required=True, type=Path, help="exact saved compare report")
    register.add_argument("--report", required=True, type=Path, help="exact saved reconcile report")
    register.add_argument("--html", action="store_true", help="write the offline review sheet in HTML instead of JSON")
    for pair in (compare, reconcile, register):
        pair.add_argument("earlier", type=Path)
        pair.add_argument("later", type=Path)
    run = commands.add_parser("run")
    ledger = commands.add_parser("ledger", help="verify two fresh, disposable V2 ledgers and a retry")
    exposure = commands.add_parser("exposure", help="compare historical listings to orders and bin claims")
    purchases = commands.add_parser("purchases", help="reconcile purchase history without posting receipts")
    deletions = commands.add_parser("deletions", help="trace deletion requests without reissuing them")
    proposal = commands.add_parser("cost-proposal", help="prepare opening terms for independent review")
    proposal.add_argument("--scope", required=True, choices=("parts", "all_listed"))
    proposal.add_argument("--unit-cost", required=True, help="USD per opening unit with three decimal places")
    schedule = commands.add_parser("cost-schedule", help="allocate approved opening costs by position")
    for command in (schedule, ledger, reconcile, register):
        command.add_argument("--opening-decision", type=Path, required=command is schedule)
        command.add_argument("--decision-sha256", required=command is schedule)
    for command in (run, ledger, exposure, purchases, deletions, proposal, schedule):
        command.add_argument("source", type=Path)
        command.add_argument("--probe", type=Path)
        command.add_argument("--approved-schema")
    for command in (sample, run, ledger, compare, reconcile, register, exposure, purchases, deletions, proposal, schedule):
        command.add_argument("output", type=Path)
    try:
        args = parser.parse_args(argv)
    except ValueError:
        print("Invalid rehearsal arguments. Use --help for usage.", file=sys.stderr)
        return 1
    try:
        target = external(args.output)
        require(not target.exists())
        # Validate all paths before opening even the first member of a pair.
        pair = args.command in ("compare", "reconcile", "review-register")
        if pair:
            first, second = _input(args.earlier), _input(args.later)
            saved = _input(args.comparison) if getattr(args, "comparison", None) is not None else None
            if args.command == "review-register":
                report = _input(args.report)
        cost_options = _cost_options(args)
        html = args.command == "review-register" and args.html
        if args.command == "example":
            if args.changed_asks:
                result = changed_asks_example()
            elif args.figures or args.figures_later:
                from figure_example import figure_example
                result = figure_example(later=args.figures_later)
            elif args.packing or args.packing_later:
                result = packing_example(later=args.packing_later)
            elif args.deletions:
                result = deletion_example()
            elif args.listings:
                result = listing_example()
            elif args.purchases:
                from purchase_example import purchase_example
                result = purchase_example()
            elif args.shipped or args.wrong_bin:
                result = delta_example(wrong_bin=args.wrong_bin)
            else:
                result = example(interrupted=args.interrupted)
        elif pair:
            earlier, later = first.read_bytes(), second.read_bytes()
            if args.command == "compare":
                from delta import compare_snapshots
                result = compare_snapshots(earlier, later)
            elif args.command == "reconcile":
                from reconciliation import reconciliation_report
                comparison = saved.read_bytes() if saved is not None else None
                result = reconciliation_report(earlier, later, comparison=comparison, **cost_options)
            elif html:
                from review_sheet import review_sheet
                data = review_sheet(earlier, later, comparison=saved.read_bytes(),
                                    report=report.read_bytes(), **cost_options)
            else:
                from review_register import review_register
                result = review_register(earlier, later, comparison=saved.read_bytes(),
                                         report=report.read_bytes(), **cost_options)
        else:
            source = external(args.source)
            require(source.is_file())
            probe = external(args.probe).read_bytes() if args.probe else None
            execute = rehearse
            if args.command == "ledger":
                from ledger import rehearse_ledger
                execute = rehearse_ledger
            elif args.command == "exposure":
                from exposure import exposure_report
                execute = exposure_report
            elif args.command == "deletions":
                from deletion_review import deletion_report
                execute = deletion_report
            elif args.command == "purchases":
                from purchases import purchase_report
                execute = purchase_report
            inputs = source.read_bytes()
            options = dict(probe_data=probe, approved_schema=args.approved_schema)
            if args.command in ("cost-proposal", "cost-schedule"):
                from opening import opening_plan
                from opening_costs import cost_report, proposed_decision
                plan = opening_plan(inputs, **options)
                if args.command == "cost-proposal":
                    result = proposed_decision(plan, scope=args.scope, unit_cost=args.unit_cost)
                else:
                    result = cost_report(plan, cost_options["opening_cost"])
            else:
                result = execute(inputs, **options, **cost_options)
        if not html:
            data = result if args.command == "cost-proposal" else (encode(result) + "\n").encode("utf-8")
        with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                               getattr(os, "O_BINARY", 0), 0o600), "wb") as output:
            output.write(data)
        if args.command in ("cost-proposal", "cost-schedule"):
            print("Offline cost evidence saved. Review required. Posting disabled.")
            return 2
        if args.command == "reconcile":
            print("Offline report saved. Independent checks required. Opening and publication disabled.")
            return 2
        if args.command == "review-register":
            print("Offline register saved. Review pending. Replay and publication disabled.")
            return 2
        if args.command == "deletions":
            if result["review"]:
                print("Review deletion evidence. Replay and publication disabled.")
                return 2
            print("No deletion requests found. Replay and publication disabled.")
        elif args.command == "purchases":
            if result["review"]:
                print("Review purchase history and receipt evidence. Posting disabled.")
                return 2
            print("No recorded purchase candidates or unclassified lines. Posting disabled.")
        elif args.command == "exposure":
            if result["review"]:
                print("Review historical listing exposure. Live visibility unverified. Publication disabled.")
                return 2
            print("No listing evidence to compare. Publication disabled.")
        elif args.command == "compare":
            if result["review"] or result.get("presence"):
                print("Snapshot comparison needs review. Promotion disabled.")
                return 2
            print("Net stock movements reconcile. Promotion disabled.")
        elif args.command != "example":
            issues = result["logical"]["exceptions"] if args.command == "run" else result["exception_counts"]
            if args.command == "ledger":
                custody = result["position_custody"]
                basis = custody["fulfillment_basis"]
                issues = (issues or custody["review_units"] or custody["unassigned_claim_units"]
                          or custody["disputed_claims"] or basis["review_units"] or basis["outside_limit_units"])
            if issues or result.get("fenced_lines"):
                print("Two runs matched. Review required. Promotion disabled.")
                return 2
            print("Two runs matched. Offline controls agree. Promotion disabled.")
        return 0
    except (ValueError, TypeError, OSError, OverflowError, RuntimeError):
        print("Rejected input or unavailable output. Use a new file outside Git.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
