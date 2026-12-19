"""Review and apply opening occupancy in a disposable V2 migration lab."""

from decimal import Decimal
import json
import re

from values import require, uuid_string


def _proposal(run_id):
    return f"""
        SELECT jsonb_agg(to_jsonb(c) ORDER BY c.position_id) AS positions
        FROM brickvault.opening_stock_candidates c WHERE c.run_id='{uuid_string(run_id)}'
    """


def preview(lab, run_id):
    """Keep this private. The reviewer sees the exact roster and excluded units."""
    require(lab.gateway_bind == "127.0.0.1")
    response = lab.sql(f"""
        WITH roster AS ({_proposal(run_id)}), totals AS (
            SELECT coalesce(sum(quantity),0) AS units FROM brickvault.opening_positions
            WHERE run_id='{run_id}'
        )
        -- Aggregate independently. Grouping on the whole JSON roster once
        -- per source position makes a large preview quadratic.
        SELECT jsonb_build_object('recorded',totals.units,'positions',roster.positions,
            'digest',encode(sha256(convert_to(roster.positions::text,'UTF8')),'hex'))
        FROM totals CROSS JOIN roster
        WHERE EXISTS (SELECT FROM brickvault.opening_seals WHERE run_id='{run_id}')
    """, lab.database, "bv_migrator")
    # Hash the database's original JSONB representation, before conversion to
    # Python types. Reformatting decimal costs would change the reviewed bytes.
    require(bool(response))
    raw = json.loads(response, parse_float=Decimal)
    positions = raw["positions"] or []
    units = sum(p["quantity"] for p in positions)
    require(0 <= units <= raw["recorded"])
    return dict(run_id=run_id, positions=positions, included=units, excluded=raw["recorded"]-units,
                reviewed_sha256=raw["digest"] if positions else None)


def admit(lab, run_id, reviewed_sha256):
    """Accept only a specific reviewed roster. An exact retry reads the original receipt."""
    require(lab.gateway_bind == "127.0.0.1")
    uuid_string(run_id)
    require(isinstance(reviewed_sha256, str) and re.fullmatch("[a-f0-9]{64}", reviewed_sha256))
    response = lab.sql(f"""
        BEGIN;
        SELECT pg_advisory_xact_lock(471139,145);
        WITH roster AS ({_proposal(run_id)})
        INSERT INTO brickvault.opening_stock_admissions(run_id,reviewed_sha256,positions)
        SELECT '{run_id}','{reviewed_sha256}',positions FROM roster
        WHERE NOT EXISTS (SELECT FROM brickvault.opening_stock_admissions);
        SELECT reviewed_sha256 FROM brickvault.opening_stock_admissions WHERE run_id='{run_id}';
        COMMIT
    """, lab.database, "bv_migrator")
    require(response.strip() == reviewed_sha256)
