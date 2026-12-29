"""Private, in-memory dispositions for a regenerated offline review register.

The caller verifies the original captures, release and evidence references.
Hashes link records for comparison with independently retained copies. They
do not authenticate the participants or grant authority to act.
"""

from collections import Counter
from copy import deepcopy
from datetime import datetime
import re
from unicodedata import normalize

from snapshot import digest, fingerprint
from values import integer, require, stamp, token


_HOLDS = ("opening_allowed", "posting_allowed", "replay_allowed", "promotion_allowed", "publish_allowed")
_BLANK = ("owner", "reviewer", "impact", "containment", "evidence", "follow_up")
_STATUSES = ("pending", "resolved", "accepted_restricted")
_SAFE = ("verified_safe", "verified_withdrawn", "verified_closed")


def _fields(row, *keys):
    require(type(row) is dict and row.keys() == set(keys))


def _instant(value):
    return datetime.fromisoformat(stamp(value, aware=True))


def _register(register, release):
    require(type(release) is str and re.fullmatch("[0-9a-f]{40}", release) and release != "0" * 40)
    require(type(register) is dict and register.get("mode") == "offline_review_register")
    require(register.get("outcome") == "hold" and register.get("review") is True)
    require(all(register.get(key) is False for key in _HOLDS))
    scope = register.get("scope")
    _fields(scope, "inputs", "plans", "comparison_sha256", "report_sha256")
    for key in ("inputs", "plans"):
        require(type(scope[key]) is list and len(scope[key]) == 2)
        for pin in scope[key]:
            fingerprint(pin)
    fingerprint(scope["comparison_sha256"])
    fingerprint(scope["report_sha256"])

    # Only pristine cases from review_register are inputs. A previous
    # disposition report cannot replace the independently rebuilt register.
    require(type(register.get("cases")) is list and type(register.get("counts")) is dict)
    cases, counts = {}, Counter()
    for row in register["cases"]:
        require(type(row) is dict and row.get("status") == "pending")
        require(all(key in row and row[key] is None for key in _BLANK))
        source = {k: v for k, v in row.items() if k not in (*_BLANK, "status", "case_id")}
        case_id = digest(["migration-review-v1", scope, source])
        require(case_id == row.get("case_id") and case_id not in cases)
        counts[token(row.get("kind"))] += 1
        cases[case_id] = dict(case_id=case_id, status="pending", history=[])
    for count in register["counts"].values():
        integer(count, 0)
    require(counts == Counter(register["counts"]))
    return digest(register), cases


def _binding(register_sha256, case_id, release):
    # Pin the selected case when a form is prepared. Copying the completed
    # form under a different valid case ID must fail even on its first entry.
    return digest(["migration-case-binding-v1", register_sha256, case_id, release])


def decision_template(register, case_id, *, release, prior_sha256=None):
    """Prepare one case for an explicit private decision."""
    pin, cases = _register(register, release)
    fingerprint(case_id)
    require(case_id in cases)
    if prior_sha256 is not None:
        fingerprint(prior_sha256)
    return dict(case_id=case_id, register_sha256=pin, release=release, prior_sha256=prior_sha256,
                binding_sha256=_binding(pin, case_id, release),
                status="pending", operator=None, reviewer=None, owner=None, owner_acknowledged=False,
                reviewed_at=None, decided_at=None, reason=None,
                impact=dict(units=None, amount=None, currency=None, customer=None),
                containment=dict(restriction=None, exposure="unknown", checked_by=None,
                                 checked_at=None, recheck_at=None),
                evidence=[], follow_up=dict(responsible=None, action=None, due_at=None))


def _participant(value):
    return " ".join(normalize("NFKC", token(value, 160)).casefold().split())


def _impact(row, pending):
    _fields(row, "units", "amount", "currency", "customer")
    token(row["customer"], 1000)
    if row["units"] is not None or not pending:
        integer(row["units"], -(2**63))
    if row["amount"] is not None or not pending:
        require(type(row["amount"]) is str and re.fullmatch(r"-?(0|[1-9][0-9]{0,27})(\.[0-9]{1,4})?", row["amount"]))
    if row["currency"] is not None or not pending:
        require(type(row["currency"]) is str and re.fullmatch("[A-Z]{3}", row["currency"]))


