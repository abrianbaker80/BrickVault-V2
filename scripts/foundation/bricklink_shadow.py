"""Compare scoped V1 reference rows with a one-time, GET-only BrickLink observation."""

import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
from http.client import HTTPException, HTTPSConnection
import base64
import json
import os
import re
from pathlib import Path
import secrets
import time
from urllib.parse import quote, urlencode


HOST = "api.bricklink.com"
PREFIX = "/api/store/v1/"
INVENTORY = {"available": "Y", "stockroomA": "S", "stockroomB": "B", "stockroomC": "C",
             "unavailable": "N", "reserved": "R"}
ORDERS = {"unfiled": "false", "filed": "true"}
KEY_NAMES = ("consumerKey", "consumerSecret", "token", "tokenSecret")
MAX_BYTES = 32 * 1024 * 1024


def now():
    return datetime.now(timezone.utc)


def instant(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("An offset-aware observation time is required.")
    return stamp


def esc(value):
    return quote(str(value), safe="~-._")


def client_fingerprint(keys):
    identity = json.dumps([keys["consumerKey"], keys["token"]], ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(identity.encode("ascii")).hexdigest()


def authorization(path, params, keys, nonce, timestamp):
    oauth = {"oauth_consumer_key": keys["consumerKey"], "oauth_nonce": nonce, "oauth_signature_method": "HMAC-SHA1",
             "oauth_timestamp": str(timestamp), "oauth_token": keys["token"], "oauth_version": "1.0"}
    parameters = "&".join(f"{k}={v}" for k, v in sorted((esc(k), esc(v)) for k, v in (oauth | params).items()))
    message = "&".join(("GET", esc("https://" + HOST + PREFIX + path), esc(parameters)))
    secret = esc(keys["consumerSecret"]) + "&" + esc(keys["tokenSecret"])
    oauth["oauth_signature"] = base64.b64encode(hmac.digest(secret.encode(), message.encode(), hashlib.sha1)).decode()
    return "OAuth " + ", ".join(f'{k}="{esc(v)}"' for k, v in sorted(oauth.items()))


def live_reader(keys):
    def read(path, params):
        header = authorization(path, params, keys, secrets.token_hex(16), int(time.time()))
        connection = HTTPSConnection(HOST, timeout=20)
        try:
            target = PREFIX + path + ("?" + urlencode(params) if params else "")
            connection.request("GET", target, headers={"Authorization": header, "Accept": "application/json"})
            reply = connection.getresponse()
            if reply.status != 200:
                raise ValueError(f"HTTP {reply.status}")
            if reply.headers.get_content_type() != "application/json":
                raise ValueError("Unexpected response type")
            data = reply.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Collection exceeds the bounded response size")
            return json.loads(data, parse_float=Decimal)
        finally:
            connection.close()
    return read


def ident(value):
    if type(value) is not int or value <= 0 or value > 9223372036854775807:
        raise ValueError("Invalid provider identity")
    return value


def rows(scope, source):
    """Keep only the seller inventory facts and received-order statuses being compared."""
    if not isinstance(source, list):
        raise ValueError("Incomplete collection")
    result = {}
    for row in source:
        if not isinstance(row, dict):
            raise ValueError("Invalid row")
        if scope in INVENTORY:
            key = ident(row["inventory_id"])
            quantity = row["quantity"]
            if type(quantity) is not int or quantity < 0:
                raise ValueError("Invalid inventory quantity")
            # Absent optional fields have unknown values. Never equate an unknown price with zero.
            price = row.get("unit_price")
            if price is not None:
                if isinstance(price, bool) or not isinstance(price, (int, str, Decimal)):
                    raise ValueError("Invalid price")
                price = Decimal(price)
                if not price.is_finite() or price < 0:
                    raise ValueError("Invalid price")
            facts = {"quantity": quantity, "unit_price": price, "description": row.get("description")}
            if facts["description"] is not None and not isinstance(facts["description"], str):
                raise ValueError("Invalid listing description")
        else:
            key = ident(row["order_id"])
            status = row["status"]
            if not isinstance(status, str) or not status.strip():
                raise ValueError("Invalid order status")
            facts = {"status": status}
        if key in result:
            raise ValueError("Duplicate identity in one collection")
        result[key] = facts
    return result


def reference(snapshot):
    if snapshot.get("format") != 1 or set(snapshot["scopes"]) != INVENTORY.keys() | ORDERS.keys():
        raise ValueError("Expected a version-one V1 reference with all eight named scopes.")
    captured = instant(snapshot["observedAt"])
    if captured > now():
        raise ValueError("Reference observation is in the future.")
    # Null means V1 could not establish coverage of this scope.
    return {name: None if data is None else rows(name, data) for name, data in snapshot["scopes"].items()}


def compare(expected, seen):
    if expected is None:
        return {"state": "reference-coverage-unknown", "observedRows": len(seen)}
    unmatched = []
    unknown = []
    for key in sorted(expected.keys() & seen.keys()):
        fields = []
        missing = []
        for name, value in expected[key].items():
            observed = seen[key][name]
            if value is None or observed is None:
                missing.append(name)
            elif value != observed:
                fields.append(name)
        if fields:
            unmatched.append({"id": key, "fields": fields})
        if missing:
            unknown.append({"id": key, "fields": missing})
    local_only = sorted(expected.keys() - seen.keys())
    remote_only = sorted(seen.keys() - expected.keys())
    state = "different" if unmatched or local_only or remote_only else ("unknown-fields" if unknown else "matched")
    return {"state": state, "observedRows": len(seen), "v1Rows": len(expected), "onlyInV1": local_only,
            "onlyOnBrickLink": remote_only, "changed": unmatched, "unknownFields": unknown}


def observe(fetch, baseline, save, expires, inventory_reference=None):
    routes = [(name, "inventories", {"status": code}) for name, code in INVENTORY.items()]
    routes.extend((name, "orders", {"direction": "in", "filed": filed}) for name, filed in ORDERS.items())
    coverage = {}
    combined = {}
    overlapping = set()
    for name, endpoint, params in routes:
        if now() >= expires:
            save({"scope": name, "state": "allowance-expired"})
            return False
        save({"scope": name, "state": "attempted", "at": now().isoformat()})
        try:
            envelope = fetch(endpoint, params)
            if not isinstance(envelope, dict) or envelope["meta"]["code"] != 200:
                raise ValueError("Invalid response metadata")
            observed = rows(name, envelope["data"])
            result = compare(baseline[name], observed)
        except (OSError, HTTPException, ValueError, InvalidOperation, TypeError, KeyError, EOFError, OverflowError) as error:
            reason = type(error).__name__
            if type(error) is ValueError and (str(error) in {"Unexpected response type", "Collection exceeds the bounded response size",
                    "Invalid response metadata", "Incomplete collection", "Invalid row", "Invalid inventory quantity",
                    "Invalid price", "Invalid listing description", "Duplicate identity in one collection", "Invalid order status"} or
                    re.fullmatch(r"HTTP [1-5][0-9]{2}", str(error))):
                reason = str(error)
            save({"scope": name, "state": "incomplete", "reason": reason, "at": now().isoformat()})
            return False
        if name in INVENTORY and inventory_reference is not None:
            overlapping.update(combined.keys() & observed.keys())
            combined.update(observed)
        coverage[name] = result["state"]
        save({"scope": name, "at": now().isoformat(), **result})
    if inventory_reference is not None:
        comparison = ({"state": "scope-overlap", "overlappingIds": sorted(overlapping)} if overlapping else
                      compare(inventory_reference, combined))
        save({"scope": "all-inventory", "at": now().isoformat(), **comparison})
    save({"state": "observed", "scopeResults": coverage, "at": now().isoformat()})
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=Path, help="Private V1 reference with an allocated call window")
    parser.add_argument("--credentials", required=True, type=Path, help="Private registered client JSON")
    parser.add_argument("--report", required=True, type=Path, help="New private JSONL receipt")
    args = parser.parse_args()
    snapshot = json.loads(args.reference.read_bytes(), parse_float=Decimal)
    baseline = reference(snapshot)
    unscoped = snapshot.get("unscopedInventory")
    inventory_reference = None if unscoped is None else rows("available", unscoped)
    expires = instant(snapshot["allowance"]["expiresAt"])
    if (type(snapshot["allowance"]["calls"]) is not int or snapshot["allowance"]["calls"] < len(baseline)
            or not instant(snapshot["allowance"]["startsAt"]) <= now() < expires):
        parser.error("Eight shared-budget calls must already be allocated for the current window.")
    keys = json.loads(args.credentials.read_bytes())
    if not isinstance(keys, dict) or any(not isinstance(keys.get(k), str) or not keys[k].strip() for k in KEY_NAMES):
        parser.error("Missing registered client credentials.")
    if snapshot.get("clientFingerprint") != client_fingerprint(keys):
        parser.error("The credential file does not match the client identified by the V1 reference.")
    # Reserving the reference before the first GET makes an interrupted run non-replayable with the same input.
    marker = args.reference.with_name(args.reference.name + ".used")
    with private_output(args.report) as stream:
        def save(record):
            stream.write(json.dumps(record) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        with private_output(marker) as used:
            used.write("allocated\n")
            used.flush()
            os.fsync(used.fileno())
        save({"source": "BrickLink Store API", "v1ObservedAt": snapshot["observedAt"], "startedAt": now().isoformat()})
        if not observe(live_reader(keys), baseline, save, expires, inventory_reference):
            raise SystemExit("Incomplete shadow. Review the private receipt before allocating another run.")
    print("Shadow observations recorded. Review coverage and differences in the private receipt.")


def private_output(path):
    return open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600))


if __name__ == "__main__":
    main()
