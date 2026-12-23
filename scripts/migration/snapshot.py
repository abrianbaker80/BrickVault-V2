"""Offline interchange for examples and separately verified restricted restores."""

from hashlib import sha256
import json
import re
from uuid import UUID, uuid5

import catalog
import effects
import history as price_history
import pending
import orders
import stock
from controls import check_controls
from source_map import CLIENTS, OPTIONAL, SOURCES
from values import integer, require, stamp, uuid_string

FORMAT = "brickvault-fictional-v1"
IMPORTER = "m8-offline-3"
LEGACY_RESTORED = "brickvault-isolated-individual-history-v3"
RESTORED = "brickvault-isolated-individual-history-v4"
FIELDS = {**catalog.FIELDS, **stock.FIELDS, **orders.FIELDS, **effects.FIELDS,
          **price_history.FIELDS, **pending.FIELDS}
UUID_KEYS = {
    "inventory_repricing_jobs", "pending_minifigures", "inventory_mutation_requests", "inventory_workbench_operations",
    "inventory_sync_acknowledgements", "client_inventory", "client_workbench",
}


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(encode(value).encode("utf-8")).hexdigest()


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _invalid_number(_):
    raise ValueError("expected integers or decimal strings")


def decode(raw):
    return json.loads(raw, object_pairs_hook=_unique, parse_float=_invalid_number, parse_constant=_invalid_number)


def fingerprint(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))


def _keys(obj, keys):
    require(isinstance(obj, dict) and obj.keys() == set(keys))


def identity(installation):
    namespace = UUID(uuid_string(installation))

    def identify(name, *keys):
        return str(uuid5(namespace, encode([name, *keys])))

    return identify


def _project(name, entry, identify, crosswalk):
    fields, key = FIELDS[name], SOURCES[name].key[0]
    rows = entry["rows"]
    require(isinstance(rows, list) and len(rows) == entry["count"])
    index = {}
    for row in rows:
        _keys(row, fields)
        value = row[key]
        if name in UUID_KEYS:
            uuid_string(value)
        else:
            integer(value, 0 if name == "colors" else 1)
        require(value not in index)
        index[value] = row
    ordered = [index[value] for value in sorted(index)]
    require(digest(ordered) == entry["checksum"])
    for row in ordered:
        crosswalk.append(dict(stream=name, key=row[key], source=identify(name, row[key])))
    return ordered


def _probe_evidence(probe_data, probe):
    return dict(schema_sha256=probe["schema_sha256"], server_version=probe["server_version"],
                sha256=sha256(probe_data).hexdigest())