def _evidence(rows):
    require(type(rows) is list and rows)
    references, pins = set(), set()
    for row in rows:
        _fields(row, "reference", "sha256")
        reference = token(row["reference"], 1024)
        pin = row["sha256"]
        fingerprint(pin)
        require(reference not in references and pin not in pins)
        references.add(reference)
        pins.add(pin)


def _status(entry, previous, as_of):
    status = entry["status"]
    require(status in _STATUSES and entry["owner_acknowledged"] is True)
    require(_participant(entry["operator"]) != _participant(entry["reviewer"]))
    token(entry["owner"], 160)
    token(entry["reason"], 2000)
    _impact(entry["impact"], status == "pending")
    _evidence(entry["evidence"])

    hold, follow = entry["containment"], entry["follow_up"]
    _fields(hold, "restriction", "exposure", "checked_by", "checked_at", "recheck_at")
    token(hold["restriction"], 1000)
    token(hold["checked_by"], 160)
    require(hold["exposure"] in _SAFE or (status == "pending" and hold["exposure"] in ("unsafe", "unknown")))
    _fields(follow, "responsible", "action", "due_at")
    token(follow["responsible"], 160)
    token(follow["action"], 1000)

    checked, reviewed, decided = map(_instant, (hold["checked_at"], entry["reviewed_at"], entry["decided_at"]))
    require(checked <= reviewed <= decided <= as_of)
    if previous is not None:
        require(_instant(previous["decided_at"]) < checked)
    deadline = min(_instant(hold["recheck_at"]), _instant(follow["due_at"]))
    require(decided < deadline)
    return "expired" if status != "pending" and deadline <= as_of else status


def decision_report(register, entries, *, release, as_of):
    """Replay explicit decisions in order within each case, preserving all revisions.

    A missing decision stays pending. A missed check expires a previously
    reviewed disposition without rewriting its history or removing any hold.
    """
    pin, cases = _register(register, release)
    instant = _instant(as_of)
    observed = {}
    for row in register["cases"]:
        if row["kind"] == "bin_count":
            count = row["observation"]
            require(count["release"] == release and count["plan_sha256"] == register["scope"]["plans"][1])
            observed[row["case_id"]] = _instant(count["observed_at"])
            require(observed[row["case_id"]] <= instant)
    require(type(entries) is list)
    for entry in entries:
        _fields(entry, "case_id", "register_sha256", "release", "binding_sha256", "prior_sha256", "status", "operator",
                "reviewer", "owner", "owner_acknowledged", "reviewed_at", "decided_at", "reason",
                "impact", "containment", "evidence", "follow_up")
        require(entry["register_sha256"] == pin and entry["release"] == release)
        fingerprint(entry["case_id"])
        require(entry["case_id"] in cases)
        require(entry["binding_sha256"] == _binding(pin, entry["case_id"], release))
        case = cases[entry["case_id"]]
        history = case["history"]
        previous = history[-1] if history else None
        require(entry["prior_sha256"] == (previous["record_sha256"] if previous else None))
        case["status"] = _status(entry, previous, instant)
        if entry["case_id"] in observed:
            require(_instant(entry["containment"]["checked_at"]) >= observed[entry["case_id"]])
        history.append(dict(deepcopy(entry), record_sha256=digest(["migration-case-decision-v1", entry])))

    totals = Counter(row["status"] for row in cases.values())
    return dict(mode="offline_case_decisions", review=True, outcome="hold", **dict.fromkeys(_HOLDS, False),
                register_sha256=pin, release=release, as_of=as_of, scope=deepcopy(register["scope"]),
                counts={status: totals[status] for status in (*_STATUSES, "expired")},
                outstanding=totals["pending"] + totals["expired"], cases=list(cases.values()))
