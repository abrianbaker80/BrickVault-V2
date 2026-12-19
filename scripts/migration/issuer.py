"""One-use write permissions for the loopback handover rehearsal only.

The external journal belongs to neither simulated publisher. A listener holds
one immutable permit. No client header can change its issuer or generation.
This exercises serialization and recovery, not real network authentication.
"""

from dataclasses import dataclass
from uuid import uuid4

from snapshot import decode, digest, fingerprint
from values import integer, require, uuid_string


@dataclass(frozen=True)
class Permit:
    store: str
    generation: int
    issuer: str
    nonce: str
    request: str

    def __post_init__(self):
        uuid_string(self.store)
        integer(self.generation)
        require(self.issuer in ("legacy", "v2"))
        uuid_string(self.nonce)
        fingerprint(self.request)


class Journal:
    def __init__(self, sql):
        self.sql = sql

    def initialize(self, store):
        self.sql(f"""
            BEGIN;
            CREATE SCHEMA handover;
            CREATE TABLE handover.store (
                singleton boolean PRIMARY KEY CHECK (singleton), id uuid NOT NULL UNIQUE
            );
            INSERT INTO handover.store VALUES (true, '{uuid_string(store)}');
            CREATE TABLE handover.turns (
                generation bigint PRIMARY KEY CHECK (generation > 0),
                store uuid NOT NULL REFERENCES handover.store(id),
                issuer text NOT NULL CHECK (issuer IN ('legacy','v2')),
                nonce uuid NOT NULL UNIQUE, request text NOT NULL,
                frozen boolean NOT NULL DEFAULT false,
                state text NOT NULL DEFAULT 'ready'
                    CHECK (state IN ('ready','sending','acknowledged','unknown','verified')),
                outcome text CHECK (outcome IN ('acknowledged','unknown')),
                proof text,
                CHECK ((state IN ('ready','sending')) = (outcome IS NULL)),
                CHECK ((state = 'verified') = (proof IS NOT NULL))
            );
            CREATE UNIQUE INDEX single_issuer ON handover.turns ((true)) WHERE NOT frozen;
            COMMIT;
        """)

    def _change(self, statement):
        # Each call uses a separate psql connection. Commit the admission
        # before touching the store. Never hold the lock during network I/O.
        result = self.sql(f"""
            BEGIN ISOLATION LEVEL READ COMMITTED;
            LOCK TABLE handover.turns IN EXCLUSIVE MODE;
            {statement} RETURNING 1;
            COMMIT;
        """).strip()
        require(result in (b"", b"1"))
        return result == b"1"

    def grant(self, store, prior, issuer, request):
        turn = Permit(store, integer(prior, 0) + 1, issuer, str(uuid4()), digest(request))
        granted = self._change(f"""
            INSERT INTO handover.turns (generation,store,issuer,nonce,request)
            SELECT {turn.generation},id,'{turn.issuer}','{turn.nonce}','{turn.request}'
            FROM handover.store WHERE id='{turn.store}'
            AND {prior}=(SELECT coalesce(max(generation),0) FROM handover.turns)
            AND NOT EXISTS (SELECT FROM handover.turns
                WHERE NOT frozen OR state NOT IN ('ready','verified'))
        """)
        return turn if granted else None

    def _transition(self, turn, update, condition):
        require(type(turn) is Permit)
        return self._change(f"""
            UPDATE handover.turns SET {update}
            WHERE store='{turn.store}' AND generation={turn.generation} AND nonce='{turn.nonce}'
            AND issuer='{turn.issuer}' AND request='{turn.request}' AND {condition}
        """)

    def freeze(self, turn):
        return self._transition(turn, "frozen=true", "NOT frozen")

    def admit(self, turn, request):
        return digest(request) == turn.request and self._transition(
            turn, "state='sending'", "NOT frozen AND state='ready'")

    def finish(self, turn, *, acknowledged):
        require(type(acknowledged) is bool)
        outcome = "acknowledged" if acknowledged else "unknown"
        return self._transition(turn, f"state='{outcome}',outcome='{outcome}'", "state='sending'")

    def record_review(self, turn, outcome, evidence):
        """Called by the coordinator after independent reads and any V2 settlement."""
        require(outcome in ("acknowledged", "unknown"))
        require(evidence["store"] == turn.store and evidence["request"] == turn.request)
        require(integer(evidence["generation"]) == turn.generation and evidence["outcome"] == outcome)
        fingerprint(evidence["comparison"])
        if turn.issuer == "v2":
            uuid_string(evidence["attempt"])
            uuid_string(evidence["intent"])
            require(evidence["decision"] == ("operator_closed_unattributed" if outcome == "unknown" else "confirmed"))
        else:
            # The legacy fixture has no settlement workflow for an ambiguous send.
            require(outcome == "acknowledged" and evidence["decision"] == "read_back")
        return self._transition(turn, f"proof='{digest(evidence)}',state='verified'",
                                f"frozen AND state='{outcome}'")

    def history(self):
        return decode(self.sql("""
            SELECT coalesce(json_agg(row_to_json(t) ORDER BY generation),'[]') FROM handover.turns t;
        """))


class Channel:
    """The simulated store has no listener of its own. Every mutation passes here."""

    def __init__(self, market, journal, turn):
        self.market, self.journal, self.turn = market, journal, turn
        self.result = market.result
        self.release = market.release

    def handle(self, method, path, body, peer, expected_store=None, if_match=None, *, body_present=False):
        if peer != "127.0.0.1" or self.market.store_id != self.turn.store:
            return self.result(412)
        if method == "GET":
            return self.market.handle(method, path, body, peer, expected_store, if_match, body_present=body_present)
        if (expected_store != self.turn.store or body_present != (body is not None) or if_match is not None
                or not self.journal.admit(self.turn, (method, path, body))):
            return self.result(403)
        # A crash before finish leaves 'sending' durable and blocks every grant.
        response = self.market.handle(method, path, body, peer, expected_store, if_match, body_present=body_present)
        acknowledged = False
        if response is not None:
            status, document = response
            if status == {"PUT": 200, "POST": 201}.get(method) and document["meta"]["code"] == status:
                lot = document["data"]["inventory_id"]
                acknowledged = type(lot) is int and lot > 0 and (method == "POST" or path.endswith(f"/{lot}"))
        require(self.journal.finish(self.turn, acknowledged=acknowledged))
        return response
