"""D24 timing of the isolated volume fixture. No live data or writer authority."""

from hashlib import sha256
import re

from snapshot import decode, encode, fingerprint
from values import integer, require

SWITCH_NS = 15 * 60 * 1_000_000_000
RECOVERY_NS = 4 * 60 * 60 * 1_000_000_000

_VOLUME = dict(positions=2000, orders=61, original_reserved=120, additional_reserved=3,
               on_hand=31920, remaining_usd="31.920", dispatches=0, writes=0)


def _hash(value):
    fingerprint(value)
    require(value != "0" * 64)
    return value


def _measurement(name, limit, phases, *, uncertainty=0):
    if phases is None:
        elapsed = upper = None
        status = "unmeasured"
    else:
        elapsed = integer(sum(integer(duration) for duration in phases.values()))
        upper = integer(elapsed + uncertainty)
        if elapsed > limit:
            status = "over_target"
        elif upper <= limit:
            status = "within_target"
        else:
            status = "insufficient_precision"
    return dict(measurement=name, limit_ns=limit, elapsed_ns=elapsed, upper_bound_ns=upper,
                phases_ns=phases, status=status, scope="fictional", outcome="hold",
                publish_allowed=False, promotion_allowed=False, cutover_allowed=False)


def switch_measurement(*, started, admitted, offline, collected, reserved, finished,
                       stock_sha256, queue_sha256, sweep_hashes):
    """Use adjacent boundaries from one monotonic clock, including both restarts."""
    marks = [integer(t, 0) for t in (started, admitted, offline, collected, reserved, finished)]
    phases = dict(zip(("opening", "outage", "collection", "reservation", "replay"),
                      (b - a for a, b in zip(marks, marks[1:])), strict=True))
    result = _measurement("switch", SWITCH_NS, phases)
    require(result["elapsed_ns"] == finished - started)
    require(type(sweep_hashes) is list and len(sweep_hashes) == 3)
    require(len({_hash(v) for v in sweep_hashes}) == 3)
    return dict(result, controls=dict(_VOLUME), stock_sha256=_hash(stock_sha256),
                queue_sha256=_hash(queue_sha256), sweep_hashes=sweep_hashes.copy())


def assess_recovery(data, *, expected_sha256):
    """Compare one retained, independently pinned volume result with the recovery target.

    A missing capture supplies no measurement. Reject incomplete, modified or unsafe
    receipts rather than treating an input error as a measured deadline miss.
    """
    if data is None and expected_sha256 is None:
        return _measurement("recovery", RECOVERY_NS, None)
    require(type(data) is bytes and sha256(data).hexdigest() == _hash(expected_sha256))
    row = decode(data)
    fixed = dict(_VOLUME, scope="fictional", outcome="hold", branch="preserve", publish_allowed=False)
    require(type(row) is dict and row.keys() == fixed.keys() | {
        "capture_us", "restore_us", "source_sha256", "restored_sha256", "release", "tree"})
    # Compare typed JSON, since False == 0 and True == 1 in Python.
    require(encode(fixed) == encode({key: row[key] for key in fixed}))
    require(_hash(row["source_sha256"]) == row["restored_sha256"])
    for key in ("release", "tree"):
        value = row[key]
        require(type(value) is str and re.fullmatch("[0-9a-f]{40}", value) and int(value, 16))
    phases = dict(capture=integer(row["capture_us"]) * 1000, restore=integer(row["restore_us"]) * 1000)
    # volume_restore floors each duration to microseconds. Either can have lost 999 ns.
    result = _measurement("recovery", RECOVERY_NS, phases, uncertainty=2 * 999)
    return dict(result, receipt_sha256=expected_sha256, release=row["release"], tree=row["tree"],
                ledger_sha256=row["source_sha256"], controls=dict(_VOLUME))
