"""Fictional copies and receipts for the two journal families. No application access."""

from datetime import datetime, timedelta
from hashlib import sha256

from client_evidence import roster_digest
from examples import uid
from snapshot import encode

INVENTORY = "flutter.inventory-mutation.pending.v1.aHR0cHM6Ly9leGFtcGxlLmludmFsaWQvdjE="
WORKBENCH = "flutter.workbench.pending.v1.aHR0cHM6Ly9leGFtcGxlLmludmFsaWQvdjE="


def client_example(header, *, interrupted=False):
    start = datetime.fromisoformat(header["captured_at"])

    def at(seconds):
        return (start + timedelta(seconds=seconds)).isoformat()

    url = "https://example.invalid/v1"
    roster = [dict(profile=uid(200), backends=[url, "https://example.invalid/alias"]),
              dict(profile=uid(201), backends=[url])]
    preferences = {"flutter.note": "private-example", "flutter.size": 0.5}
    if interrupted:
        preferences[INVENTORY] = encode(dict(request_id=uid(1), method="POST", body={"price": 1.25},
                                             path=url + "/api/inventory/items", receipt_protocol_version=1))
        preferences[WORKBENCH] = encode(dict(request_id=uid(4), operation="update", inventory_ids=[11],
                                             parameters={}, requested_by="fictional-operator"))
    copies, profiles = [], []
    for n, data in enumerate((preferences, {})):
        raw = encode(data).encode()
        profile = roster[n]["profile"]
        copies.append(dict(profile=profile, before=raw, after=raw))
        profiles.append(dict(profile=profile, before_at=at(-10 - n), after_at=at(20 + n),
                             sha256=sha256(raw).hexdigest()))
    binding = {k: header[k] for k in ("installation", "snapshot", "database_sha256", "archive_sha256", "captured_at")}
    receipt = dict(**binding, writers_excluded=True, finished_at=at(15), profiles=profiles,
                   roster_sha256=roster_digest(header["installation"], roster))
    return dict(roster=roster, receipt=receipt, copies=copies)
