"""Rehearse a verified pair in disposable ledgers and reconcile the private evidence.

Only the isolated reader supplies restricted captures. The caller retains
the original receipt pins, evidence files and independently verified identities.
No source connection, operator action or publication authority is accepted here.
"""

from collections import Counter
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from time import monotonic_ns

import effects as historical
import pending as prior_work
from case_decisions import decision_report
from fulfillment_basis import check_basis, expected_basis
from opening_custody import check_custody, expected_custody
from opening_costs import cost_report, cost_summary
from delta import compare_snapshots
from ledger import rehearse_ledger
from opening import opening_plan, receipt
from physical_evidence import physical_report, physical_worksheet
from reconciliation import reconciliation_report
from review_register import review_register, with_bin_reviews
from snapshot import LEGACY_RESTORED, RESTORED, digest, encode
from values import require, stamp


def _bytes(value):
    return (encode(value) + "\n").encode()


def _elapsed(start):
    return (monotonic_ns() - start) // 1_000_000


def _time(value):
    return datetime.fromisoformat(stamp(value, aware=True))


def _capture(data, options):
    require(type(data) is bytes and type(options) is dict)
    require(options.get("capture_sha256") == sha256(data).hexdigest())
    plan = opening_plan(data, **options)
    header, = plan["runs"]
    evidence = header["evidence"]
    require(evidence["format"] in (LEGACY_RESTORED, RESTORED))
    clients = evidence["workstations"]
    require(clients["writers_excluded"] is True and clients["profiles"])
    require(clients["database_sha256"] == evidence["database_sha256"] and
            clients["archive_sha256"] == evidence["archive_sha256"])
    return plan


def _match(plan, side, stored, terms=None):
    """Bind the post-commit readbacks to both the translated plan and operator totals."""
    header, = plan["runs"]
    require(type(stored["independent_databases"]) is int and stored["independent_databases"] == 2 and
            stored["verified_retry"] is True)
    summary = receipt(plan)
    projection = None
    require(("opening_cost" in side) == (terms is not None))
    if terms is not None:
        projection = cost_report(plan, terms)
        summary["opening_cost"] = cost_summary(projection)
        require(encode(side["opening_cost"]) == encode(summary["opening_cost"]))
    require(encode(summary) == encode({k: v for k, v in stored.items()
                                      if k not in ("position_custody", "independent_databases", "verified_retry")}))
    require(header["input_sha256"] == side["input_sha256"])
    for key in ("plan_sha256", "custody", "fenced_lines", "exception_counts"):
        require(encode(stored[key]) == encode(side[key]))
    require(all(encode(side["stock"][k]) == encode(v) for k, v in stored["controls"].items()))
    positions = expected_custody(plan, projection)
    controls = check_custody(plan, projection, positions)
    controls["fulfillment_basis"] = check_basis(plan, positions, expected_basis(plan, positions))
    require(encode(stored["position_custody"]) == encode(controls))
    require(encode(side["order_dispositions"]) == encode(Counter(o["disposition"] for o in plan["orders"])))
    # Index every classified operation once per capture, even if it is
    # unchanged or one of several requests with the same original ID.
    effects = side["effects"]
    require(effects.keys() == historical.FIELDS.keys() | prior_work.FIELDS.keys())
    index = [dict(stream=r["stream"], source=r["source"], disposition=r["disposition"])
             for r in plan["sources"] if r["stream"] in effects]
    require(len({r["source"] for r in index}) == len(index))
    for name, counts in effects.items():
        rows = [r["disposition"] for r in index if r["stream"] == name]
        manifest = header["evidence"]["manifest"]
        if name not in manifest:
            require(not rows and counts is None)
        else:
            totals = dict(historical=rows.count("historical"), fenced=rows.count("fenced"))
            require(encode(totals) == encode(counts) and sum(totals.values()) == len(rows) == manifest[name]["count"])
    return sorted(index, key=lambda row: (row["stream"], row["source"]))


