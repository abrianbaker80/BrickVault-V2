"""Resolve reviewed pre-reload shipments without assigning physical custody."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from snapshot import decode, digest, encode, fingerprint
from values import integer, require, stamp


@dataclass(frozen=True, kw_only=True)
class ShipmentReview:
    """Canonical evidence bytes plus the digest from an independent review."""

    data: bytes
    expected_sha256: str

    def read(self, installation):
        fingerprint(self.expected_sha256)
        require(type(self.data) is bytes and sha256(self.data).hexdigest() == self.expected_sha256)
        review = decode(self.data)
        require(encode(review).encode() == self.data and isinstance(review, dict))
        require(review.keys() == {"format", "installation", "archive_sha256", "audit_sha256",
                                  "reloaded_at", "entries"})
        require(review["format"] == "shipment-links-1" and review["installation"] == installation)
        fingerprint(review["archive_sha256"])
        fingerprint(review["audit_sha256"])
        stamp(review["reloaded_at"])
        require(isinstance(review["entries"], list) and review["entries"])
        return review


def _identity(row):
    return {k: row[k] for k in ("inventory_id", "bl_inventory_id", "item_type",
                                "item_no", "color_id", "condition")}


def resolve(review, installation, tables, custody, catalog, identify):
    """Run only after reconciling the unchanged source keys and amounts."""
    require(type(review) is ShipmentReview)
    proof = review.read(installation)
    reload_time = datetime.fromisoformat(proof["reloaded_at"])
    orders = {r["order_id"]: r for r in tables["orders"]}
    order_refs = Counter(r["bl_order_id"] for r in orders.values())
    lines = {r["order_item_id"]: r for r in tables["order_items"]}
    line_refs = Counter((r["order_id"], r["bl_order_item_id"]) for r in lines.values())
    listings = Counter((r["order_id"], r["bl_inventory_id"]) for r in lines.values())
    claims = {r["order_item_id"] for stream in ("order_item_allocations", "order_item_shortages")
              for r in tables[stream]}
    lots = {r["inventory_id"]: r for r in tables["inventory_items"]}
    bindings = defaultdict(list)
    for lot in lots.values():
        bindings[lot["bl_inventory_id"]].append(lot)
    catalog_issues = {r["source"] for r in catalog["exceptions"]}
    staged = {r["source"]: r for r in custody["lines"]}
    parents = {r["source"]: r for r in custody["orders"]}
    pending = {}
    archived_lots, archived_bindings = {}, {}

    for entry in proof["entries"]:
        require(isinstance(entry, dict) and entry.keys() == {
            "order_item_id", "order_sha256", "line_sha256", "original", "replacement", "destination_id"})
        key = integer(entry["order_item_id"])
        require(key in lines and key not in pending and key not in claims)
        raw = lines[key]
        line = staged[identify("order_items", key)]
        order_id = raw["order_id"]
        require(order_id in orders and parents[line["order"]]["disposition"] == "shipment_history")
        order = orders[order_id]
        require(entry["order_sha256"] == digest(order) and entry["line_sha256"] == digest(raw))
        require(order_refs[order["bl_order_id"]] == listings[order_id, raw["bl_inventory_id"]] == 1)
        if line["remote"] is not None:
            require(line_refs[order_id, raw["bl_order_item_id"]] == 1)
        ordered, packed, shipped = (datetime.fromisoformat(stamp(order[k]))
                                    for k in ("date_ordered", "packed_at", "shipped_at"))
        require(ordered <= packed <= shipped < reload_time)
        require(line["reserved"] == 0 and line["picked"] == line["packed"] == line["quantity"])

        original = _identity(raw)
        require(encode(entry["original"]) == encode(original))
        require(raw["item_type"] == "PART" and raw["condition"] in ("N", "U") and raw["item_no"])
        integer(raw["color_id"], 0)
        remote = integer(raw["bl_inventory_id"])
        local = integer(raw["inventory_id"])
        # Several orders may share a listing, but one archived key cannot
        # identify two different listings or two different parts.
        require(archived_lots.setdefault(local, original) == original)
        require(archived_bindings.setdefault(remote, local) == local)
        replacement = lots.get(local)
        require(replacement and encode(entry["replacement"]) == encode(_identity(replacement)))
        require(replacement["date_added"] == proof["reloaded_at"] and replacement["item_no"] != raw["item_no"])
        other = integer(replacement["bl_inventory_id"])
        require(other != remote and len(bindings[other]) == 1)

        destination = entry["destination_id"]
        if destination is None:
            require(not bindings[remote])
            target = None
        else:
            target = identify("inventory_items", integer(destination))
            require(len(bindings[remote]) == 1 and target not in catalog_issues)
            candidate, = bindings[remote]
            require(candidate["date_added"] == proof["reloaded_at"])
            require(_identity(candidate) == dict(original, inventory_id=destination))

        link = dict(reported_lot=line["lot"], resolution="history_only" if target is None else "matched",
                    archive_sha256=proof["archive_sha256"], audit_sha256=proof["audit_sha256"],
                    review_sha256=review.expected_sha256, entry_sha256=digest(entry))
        pending[key] = (line, target, link)

    # Apply atomically only after all reviewed entries still match.
    for line, target, link in pending.values():
        line.update(lot=target, shipment_link=link)
