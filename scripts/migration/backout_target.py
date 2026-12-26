"""Single-use fictional fallback for verify_postgres.disposable, never a V1 writer.

The two supported seeds are a set sale and a translated parts opening. The
caller reconciles business facts independently. This target enforces exact
images, atomic replacement and one immutable evidence record, including on replay.
"""

from subprocess import CalledProcessError

from snapshot import FIELDS, decode, encode
from values import integer, require, stamp


TABLES = ("parts", "colors", "sets", "locations", "inventory_items", "inventory_locations",
          "orders", "order_items", "order_item_allocations", "sync_queue")
HISTORY = ("parts", "colors", "sync_queue")
FLAGS = {"is_archived", "has_box", "has_instructions", "is_primary", "drive_thru_sent", "is_substitution",
         "has_dispatch_attempt", "has_remote_result", "has_processed_at"}
TIMES = {"date_added", "date_ordered", "packed_at", "shipped_at", "released_at", "consumed_at"}
MONEY = {"price_per_unit", "cost_per_unit", "price_paid", "total_amount", "shipping_cost"}
REFERENCES = {
    "part_id": "parts", "color_id": "colors",
    "parent_location_id": "locations", "location_id": "locations", "inventory_id": "inventory_items",
    "inventory_location_id": "inventory_locations", "order_id": "orders", "order_item_id": "order_items",
}


def _projection(tables, *, part_opening=False):
    require(isinstance(tables, dict) and tables.keys() == FIELDS.keys())
    # Keep the set projection closed to additional streams. Only a parts seed
    # can introduce the catalog and historical queue, never the return payload.
    excluded = ("sets",) if part_opening else HISTORY
    result = {name: [] for name in TABLES}
    for name, rows in tables.items():
        require(isinstance(rows, list))
        if name not in TABLES or name in excluded:
            require(not rows)
            continue
        fields = FIELDS[name]
        index = {}
        for row in rows:
            require(isinstance(row, dict) and row.keys() == set(fields))
            key = integer(row[fields[0]], 0 if name == "colors" else 1)
            require(key not in index)
            for field in FLAGS.intersection(row):
                require(type(row[field]) is bool)
            if name == "sync_queue":
                integer(row["retry_count"], 0)
            for field in TIMES.intersection(row):
                if row[field] is not None:
                    stamp(row[field])
            index[key] = row
        result[name] = [index[key] for key in sorted(index)]
    return result


def _seed_image(seed):
    require(isinstance(seed, dict))
    return _projection(seed, part_opening=bool(seed.get("parts")))


def _column(field, primary):
    if field == primary:
        return f"{field} bigint PRIMARY KEY"
    if field in REFERENCES:
        return f"{field} bigint REFERENCES backout.{REFERENCES[field]}"
    if field.endswith("_id"):
        return f"{field} bigint"
    if field.startswith("quantity") or field == "retry_count":
        return f"{field} bigint NOT NULL CHECK ({field} >= 0)"
    if field in FLAGS:
        return f"{field} boolean NOT NULL"
    if field in MONEY:
        return f"{field} numeric CHECK ({field} >= 0)"
    # Keep the original local timestamp strings, including fractional precision.
    return f"{field} text"


def _literal(value):
    # The disposable psql wrapper takes SQL on stdin. No fixture content can
    # become SQL, dollar-quote delimiters or psql backslash commands.
    raw = encode(value)
    require(decode(raw) == value)
    return f"convert_from(decode('{raw.encode().hex()}', 'hex'), 'UTF8')::jsonb"


def _run(sql, statement):
    try:
        return sql("""
            BEGIN;
            SET LOCAL search_path = pg_catalog;
            DO $$ BEGIN
                IF current_user <> 'fixture' OR current_database() <> 'postgres'
                   OR inet_server_addr() IS DISTINCT FROM '127.0.0.1'::inet THEN
                    RAISE EXCEPTION 'Expected disposable fixture';
                END IF;
            END $$;
        """ + statement + "\nCOMMIT;")
    except CalledProcessError as error:
        raise ValueError("fictional recovery transaction failed") from error


