"""Hold-only evidence from the two fictional returns and separate loopback issuer exercise."""

from hashlib import sha256
import re

from snapshot import decode, digest, encode, fingerprint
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


def _order_handover(receipt, quantity_request):
    """Check both views of the mixed order and inventory exercise, including the denied follow-up."""
    _fields(receipt, "history frozen_issuers unresolved_sends writes received_writes pending_writes "
                     "notices late_status blocked_notice")
    require(integer(receipt["received_writes"]) == 5 and integer(receipt["pending_writes"], 0) == 0)
    require(integer(receipt["unresolved_sends"]) == integer(receipt["notices"]) == 1)
    history = receipt["history"]
    require(type(history) is list and len(history) == integer(receipt["frozen_issuers"]) == 6)

    # Independent versions of the fictional order headers and batches. The fixture test derives
    # these from order_documents so changes to the expected snapshots require explicit review.
    paid = "c3929f1bfac6eb522082e4e5b7964f2ee1ba9ae3e673a69545d2f97e6df0afe4"
    tracked = "b13b9fa0a688ac10a0438b715f5a20f6121a0d1a2140e0e4e33df88ace62299f"
    shipped = "737fd4881617eba42f96ed3702371cc019cdb20a20e3a2affd338d3ba72acb7a"
    other_tracked = "ee3d250836aa7281e3d3a805d031b258d8bc451fd4a56d8b34b36a489c1d34fe"
    other_shipped = "3443c85cd827d53cf6cae4856f15a3f478d44e303c54780b7d231663f05bf829"
    first, second = "/api/store/v1/orders/71851", "/api/store/v1/orders/71852"
    quantity = ("PUT", "/api/store/v1/inventories/41563", {"quantity": "+1"})
    require(digest(quantity) == quantity_request)
    status = {"field": "status", "value": "SHIPPED"}
    actions = (
        quantity,  # unused first grant
        ("PUT", first, {"shipping": {"tracking_no": "TRAIN-01"}}, f'"{paid}"'),
        ("PUT", first + "/status", status, f'"{tracked}"'),
        ("POST", first + "/drive_thru", None, f'"{shipped}"'),
        quantity,
        ("PUT", second + "/status", status, f'"{other_tracked}"'),
    )
    require(receipt["writes"] == [digest(action[:3]) for action in actions[1:]])
    require(receipt["late_status"] == "SHIPPED")
    require(receipt["blocked_notice"] == digest(("POST", second + "/drive_thru", None, f'"{other_shipped}"')))
    for n, (row, action) in enumerate(zip(history, actions, strict=True), 1):
        _fields(row, "generation issuer request order_write frozen state outcome proof")
        require(integer(row["generation"]) == n and row["frozen"] is True)
        require(row["issuer"] == ("v2" if n == 6 else "legacy"))
        require(row["order_write"] is (len(action) == 4) and row["request"] == digest(action))
        if n == 1:
            require(row["state"] == "ready" and row["outcome"] is None and row["proof"] is None)
        elif n == 6:
            require(row["state"] == row["outcome"] == "unknown" and row["proof"] is None)
        else:
            require(row["state"] == "verified" and row["outcome"] == "acknowledged")
            fingerprint(row["proof"])
    require(len({row["proof"] for row in history[1:5]}) == 4)


def _handover(receipt):
    _fields(receipt, "elapsed_us race stock_before_sha256 stock_after_sha256 publisher writes received_writes "
                     "pending_writes frozen_issuers history order_handover")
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
    _order_handover(receipt["order_handover"], requests[0])


def check_recovery(data, *, expected_sha256, release):
    """Recheck a retained fictional exercise without running the labs."""
    require(type(data) is bytes and sha256(data).hexdigest() == expected_sha256)
    require(type(release) is str and re.fullmatch("[a-f0-9]{40}", release) and int(release, 16))
    record = decode(data)
    _fields(record, "release scope outcome publish_allowed promotion_allowed returns handover")
    require(record["release"] == release and record["scope"] == "fictional" and record["outcome"] == "hold")
    require(record["publish_allowed"] is False and record["promotion_allowed"] is False)
    _returns(record["returns"])
    _handover(record["handover"])
    return record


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
