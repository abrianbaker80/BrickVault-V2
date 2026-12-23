"""Verify restricted source records in place. No row values leave the restore."""

from hashlib import sha256
from pathlib import Path

from observer import guarded
from snapshot import RESTORED, decode, digest, fingerprint, rehearse
from source_map import CLIENTS, SOURCES
from values import integer, require


def _locator(source, key):
    # Match the database's ordered, length-prefixed UTF-8 text fields. Never
    # interpolate the supplied key, even for a text key with psql metacharacters.
    require(type(source) is str and source in SOURCES and source not in CLIENTS)
    require(type(key) is tuple and len(key) == len(SOURCES[source].key))
    result = sha256()
    for piece in key:
        require(type(piece) is str and "\x00" not in piece)
        try:
            raw = piece.encode("utf-8")
        except UnicodeError:
            raise ValueError("invalid archive key") from None
        result.update(str(len(raw)).encode("ascii") + b":" + raw)
    return result.hexdigest()


def _statement(name, locator):
    # Only code-owned identifiers. Render every column, including columns
    # deliberately omitted from the business projection. PostgreSQL composite
    # output quotes embedded delimiters and distinguishes null from empty text.
    fields = [f't."{column}"' for column in SOURCES[name].key]
    # The same default collation name can sort differently on two hosts.
    order = ", ".join(f"convert_to({field}::text,'UTF8')" for field in fields)
    match = "false"
    if locator is not None:
        fingerprint(locator)
        parts = [f"octet_length(convert_to({f}::text,'UTF8'))::text || ':' || {f}::text" for f in fields]
        match = f"sha256(convert_to({' || '.join(parts)},'UTF8')) = decode('{locator}','hex')"
    # Aggregate bounded blocks of fixed-width hashes. Neither raw keys nor
    # the list of individual record hashes is materialized by the client.
    return f"""
        WITH records AS (
            SELECT row_number() OVER (ORDER BY {order}) AS ordinal,
                   sha256(convert_to(ROW(t.*)::text,'UTF8')) AS value_hash, {match} AS selected
            FROM public."{name}" t
        ), blocks AS (
            SELECT (ordinal-1)/1024 AS block, count(*) AS n,
                   sha256(string_agg(value_hash, ''::bytea ORDER BY ordinal)) AS block_hash,
                   count(*) FILTER (WHERE selected) AS hits,
                   max(encode(value_hash,'hex')) FILTER (WHERE selected) AS found
            FROM records GROUP BY 1
        )
        SELECT json_build_array('{name}', coalesce(sum(n),0),
               encode(sha256(coalesce(string_agg(block_hash, ''::bytea ORDER BY block), ''::bytea)), 'hex'),
               coalesce(sum(hits),0), max(found))
        FROM blocks;
    """


def scan(query, sources, *, source=None, key=None, allow_absent=False):
    """Read all database streams in one guarded repeatable-read transaction."""
    require(isinstance(sources, dict) and sources and sources.keys() <= SOURCES.keys() - CLIENTS)
    require(type(allow_absent) is bool and (not allow_absent or source is not None))
    require((source is None) == (key is None))
    locator = None if source is None else _locator(source, key)
    require(source is None or source in sources)
    statements = ["""/* bv_archive_rows_v1 */
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL DateStyle = 'ISO, YMD';
        SET LOCAL IntervalStyle = 'iso_8601';
        SET LOCAL bytea_output = 'hex';
        SET LOCAL extra_float_digits = 3;
        SET LOCAL TimeZone = 'UTC';
    """]
    for name in sorted(sources):
        require(sources[name]["key"] == list(SOURCES[name].key))
        statements.append(_statement(name, locator if name == source else None))
    statements.append("COMMIT;")
    lines = query("\n".join(statements)).split("\n")
    require(len(lines) == len(sources))
    roots, selected = {}, None
    for line in lines:
        row = decode(line)
        require(type(row) is list and len(row) == 5)
        name, count, checksum, hits, found = row
        require(type(name) is str and name in sources and name not in roots)
        entry = sources[name]
        require(integer(count, 0) == entry["count"] and integer(hits, 0) <= count)
        fingerprint(checksum)
        if count == 0:
            require(checksum == sha256(b"").hexdigest())
        roots[name] = digest(["archive-rows-v1", name, entry["key"], entry["definition_sha256"], count, checksum])
        if name == source and (hits or not allow_absent):
            require(hits == 1)
            fingerprint(found)
            selected = found
        else:
            require(hits == 0 and found is None)
    return roots, selected


def _read_record(read, data, proof, source, key, *, allow_absent=False):
    # Call only after validation of all capture bytes, the approved schema
    # and the client evidence. Check the whole inventory even for a miss.
    bundle = decode(data)
    require(bundle["format"] == RESTORED and source in bundle["archive_roots"])
    entries = {name: entry for name, entry in bundle["sources"].items() if name not in CLIENTS}
    query = guarded(read)
    script = Path(__file__).with_name("probe.sql").read_text(encoding="utf-8")
    require(query(script).encode() == proof["probe_data"])
    records = []
    for _ in range(2):
        roots, found = scan(query, entries, source=source, key=key, allow_absent=allow_absent)
        require(roots == bundle["archive_roots"])
        records.append(found)
    require(query(script).encode() == proof["probe_data"] and records[0] == records[1])
    return records[0]


def verify_record(read, data, *, source, key, **proof):
    """Confirm one original primary key against an independently pinned capture.

    The caller authenticates the immutable archive and restore. Keep this result,
    capture bytes and all inputs private. No posting or replay is authorized.
    """
    locator = _locator(source, key)
    report = rehearse(data, **proof)
    found = _read_record(read, data, proof, source, key)
    require(found is not None)
    capture = report["input_sha256"]
    return dict(source=source, capture_sha256=capture, archive_sha256=report["evidence"]["archive_sha256"],
                record_sha256=digest(["archive-record-v1", capture, source, locator, found]),
                opening_allowed=False, promotion_allowed=False, publish_allowed=False, replay_allowed=False)


def compare_record(earlier, later, *, earlier_options, later_options, read_earlier, read_later, source, key):
    """Trace one database key. Equal row content does not prove continuous custody."""
    from delta import compare_snapshots

    locator = _locator(source, key)
    # Reuse the ordered pair's installation, version and reference checks.
    pair = compare_snapshots(earlier, later, earlier_options=earlier_options, later_options=later_options)
    require("archive_inventory" in pair)
    before = _read_record(read_earlier, earlier, earlier_options, source, key, allow_absent=True)
    after = _read_record(read_later, later, later_options, source, key, allow_absent=True)
    require(before is not None or after is not None)
    if before is None:
        status = "added"
    elif after is None:
        status = "removed"
    else:
        status = "unchanged" if before == after else "changed"
    return dict(source=source, status=status, inputs=pair["inputs"],
                comparison_sha256=digest(["archive-comparison-v1", pair["inputs"], source, locator, before, after]),
                opening_allowed=False, promotion_allowed=False, publish_allowed=False, replay_allowed=False)
