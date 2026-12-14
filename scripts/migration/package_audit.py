"""Compare verified archive metadata with an independent release inventory."""

import re

from snapshot import fingerprint
from values import require


def _check_file(name, checksum):
    require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.sql", name))
    fingerprint(checksum)


def assess_package(*, archive_root, configured_root, service_directory, packaged, reviewed):
    """Report source directory and migration coverage only.

    Supply the effective service directory and every verified SQL member before
    deduplication. Both inventories use the current UTF-8/LF file digests.
    Historical ledger variants cannot establish package integrity.
    """
    for path in (archive_root, configured_root, service_directory):
        require(isinstance(path, str) and path.startswith("/"))
        for part in path[1:].split("/"):
            require(part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.+-]+", part))

    require(isinstance(reviewed, dict) and reviewed and isinstance(packaged, list))
    for name, checksum in reviewed.items():
        _check_file(name, checksum)
    found = {}
    for entry in packaged:
        require(isinstance(entry, (list, tuple)) and len(entry) == 2)
        name, checksum = entry
        _check_file(name, checksum)
        require(name not in found)
        found[name] = checksum

    missing = len(reviewed.keys() - found.keys())
    additional = len(found.keys() - reviewed.keys())
    changed = sum(found[k] != reviewed[k] for k in found.keys() & reviewed.keys())
    issues = []
    if configured_root != archive_root:
        issues.append("configured_root_mismatch")
    if service_directory != archive_root + "/backend":
        issues.append("service_directory_mismatch")
    if missing:
        issues.append("missing_migrations")
    if additional:
        issues.append("additional_migrations")
    if changed:
        issues.append("changed_migrations")
    return dict(issues=issues, missing=missing, additional=additional, changed=changed,
                opening_allowed=False, promotion_allowed=False, publish_allowed=False)
