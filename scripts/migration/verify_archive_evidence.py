"""Exercise restricted record proofs on a disposable fictional restore."""

from hashlib import sha256

from archive_evidence import verify_record
from examples import uid
from isolated import capture
from snapshot import decode, digest, encode, fingerprint
from values import require

_EVENTS = "inventory_events"
_MARKETS = "pab_watchlist_market_state"
_REQUESTS = "inventory_mutation_requests"
_EVENT = "private-row-a雪|'\"\\:;,$$\nsecond line"
_TAIL = "private-row-z1025"
_KEYS = (("private-row-a|b", "c"), ("private-row-a", "b|c"), ("b|c", "private-row-a"))


def _private(text):
    if "private-row-" in text:
        raise AssertionError("raw archive evidence escaped the restore")


def _reject(action):
    try:
        action()
    except ValueError as error:
        _private(str(error))
        return
    raise AssertionError("accepted invalid archive evidence")


def _reject_drift(read, action, change):
    """Change committed bytes between the two guarded observations."""
    scans = 0

    def interrupted(query):
        nonlocal scans
        result = read(query)
        if "bv_archive_rows_v1" in query:
            scans += 1
            if scans == 1:
                change()
        return result

    _reject(lambda: action(interrupted))
    require(scans == 2)


def verify_archive_evidence(sql, db, inputs, *, observer):
    clone = "brickvault_restore_archive"
    sql(f"CREATE DATABASE {clone} TEMPLATE {db};")

    def edit(statement):
        return sql(f"\\connect {clone}\n" + statement).strip()

    # The first two pairs collide under delimiter concatenation. The last
    # two have identical components in different primary-key order.
    edit(f"""
        INSERT INTO inventory_events VALUES ($fixture${_EVENT}$fixture$);
        INSERT INTO inventory_events
            SELECT 'private-row-z' || lpad(i::text, 4, '0') FROM generate_series(1, 1025) i;
        INSERT INTO pab_watchlist_market_state VALUES
            ('private-row-a|b','c'), ('private-row-a','b|c'), ('b|c','private-row-a'),
            ('Z','fr'), ('Z','AZ'), ('Z','az'), ('é','qa');
    """)
    counts = inputs["manifest"]["row_counts"].copy()
    counts["public." + _EVENTS] += 1026
    counts["public." + _MARKETS] += 7
    options = dict(inputs, manifest=dict(inputs["manifest"], row_counts=counts))
    reader = observer(sql, clone)

    def read(query):
        _private(query)
        result = reader(query)
        _private(result)
        return result

    def snapshot(query):
        data, proof = capture(query, **options)
        _private(data.decode())
        require(proof["capture_sha256"] == sha256(data).hexdigest())
        return data, proof

    def receipt(data, proof, source, key):
        result = verify_record(read, data, source=source, key=key, **proof)
        _private(encode(result))
        fingerprint(result["record_sha256"])
        require(encode(result) == encode(dict(
            source=source, capture_sha256=proof["capture_sha256"], archive_sha256=inputs["archive_sha256"],
            record_sha256=result["record_sha256"], opening_allowed=False, promotion_allowed=False,
            publish_allowed=False, replay_allowed=False)))
        return result["record_sha256"]

    data, proof = snapshot(read)
    original = decode(data)
    for source in (_EVENTS, _MARKETS):
        entry = original["sources"][source]
        expected = digest(["archive-member-v1", original["database_sha256"], original["archive_roots"][source]])
        require("rows" not in entry and entry["checksum"] == expected)
    # Independent byte ordering for this single block of composite keys.
    # These fields need no quoting in PostgreSQL composite text output.
    ordered = ("(Z,AZ)", "(Z,az)", "(Z,fr)", "(b|c,private-row-a)", "(private-row-a,b|c)",
               "(private-row-a|b,c)", "(é,qa)")
    block = sha256(b"".join(sha256(row.encode("utf-8")).digest() for row in ordered)).digest()
    definition = original["sources"][_MARKETS]["definition_sha256"]
    require(original["archive_roots"][_MARKETS] == digest(
        ["archive-rows-v1", _MARKETS, ["watch_id", "locale"], definition, len(ordered), sha256(block).hexdigest()]))
    first = receipt(data, proof, _EVENTS, (_EVENT,))
    require(first == receipt(data, proof, _EVENTS, (_EVENT,)))
    require(first != receipt(data, proof, _EVENTS, (_TAIL,)))
    require(len({receipt(data, proof, _MARKETS, key) for key in _KEYS}) == 3)
    receipt(data, proof, _REQUESTS, (uid(1),))

    for source, key in (
            (_EVENTS, ("private-row-absent",)), (_EVENTS, ()), (_EVENTS, [_EVENT]), (_EVENTS, (1,)),
            (_EVENTS, (_EVENT + "\x00",)), ("unknown", (_EVENT,)), ("client_inventory", (uid(6),)),
            (_MARKETS, ("private-row-a",)), (_MARKETS, _KEYS[0][::-1]), (_MARKETS, _KEYS[0] + ("c",))):
        _reject(lambda: verify_record(read, data, source=source, key=key, **proof))
    _reject(lambda: verify_record(read, data + b"\n", source=_EVENTS, key=(_EVENT,), **proof))
    _reject(lambda: capture(read, **inputs))  # The original counts no longer match this clone.

    # Reject extra raw data even alongside otherwise valid scan results.
    def extra_column(query):
        result = read(query)
        if "bv_archive_rows_v1" not in query:
            return result
        lines = result.splitlines()
        lines[1] = encode(decode(lines[1]) + ["private-row-disclosure"])
        return "\n".join(lines)

    _reject(lambda: capture(extra_column, **options))
    _reject(lambda: verify_record(extra_column, data, source=_EVENTS, key=(_EVENT,), **proof))

    # Both payloads project to has_request_payload=true. Only the full-row
    # evidence can detect this change in an otherwise identical staged table.
    def change_payload():
        changed = edit(f"""
            UPDATE inventory_mutation_requests SET request_payload=jsonb_build_object('evidence','private-row-body')
            WHERE request_id='{uid(1)}' RETURNING 1;
        """)
        require(changed == b"1")

    _reject_drift(read, snapshot, change_payload)
    _reject(lambda: verify_record(read, data, source=_EVENTS, key=(_EVENT,), **proof))
    updated, current = snapshot(read)
    after = decode(updated)
    require(after["sources"] == original["sources"] and after["controls"] == original["controls"])
    roots = original["archive_roots"]
    require({name for name in roots if roots[name] != after["archive_roots"][name]} == {_REQUESTS})
    receipt(updated, current, _EVENTS, (_EVENT,))

    def swap_locales():
        changed = edit("""
            WITH swapped AS (
                UPDATE pab_watchlist_market_state SET locale=CASE locale WHEN 'c' THEN 'b|c' ELSE 'c' END
                WHERE watch_id IN ('private-row-a|b','private-row-a') RETURNING 1
            ) SELECT count(*) FROM swapped;
        """)
        require(changed == b"2")

    def lookup(query):
        return verify_record(query, updated, source=_EVENTS, key=(_EVENT,), **current)

    _reject_drift(read, lookup, swap_locales)
    _reject(lambda: lookup(read))
    print("Restricted archive proofs distinguished ordered keys and rejected hidden changes without exposing rows.")
