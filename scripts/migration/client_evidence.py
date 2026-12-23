"""Verify restricted workstation copies against an independently retained receipt.

Only in-memory inputs. A profile UUID identifies one workstation, OS profile
and preferences file. Trust the external roster, capture clock and writer
exclusion record only after verifying their provenance outside this reader.
"""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from client_preferences import read_profile
from snapshot import FIELDS, decode, digest, encode, fingerprint, identity
from source_map import CLIENTS
from values import require, stamp, uuid_string


def _fields(record, *names):
    require(isinstance(record, dict) and record.keys() == set(names))


def _profiles(entries, *names):
    require(isinstance(entries, list) and entries)
    result = {}
    for entry in entries:
        _fields(entry, "profile", *names)
        key = uuid_string(entry["profile"])
        require(key not in result)
        result[key] = entry
    return result


def _instant(value):
    return datetime.fromisoformat(stamp(value, aware=True))


def _roster(installation, roster):
    identify = identity(installation)
    result = {}
    for profile, item in _profiles(roster, "backends").items():
        names = item["backends"]
        require(isinstance(names, list) and names)
        require(all(isinstance(name, str) and name.isprintable() and name.strip() == name and name for name in names))
        require(len(set(names)) == len(names))
        result[profile] = {name: identify("client_slot", profile, name) for name in names}
    return result


def _checksum(slots):
    return digest({profile: sorted(mapping.values()) for profile, mapping in slots.items()})


def roster_digest(installation, roster):
    """Pin the reviewed profile and backend register independently of any copies."""
    return _checksum(_roster(installation, roster))


def _extract(roster, receipt, copies):
    _fields(receipt, "installation", "snapshot", "database_sha256", "archive_sha256",
            "captured_at", "finished_at", "writers_excluded", "roster_sha256", "profiles")
    require(receipt["writers_excluded"] is True)
    installation = receipt["installation"]
    uuid_string(receipt["snapshot"])
    for key in ("database_sha256", "archive_sha256", "roster_sha256"):
        fingerprint(receipt[key])
    start, end = map(_instant, (receipt["captured_at"], receipt["finished_at"]))
    require(start <= end)
    slots = _roster(installation, roster)
    require(_checksum(slots) == receipt["roster_sha256"])
    records = _profiles(receipt["profiles"], "before_at", "after_at", "sha256")
    pairs = _profiles(copies, "before", "after")
    require(slots.keys() == records.keys() == pairs.keys())

    coverage = []
    rows = {name: [] for name in CLIENTS}
    for profile in sorted(slots):
        record, pair = records[profile], pairs[profile]
        require(_instant(record["before_at"]) <= start and end <= _instant(record["after_at"]))
        require(_instant(record["before_at"]) < _instant(record["after_at"]))
        fingerprint(record["sha256"])
        for key in ("before", "after"):
            require(type(pair[key]) is bytes and sha256(pair[key]).hexdigest() == record["sha256"])
        mapping = slots[profile]
        parsed = read_profile(pair["before"], installation=installation, profile=profile, backends=list(mapping))
        require(parsed.keys() == mapping.keys())
        occupied = {}
        for backend, slot in mapping.items():
            present = parsed[backend]
            require(present.keys() <= CLIENTS)
            occupied[slot] = {}
            for name in CLIENTS:
                row = present.get(name)
                if name in present:
                    _fields(row, *FIELDS[name])
                    rows[name].append(row)
                occupied[slot][name] = row["journal_id"] if row else None
        coverage.append(dict(record, slots=occupied))

    # observed_at summarizes the last completed check. Preserve all original
    # instants, including profiles where neither slot held a command.
    latest = max((r["after_at"] for r in coverage), key=_instant)
    sources = {}
    for name, items in rows.items():
        ordered = sorted(items, key=lambda row: row["journal_id"])
        require(len({uuid_string(r["journal_id"]) for r in ordered}) == len(items))
        sources[name] = dict(key=["journal_id"], observed_at=latest, rows=ordered, checksum=digest(ordered),
                             count=len(ordered), definition_sha256=digest(["client-v1", name, FIELDS[name]]))
    return dict(receipt, profiles=coverage, counts={k: len(v) for k, v in rows.items()},
                replay_allowed=False, opening_allowed=False, publish_allowed=False, promotion_allowed=False), sources


@dataclass(frozen=True, init=False, repr=False)
class ClientEvidence:
    """Keep immutable, minimized evidence. Never retain the original files or backend names."""

    _coverage: str
    _sources: str

    def __init__(self, *, roster, receipt, copies):
        try:
            coverage, sources = _extract(roster, receipt, copies)
            object.__setattr__(self, "_coverage", encode(coverage))
            object.__setattr__(self, "_sources", encode(sources))
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            pass
        else:
            return
        raise ValueError("invalid workstation evidence")

    def projection(self, header):
        coverage = decode(self._coverage)
        for key in ("installation", "snapshot", "database_sha256", "archive_sha256", "captured_at"):
            require(header[key] == coverage[key])
        return coverage, decode(self._sources)

    def verify(self, bundle):
        coverage, sources = self.projection(bundle)
        require(bundle["client_sha256"] == digest(coverage))
        require(all(encode(bundle["sources"].get(k)) == encode(v) for k, v in sources.items()))
        return coverage
