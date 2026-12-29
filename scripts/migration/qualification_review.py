"""Tie a private paired opening to separately measured fictional rehearsals.

A historical packet keeps its original release and decision history. Never
transfer its decisions or physical counts to the candidate's opening.
"""

from datetime import datetime
from hashlib import sha256

from case_decisions import decision_report
from qualification import check_packet
from recovery_rehearsal import check_recovery
from rehearsal_timing import check_timed_rehearsal
from snapshot import decode, encode
from values import require, stamp


def _decisions(packet, summary, as_of):
    # Recompute the original decisions before allowing a later review date.
    # A due recheck can expire a disposition without changing its saved status.
    require(datetime.fromisoformat(stamp(as_of, aware=True)) >=
            datetime.fromisoformat(stamp(summary["as_of"], aware=True)))
    entries = [{key: value for key, value in record.items() if key != "record_sha256"}
               for case in packet["decisions"]["cases"] for record in case["history"]]

    def at(when):
        return decision_report(packet["register"], entries, release=summary["release"], as_of=when)

    original = at(summary["as_of"])
    require(encode(original) == encode(packet["decisions"]))
    require(encode(original["counts"]) == encode(summary["decision_counts"]))
    return at(as_of)


def review_rehearsals(packet_data, timed_data, recovery_data, *, packet_sha256, evidence_sha256,
                      timed_sha256, recovery_sha256, release, tree, build_sha256, as_of):
    """Verify retained bytes and independent pins. No listeners, writes or approvals."""
    require(type(packet_data) is bytes and sha256(packet_data).hexdigest() == packet_sha256)
    packet = decode(packet_data)
    summary = check_packet(packet, expected_sha256=evidence_sha256)
    require(encode(summary["physical_controls"]) == encode(packet["physical"]["controls"]))
    require(summary["case_count"] == len(packet["register"]["cases"]))
    require(summary["scope"] == packet["register"]["scope"])
    current = _decisions(packet, summary, as_of)
    volume = check_timed_rehearsal(timed_data, expected_sha256=timed_sha256, release=release,
                                   tree=tree, build_sha256=build_sha256)
    simulation = check_recovery(recovery_data, expected_sha256=recovery_sha256, release=release)
    fence = simulation["handover"]
    mixed = fence["order_handover"]

    # Never pool counts from two snapshots or imply that an empty HTTP queue
    # establishes delivery. An unresolved simulated send tests containment.
    opening = {}
    for side in ("earlier", "later"):
        operations = packet["operations"][side]
        ledger = packet["ledgers"][side]
        opening[side] = dict(plan_sha256=ledger["plan_sha256"], operations=len(operations),
                             fenced=sum(row["disposition"] == "fenced" for row in operations),
                             custody=ledger["position_custody"],
                             order_dispositions=packet["reconciliation"][side]["order_dispositions"])
    return dict(
        mode="offline_rehearsal_review", as_of=as_of,
        candidate=dict(release=release, tree=tree, build_sha256=build_sha256),
        inputs=dict(packet=packet_sha256, evidence=evidence_sha256, timing=timed_sha256,
                    recovery=recovery_sha256),
        opening=dict(release=summary["release"], as_of=summary["as_of"],
                     same_release=summary["release"] == release, scope=summary["scope"],
                     archive_tables_checked=summary["archive_tables_checked"], captures=opening,
                     physical=summary["physical_controls"], decisions=current["counts"],
                     outstanding_cases=current["outstanding"],
                     expired=[case["case_id"] for case in current["cases"] if case["status"] == "expired"]),
        simulated=dict(switch=volume["switch"], recovery=volume["recovery"],
                       returns={name: simulation["returns"][name]["outcome"] for name in ("catch_up", "preserve")},
                       publisher=fence["publisher"], inventory_requests_pending=fence["pending_writes"],
                       mixed_requests_pending=mixed["pending_writes"], unresolved_sends=mixed["unresolved_sends"],
                       notices=mixed["notices"]),
        outstanding_evidence=summary["outstanding_evidence"], operational_result="unmeasured",
        outcome="hold", publish_allowed=False, cutover_allowed=False, promotion_allowed=False,
        replay_allowed=False, opening_allowed=False, posting_allowed=False,
    )
