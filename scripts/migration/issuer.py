"""One-use write permissions for the loopback handover rehearsal only.

The external journal belongs to neither simulated publisher. A listener holds
one immutable permit. No client header can change its issuer or generation.
This exercises serialization and recovery, not real network authentication.
"""

from dataclasses import dataclass
import re
from uuid import uuid4

from snapshot import decode, digest, fingerprint
from values import integer, require, uuid_string


INVENTORIES = "/api/store/v1/inventories"
ORDER = re.compile(r"(/api/store/v1/orders/([1-9][0-9]{0,18}))(/status|/drive_thru)?")


def supported_order(suffix, method, body, if_match):
    if type(if_match) is not str or not re.fullmatch(r'"[0-9a-f]{64}"', if_match):
        return False
    if suffix == "/drive_thru":
        return method == "POST" and body is None
    if suffix == "/status":
        return method == "PUT" and body == {"field": "status", "value": "SHIPPED"}
    if method != "PUT" or type(body) is not dict or set(body) != {"shipping"}:
        return False
    shipping = body["shipping"]
    return (type(shipping) is dict and set(shipping) == {"tracking_no"}
            and type(shipping["tracking_no"]) is str and bool(shipping["tracking_no"].strip()))


def success(response, status, store):
    """Return only well-formed simulator successes. Write replies can omit the store ID."""
    if type(response) is not tuple or len(response) != 2:
        return None
    code, document = response
    if type(code) is not int or code != status or type(document) is not dict:
        return None
    meta = document.get("meta")
    if (type(meta) is dict and type(meta.get("code")) is int and meta["code"] == status
            and meta.get("simulator_id", store) == store):
        return document
    return None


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
                nonce uuid NOT NULL UNIQUE, request text NOT NULL, order_write boolean NOT NULL,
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
        order_write = ORDER.fullmatch(request[1]) is not None
        granted = self._change(f"""
            INSERT INTO handover.turns (generation,store,issuer,nonce,request,order_write)
            SELECT {turn.generation},id,'{turn.issuer}','{turn.nonce}','{turn.request}',{order_write}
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
        # The installed V2 settlement in this rehearsal covers inventory only.
        # A late order read or inventory settlement must never resolve an unknown order send.
        condition = f"frozen AND state='{outcome}'"
        if outcome == "unknown":
            condition += " AND NOT order_write"
        return self._transition(turn, f"proof='{digest(evidence)}',state='verified'", condition)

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

    def _read_order(self, order):
        observed = self.market.handle("GET", order[1], None, "127.0.0.1", self.turn.store)
        fetched = success(observed, 200, self.turn.store)
        if fetched is None:
            return None, None
        meta, data = fetched["meta"], fetched.get("data")
        token = meta.get("simulator_order_token")
        if (meta.get("simulator_id") != self.turn.store or type(meta.get("simulator_order_id")) is not int
                or meta["simulator_order_id"] != int(order[2]) or type(token) is not str
                or not re.fullmatch("[0-9a-f]{64}", token)
                or type(data) is not dict or type(data.get("order_id")) is not int
                or data["order_id"] != int(order[2]) or type(data.get("shipping")) is not dict
                or type(data["shipping"].get("tracking_no")) is not str
                or type(data.get("sent_drive_thru")) is not bool):
            return None, None
        return data, f'"{token}"'

    def _expected_order(self, order, body, if_match):
        before, token = self._read_order(order)
        if token != if_match or before["sent_drive_thru"]:
            return None
        if order[3] == "/drive_thru":
            if before.get("status") == "SHIPPED" and before["shipping"]["tracking_no"].strip():
                return dict(before, sent_drive_thru=True)
            return None
        if before.get("status") not in ("PAID", "PACKED"):
            return None
        if order[3] == "/status":
            return dict(before, status="SHIPPED") if before["shipping"]["tracking_no"].strip() else None
        return dict(before, shipping={**before["shipping"], **body["shipping"]})

    def _order_acknowledged(self, order, expected, if_match, response):
        reply = success(response, 200, self.turn.store)
        if reply is None:
            return False
        identity = reply["meta"].get("simulator_order_id", int(order[2]))
        if type(identity) is not int or identity != int(order[2]):
            return False
        if order[3] == "/status":
            valid = reply.get("data") == {}
        elif order[3] == "/drive_thru":
            valid = "data" not in reply
        else:
            valid = type(reply.get("data")) is dict and digest(reply["data"]) == digest(expected)
        if not valid:
            return False
        # Status and Drive Thru replies contain no order identity. Require a
        # fresh matching order with only the requested effect before success.
        observed, token = self._read_order(order)
        return token != if_match and digest(observed) == digest(expected)

    def _inventory_acknowledged(self, method, path, response):
        reply = success(response, 201 if method == "POST" else 200, self.turn.store)
        if reply is None or type(reply.get("data")) is not dict:
            return False
        lot = reply["data"].get("inventory_id")
        return type(lot) is int and lot > 0 and (method == "POST" or path == f"{INVENTORIES}/{lot}")

    def handle(self, method, path, body, peer, expected_store=None, if_match=None, *, body_present=False):
        if peer != "127.0.0.1" or self.market.store_id != self.turn.store:
            return self.result(412)
        if method == "GET":
            return self.market.handle(method, path, body, peer, expected_store, if_match, body_present=body_present)
        if expected_store != self.turn.store or body_present != (body is not None):
            return self.result(403)
        order = ORDER.fullmatch(path)
        action = method, path, body
        if order:
            if not supported_order(order[3], method, body, if_match):
                return self.result(403)
            action += (if_match,)
        elif (if_match is not None or type(body) is not dict
              or not ((method == "POST" and path == INVENTORIES)
                      or (method == "PUT" and re.fullmatch(INVENTORIES + r"/[1-9][0-9]{0,18}", path)))):
            return self.result(403)
        if not self.journal.admit(self.turn, action):
            return self.result(403)
        # A crash before finish leaves 'sending' durable and blocks every grant.
        if order:
            expected = self._expected_order(order, body, if_match)
            if expected is None:
                require(self.journal.finish(self.turn, acknowledged=False))
                return self.result(412)
        response = self.market.handle(method, path, body, peer, expected_store, if_match, body_present=body_present)
        acknowledged = (self._order_acknowledged(order, expected, if_match, response) if order
                        else self._inventory_acknowledged(method, path, response))
        require(self.journal.finish(self.turn, acknowledged=acknowledged))
        return response