def _insert(image):
    return "\n".join(
        f"INSERT INTO backout.{name} SELECT * FROM jsonb_populate_recordset("
        f"NULL::backout.{name}, {image}->'{name}');" for name in TABLES)


def initialize(sql, seed):
    """Anchor an exact before-image in a fresh, dedicated fixture schema."""
    original = _literal(_seed_image(seed))
    ddl, image = [], []
    for name in TABLES:
        fields = FIELDS[name]
        columns = ", ".join(_column(field, fields[0]) for field in fields)
        ddl.append(f"CREATE TABLE backout.{name} ({columns});")
        projected = ", ".join(f"{key}::text AS {key}" if key in MONEY else key for key in fields)
        image.append(f"'{name}', (SELECT coalesce(jsonb_agg(r ORDER BY r.{fields[0]}), '[]') "
                     f"FROM (SELECT {projected} FROM backout.{name}) r)")
    _run(sql, f"""
        CREATE SCHEMA backout;
        {' '.join(ddl)}
        CREATE FUNCTION backout.image() RETURNS jsonb LANGUAGE sql STABLE AS $$
            SELECT jsonb_build_object({', '.join(image)});
        $$;
        CREATE TABLE backout.origin (singleton boolean PRIMARY KEY CHECK (singleton), seed jsonb NOT NULL);
        CREATE TABLE backout.proof (singleton boolean PRIMARY KEY CHECK (singleton),
                                    recovered jsonb NOT NULL, evidence jsonb NOT NULL);
        CREATE FUNCTION backout.immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Recovery evidence is immutable';
        END $$;
        CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON backout.origin
            FOR EACH STATEMENT EXECUTE FUNCTION backout.immutable();
        CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON backout.proof
            FOR EACH STATEMENT EXECUTE FUNCTION backout.immutable();
        DO $$
        DECLARE original jsonb := {original};
        BEGIN
            {_insert('original')}
            IF backout.image() <> original THEN RAISE EXCEPTION 'Seed changed on storage'; END IF;
            INSERT INTO backout.origin VALUES (true, original);
        END $$;
    """)


def apply(sql, seed, recovered, evidence):
    """Accept the first exact transition or a replay with the same proof and unchanged state."""
    require(isinstance(evidence, dict))
    original = _seed_image(seed)
    desired = _projection(recovered, part_opening=bool(original["parts"]))
    # The original requests and their outcomes stay historical, even when
    # the store has moved on. Never retarget or enqueue them during recovery.
    for name in HISTORY:
        require(encode(original[name]) == encode(desired[name]))
    relations = ", ".join("backout." + name for name in (*TABLES, "origin", "proof"))
    clear = " ".join(f"DELETE FROM backout.{name};" for name in reversed(TABLES))
    accepted = _run(sql, f"""
        LOCK TABLE {relations} IN EXCLUSIVE MODE;
        CREATE TEMP TABLE request AS SELECT {_literal(original)} AS original,
            {_literal(desired)} AS desired, {_literal(evidence)} AS receipt;
        DO $$
        DECLARE desired_image jsonb;
        BEGIN
            SELECT desired INTO desired_image FROM request, backout.origin
            WHERE original = seed AND backout.image() = seed AND NOT EXISTS (SELECT FROM backout.proof);
            IF FOUND THEN
                {clear}
                {_insert('desired_image')}
                INSERT INTO backout.proof SELECT true, desired_image, receipt FROM request;
                IF NOT EXISTS (SELECT FROM request, backout.proof WHERE desired = recovered
                               AND receipt = evidence AND backout.image() = recovered) THEN
                    RAISE EXCEPTION 'Recovery or proof changed on storage';
                END IF;
            END IF;
        END $$;
        SELECT EXISTS (SELECT FROM request, backout.origin, backout.proof
                       WHERE original = seed AND desired = recovered AND receipt = evidence
                       AND backout.image() = recovered);
    """)
    require(accepted.strip() == b"t")


def read(sql):
    """Read all projected relations and the receipt under one statement snapshot."""
    tables, evidence = decode(_run(sql, """
        SELECT jsonb_build_array(backout.image(), (SELECT evidence FROM backout.proof));
    """))
    require(tables.keys() == set(TABLES))
    return {name: tables.get(name, []) for name in FIELDS}, evidence