def stage(bundle, *, history=None, clients=None, reference=None, probe_data=None, shipment_review=None):
    keys = {"format", "installation", "snapshot", "captured_at", "database_sha256",
            "migration_sha256", "archive_sha256", "schema_sha256", "sources", "controls"}
    require((history is None) == (clients is None))
    require((history is None) == (reference is None) == (probe_data is None))
    require(isinstance(bundle, dict))
    if history is not None:
        keys.update(("client_sha256", "reference_sha256", "probe_sha256"))
        if bundle.get("format") == RESTORED:
            keys.add("archive_roots")
    _keys(bundle, keys)
    require(bundle["format"] in ((FORMAT,) if history is None else (RESTORED, LEGACY_RESTORED)))
    identify = identity(bundle["installation"])
    uuid_string(bundle["snapshot"])
    stamp(bundle["captured_at"], aware=True)
    for field in ("database_sha256", "migration_sha256", "archive_sha256", "schema_sha256"):
        fingerprint(bundle[field])
    sources = bundle["sources"]
    optional = set(OPTIONAL)
    require(isinstance(sources, dict))
    if history is not None:
        from client_evidence import ClientEvidence
        from probe import IndividualHistory, read_probe, verify_probe
        from schema_reference import SchemaReference
        require(isinstance(reference, SchemaReference) and reference.checksum == bundle["reference_sha256"])
        require(type(probe_data) is bytes and sha256(probe_data).hexdigest() == bundle["probe_sha256"])
        probe = read_probe(probe_data, history=history)
        reference.check(probe, history)
        verify_probe(bundle, probe, reference.schema_sha256)
        if bundle["format"] == RESTORED:
            roots = bundle["archive_roots"]
            _keys(roots, probe["sources"])
            for name, root in roots.items():
                fingerprint(root)
                if name not in FIELDS and name != "schema_migrations":
                    expected = digest(["archive-member-v1", bundle["database_sha256"], root])
                    require(sources[name].get("checksum") == expected)
        require(isinstance(clients, ClientEvidence))
        coverage = clients.verify(bundle)
        require(isinstance(history, IndividualHistory) and "schema_baselines" not in sources)
        ledger = sources.get("schema_migrations", {})
        require(history.count == ledger.get("count"))
        require(history.checksum == bundle["migration_sha256"] == ledger.get("checksum"))
        optional.add("schema_baselines")
    require(SOURCES.keys() - optional <= sources.keys() <= SOURCES.keys())
    require(FIELDS.keys() == {name for name, spec in SOURCES.items() if spec.disposition == "stage"})

    tables, manifest, crosswalk, exceptions = {}, {}, [], []
    for name in sorted(sources):
        spec, entry = SOURCES[name], sources[name]
        required = ["key", "definition_sha256", "count", "checksum"]
        if name in CLIENTS and history is not None:
            required.append("observed_at")
            stamp(entry.get("observed_at"), aware=True)
        _keys(entry, required + (["rows"] if name in FIELDS else []))
        require(entry["key"] == list(spec.key))
        integer(entry["count"], 0)
        fingerprint(entry["definition_sha256"])
        if name in CLIENTS:
            require(entry["definition_sha256"] == digest(["fiction" if history is None else "client-v1", name, FIELDS[name]]))
        fingerprint(entry["checksum"])
        manifest[name] = {field: entry[field] for field in required}
        manifest[name].update(disposition=spec.disposition, reason=spec.reason)
        if name in FIELDS:
            tables[name] = _project(name, entry, identify, crosswalk)
        elif spec.disposition == "decision" and entry["count"]:
            exceptions.append(dict(source=identify("source", name), reason="requires_mapping", stream=name))
    require(digest({k: v["definition_sha256"] for k, v in manifest.items()}) == bundle["schema_sha256"])

    catalog_rows = catalog.stage_catalog(tables, identify)
    balances = stock.stage_stock(tables, identify)
    custody = orders.stage_orders(tables, identify, balances)
    operations = effects.stage_effects(tables, identify)
    pricing = price_history.stage_history(tables, identify)
    prior_work = pending.stage_pending(tables, identify)
    controls = check_controls(tables, balances, custody, operations, catalog_rows, crosswalk,
                              pricing, prior_work, identify)
    # A projection must not alter the source used for independent checks.
    for name, rows in tables.items():
        require(digest(rows) == manifest[name]["checksum"])
    require(encode(controls) == encode(bundle["controls"]))
    if shipment_review is not None:
        from shipment_links import resolve
        resolve(shipment_review, bundle["installation"], tables, custody, catalog_rows, identify)
    targets = {r["source"] for r in crosswalk if r["stream"] in ("inventory_items", "orders")}
    bindings = {r["source"]: r["bl_inventory_id"] for r in balances["lots"]}
    for row in operations["rows"]:
        if "target" in row and row["target"] not in targets:
            exceptions.append(dict(source=row["source"], reason="missing_effect_target"))
        elif "attempt_remote_lot" in row and bindings.get(row.get("target")) != row["attempt_remote_lot"]:
            exceptions.append(dict(source=row["source"], reason="verify_historical_binding"))
    for group in (catalog_rows, balances, custody, operations, pricing, prior_work):
        exceptions.extend(group.pop("exceptions"))
    logical = dict(crosswalk=crosswalk, catalog=catalog_rows["rows"], stock=balances,
                   custody=custody, effects=operations, controls=controls, pricing=pricing, prior_work=prior_work,
                   exceptions=sorted(exceptions, key=encode))
    evidence = {k: v for k, v in bundle.items() if k not in ("sources", "controls")}
    if bundle["format"] == RESTORED:
        # Keep the per-table roots in the restricted capture. The ledger
        # retains the overall digest and database-bound member references.
        evidence["archive_inventory_sha256"] = digest(evidence.pop("archive_roots"))
    evidence.update(importer=IMPORTER, manifest=manifest, absent=sorted(optional - sources.keys()))
    if shipment_review is not None:
        evidence["shipment_review_sha256"] = shipment_review.expected_sha256
    if history is not None:
        evidence["workstations"] = coverage
        evidence["schema_reference"] = dict(release_sha256=reference.release_sha256,
                                            reviewed_sha256=reference.reviewed_sha256,
                                            server_major=reference.server_major)
    report = dict(mode="offline_only", publish_allowed=False, promotion_allowed=False,
                  evidence=evidence, logical=logical, logical_sha256=digest(logical))
    if history is not None:
        report["probe"] = _probe_evidence(probe_data, probe)
    return report


def rehearse(data, *, probe_data=None, approved_schema=None, history=None, clients=None, capture_sha256=None,
             reference=None, shipment_review=None):
    """Run two fresh parses and translations, including evidence and every exception."""
    require(type(data) is bytes)
    input_sha256 = sha256(data).hexdigest()
    options = dict(history=history, clients=clients, reference=reference, shipment_review=shipment_review)
    if history is not None:
        require(approved_schema is None)
        fingerprint(capture_sha256)
        require(input_sha256 == capture_sha256 and probe_data is not None)
        options["probe_data"] = probe_data
    else:
        require(capture_sha256 is None)
    bundle = decode(data)
    first = stage(bundle, **options)
    if probe_data is None:
        require(approved_schema is None)
        for name, entry in bundle["sources"].items():
            require(entry["definition_sha256"] == digest(["fiction", name, FIELDS.get(name)]))
    elif history is None:
        from probe import read_probe, verify_probe
        probe = read_probe(probe_data, history=history)
        verify_probe(bundle, probe, approved_schema)
    second = stage(decode(data), **options)
    require(encode(first) == encode(second))
    if history is None and probe_data is not None:
        first["probe"] = _probe_evidence(probe_data, probe)
    first["input_sha256"] = input_sha256
    first["identical_runs"] = 2
    return first
