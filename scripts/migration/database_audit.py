"""Aggregate evidence from one trusted, immutable, isolated V1 restore.

The caller verifies the archive, manifest and restore provenance out of band,
excludes writers, and provides a fresh, private psql -XqAtw session per call.
The connection checks detect mistakes. They cannot authenticate an untrusted
server, establish archive provenance, or guarantee isolation between sessions.
No opening bundle or approval is produced.
"""

from collections import Counter

from isolated import observe
from snapshot import FIELDS, digest
from source_map import CLIENTS


def _placements(sources):
    # Equal grand totals can hide a shortage in one lot and excess in another.
    placed = Counter()
    for row in sources["inventory_locations"]["rows"]:
        placed[row["inventory_id"]] += row["quantity"]
    short = excess = 0
    for lot in sources["inventory_items"]["rows"]:
        gap = lot["quantity"] - placed.pop(lot["inventory_id"], 0)
        short += max(0, gap)
        excess += max(0, -gap)
    return dict(unplaced_units=short, excess_units=excess, orphan_lots=len(placed))


def audit(read, *, manifest, reviewed):
    """Return database-only evidence. Never substitute empty client journals."""
    db = observe(read, manifest=manifest, reviewed=reviewed)
    projected = {k: v["checksum"] for k, v in db.sources.items() if k in FIELDS}
    counts = {k: v["count"] for k, v in db.sources.items()}
    controls = db.controls
    return dict(mode="database_only", opening_allowed=False, promotion_allowed=False, publish_allowed=False,
                schema_approved=False, missing_journals=sorted(CLIENTS),
                database_sha256=manifest["sha256"], captured_at=manifest["snapshot_started_at"],
                migration_sha256=db.history.checksum,
                schema_sha256=db.schema_sha256,
                archive_inventory_sha256=digest(db.archive_roots),
                counts=counts, projected_sha256=projected, placements=_placements(db.sources),
                money_sha256=digest(controls["money"]), stock=controls["stock"], custody=controls["custody"])