def qualify_pair(earlier, later, *, release, as_of, observations, decisions, opening_cost=None):
    """Rebuild from two (bytes, options) pairs. Never consume a saved success flag."""
    started = monotonic_ns()
    left, first = earlier
    right, second = later
    before, after = _capture(left, first), _capture(right, second)
    a, b = (p["runs"][0]["evidence"] for p in (before, after))
    # Distinct names alone do not prove a repeat observation. Require both
    # workstation windows, in order, for the same registered installation.
    require(a["archive_sha256"] != b["archive_sha256"])
    require(a["workstations"]["roster_sha256"] == b["workstations"]["roster_sha256"])
    first_end = max(_time(p["after_at"]) for p in a["workstations"]["profiles"])
    second_start = min(_time(p["before_at"]) for p in b["workstations"]["profiles"])
    require(first_end < second_start)
    end = max(_time(p["after_at"]) for p in b["workstations"]["profiles"])
    require(end <= _time(as_of))
    require(a["schema_reference"] == b["schema_reference"])
    options = dict(earlier_options=first, later_options=second)
    comparison = compare_snapshots(left, right, **options)
    report_options = dict(**options, comparison=_bytes(comparison), opening_cost=opening_cost)
    report = reconciliation_report(left, right, **report_options)
    register = review_register(left, right, report=_bytes(report), **report_options)
    require((register["archive_tables_checked"] is not None) == (b["format"] == RESTORED))
    physical = physical_report(after, observations, release=release, as_of=as_of)
    register = with_bin_reviews(register, physical, observations)
    disposition = decision_report(register, decisions, release=release, as_of=as_of)
    for case in disposition["cases"]:
        for entry in case["history"]:
            require(_time(entry["containment"]["checked_at"]) >= end)
    worksheet = physical_worksheet(after, release=release)
    durations = {"comparison_ms": _elapsed(started)}
    ledgers, operations = {}, {}
    for name, data, settings, plan, terms in (("earlier", left, first, before, None),
                                               ("later", right, second, after, opening_cost)):
        phase = monotonic_ns()
        result = rehearse_ledger(data, opening_cost=terms, **settings)
        operations[name] = _match(plan, report[name], result, terms)
        ledgers[name] = result
        durations[name + "_ledger_ms"] = _elapsed(phase)
    require(physical["controls"]["recorded_units"] == ledgers["later"]["position_custody"]["recorded_units"])
    require(physical["controls"]["customer_units"] == ledgers["later"]["custody"]["reserved"])
    require(physical["controls"]["build_units"] == ledgers["later"]["controls"]["active_build_units"])

    counts = sorted(deepcopy(observations), key=lambda row: row["evidence_id"])
    require(digest(counts) == physical["observations_sha256"])
    records = dict(comparison=comparison, reconciliation=report, register=register, observations=counts,
                   decisions=disposition, physical=physical, worksheet=worksheet, operations=operations, ledgers=ledgers)
    pending = list(report["outstanding_evidence"])
    if register["archive_tables_checked"] is None:
        pending.append("archived_record_comparison")
    if opening_cost is None:
        pending.append("opening_cost_review")
    # Even a complete worksheet cannot prove the authenticity of a witness,
    # the live store state, or owner approval. Keep these checks explicit.
    summary = dict(mode="paired_migration_rehearsal", release=release, as_of=as_of, scope=register["scope"],
                   format=b["format"], archive_tables_checked=register["archive_tables_checked"],
                   outcome="hold", review=True, outstanding_evidence=pending,
                   opening_allowed=False, posting_allowed=False, replay_allowed=False, publish_allowed=False,
                   promotion_allowed=False, cutover_allowed=False, decision_counts=disposition["counts"],
                   physical_controls=physical["controls"], case_count=len(register["cases"]),
                   artifact_sha256={k: sha256(_bytes(v)).hexdigest() for k, v in records.items()})
    require(summary["scope"]["comparison_sha256"] == summary["artifact_sha256"]["comparison"] and
            summary["scope"]["report_sha256"] == summary["artifact_sha256"]["reconciliation"])
    durations["total_ms"] = _elapsed(started)
    return dict(summary=summary, evidence_sha256=digest(summary), timings=durations, **records)


def check_packet(packet, *, expected_sha256):
    """Verify the saved controls and every component against an independent evidence pin."""
    require(type(packet) is dict and type(packet.get("summary")) is dict)
    summary = packet["summary"]
    require(summary["mode"] == "paired_migration_rehearsal" and summary["outcome"] == "hold")
    require(all(summary[key] is False for key in ("posting_allowed", "opening_allowed", "promotion_allowed",
                                                "replay_allowed", "publish_allowed", "cutover_allowed")))
    require(expected_sha256 == packet["evidence_sha256"] == digest(summary))
    records = {"comparison", "reconciliation", "register", "observations", "physical", "decisions",
               "worksheet", "operations", "ledgers"}
    require(packet.keys() == records | {"summary", "evidence_sha256", "timings"})
    require(summary["artifact_sha256"] == {k: sha256(_bytes(packet[k])).hexdigest() for k in records})
    # Elapsed times are run-specific. The stable comparison pin deliberately
    # excludes them. Verify the original envelope before using those timings.
    return summary
