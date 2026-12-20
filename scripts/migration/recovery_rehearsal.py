"""Hold-only evidence from the two fictional returns and separate loopback issuer exercise."""

import re

from snapshot import digest, encode, fingerprint
from values import integer, require


def _fields(row, names):
    require(type(row) is dict and row.keys() == set(names.split()))


def _branch(row, name, shipped, writes):
    _fields(row, "branch reasons publish_allowed elapsed_us restore_us archive_sha256 baseline_sha256 "
                 "projection_sha256 before after outcome")
    require(row["branch"] == name and row["publish_allowed"] is False)
    require(row["reasons"] == (["ledger_changed", "current_not_clear"] if shipped else []))
    require(integer(row["elapsed_us"]) > integer(row["restore_us"]))
    for key in ("archive_sha256", "baseline_sha256", "projection_sha256"):
        fingerprint(row[key])

    before = row["before"]
    _fields(before, "ledger_sha256 market_sha256 writes_sha256 writes received_writes pending_writes publisher_disabled")
    for key in ("ledger_sha256", "market_sha256", "writes_sha256"):
        fingerprint(before[key])
    require((row["baseline_sha256"] == before["ledger_sha256"]) == (shipped == 0))
    require((before["writes_sha256"] == digest([])) == (writes == 0))
    require(integer(before["writes"], 0) == integer(before["received_writes"], 0) == writes)
    require(integer(before["pending_writes"], 0) == 0 and before["publisher_disabled"] is True)
    require(encode(before) == encode(row["after"]))
    expected = dict(on_hand=14-shipped, reserved=1, shipped=shipped, sellable=13-shipped)
    require(encode(row["outcome"]) == encode(expected))


def _returns(receipt):
    _fields(receipt, "catch_up preserve restart_us reservation_us filing_us")
    for key in ("restart_us", "reservation_us", "filing_us"):
        integer(receipt[key])
    first, second = receipt["catch_up"], receipt["preserve"]
    _branch(first, "catch_up", shipped=0, writes=0)
    _branch(second, "preserve", shipped=2, writes=3)
    require(first["archive_sha256"] == second["archive_sha256"])
    require(first["baseline_sha256"] == second["baseline_sha256"])
    require(first["projection_sha256"] != second["projection_sha256"])
    require(first["before"]["market_sha256"] != second["before"]["market_sha256"])


def _handover(receipt):
    _fields(receipt, "elapsed_us race stock_before_sha256 stock_after_sha256 publisher writes received_writes "
                     "pending_writes frozen_issuers history")
    integer(receipt["elapsed_us"])
    require(encode(receipt["race"]) == encode(dict(grants=1, admissions=1, state="sending", frozen=True)))
    fingerprint(receipt["stock_before_sha256"])
    require(receipt["stock_before_sha256"] == receipt["stock_after_sha256"])
    require(receipt["publisher"] == "disabled" and integer(receipt["pending_writes"], 0) == 0)
    history = receipt["history"]
    require(type(history) is list and len(history) == integer(receipt["frozen_issuers"]) == 6)
    # The dropped V2 reply stays unattributed even after the operator's review.
    issuers = ("legacy", "v2", "legacy", "v2", "v2", "legacy")
    outcomes = (None, None, "acknowledged", "acknowledged", "unknown", "acknowledged")
    for n, row in enumerate(history):
        _fields(row, "generation issuer request frozen state outcome proof")
        require(integer(row["generation"]) == n + 1 and row["frozen"] is True)
        require(row["issuer"] == issuers[n] and row["outcome"] == outcomes[n])
        fingerprint(row["request"])
        if outcomes[n] is None:
            require(row["state"] == "ready" and row["proof"] is None)
        else:
            require(row["state"] == "verified")
            fingerprint(row["proof"])
    require(len({row["proof"] for row in history[2:]}) == 4)
    requests = [row["request"] for row in history]
    require(requests[:2] == requests[2:4] and requests[5] == requests[0] and len(set(requests)) == 3)
    require(receipt["writes"] == requests[2:] and integer(receipt["received_writes"]) == 4)


def rehearse_recovery(*, release):
    """Run the installed fictional labs. The caller supplies the release under review."""
    require(type(release) is str and re.fullmatch("[a-f0-9]{40}", release) and int(release, 16))
    # Keep the isolated instance and simulator dependencies out of offline imports.
    import verify_catchup
    import verify_fence

    returns = verify_catchup.verify()
    _returns(returns)
    handover = verify_fence.verify()
    _handover(handover)
    return dict(release=release, scope="fictional", outcome="hold", publish_allowed=False,
                promotion_allowed=False, returns=returns, handover=handover)
