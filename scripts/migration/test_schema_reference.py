"""Fictional catalog observations, independently pinned release and ledger checks."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
from hashlib import sha256
from unittest import TestCase

from observer import guarded
from probe import ACK_MIGRATION, ACK_TABLE, IndividualHistory, read_probe, reviewed_digest
from schema_reference import SchemaReference, build_reference
from snapshot import decode, digest, encode
from source_map import CLIENTS, SOURCES


def observations(sources, version=180007):
    header = dict(server_version=version, read_only=True, isolation="repeatable read")
    return "\n".join(map(encode, [header, *sources.values(), dict(relations=len(sources))]))


def reference_example(sources, reviewed, version=180007):
    """Test-only schema. The PostgreSQL rehearsal uses separate fixed DDL."""
    records = {k: dict(source=k, key=row["key"], definition_sha256=row["definition_sha256"], count=0)
               for k, row in sources.items() if k not in CLIENTS}
    release = {name: choices[0] for name, choices in reviewed.items()}
    response = digest("reference") + "\n" + observations(records, version) + "\nbv_audit_complete"
    data = build_reference(lambda _: response, release=release, reviewed=reviewed)
    return SchemaReference(data, expected_sha256=sha256(data).hexdigest(), release=release, reviewed=reviewed)


class SchemaTests(TestCase):
    def setUp(self):
        self.release = {"sample.sql": digest("current"), ACK_MIGRATION: digest("extension")}
        self.reviewed = {k: [v] for k, v in self.release.items()}
        self.reviewed["sample.sql"].append(digest("historical"))
        self.records = [["sample.sql", True, digest("historical")], [ACK_MIGRATION, True, digest("extension")]]
        self.history = IndividualHistory(self.records, self.reviewed)
        self.sources = {
            k: dict(source=k, key=list(v.key), definition_sha256=digest(["definition", k]), count=0)
            for k, v in SOURCES.items() if k not in CLIENTS and k != "schema_baselines"
        }
        self.sources["pab_scoring_config"]["count"] = 1
        self.observed = deepcopy(self.sources)
        self.observed["schema_migrations"]["count"] = 2
        self.observed["inventory_items"]["count"] = 12
        self.calls = []
        self.options = dict(release=self.release, reviewed=self.reviewed)

    def read(self, query):
        self.calls.append(query)
        return digest("connection") + "\n" + observations(self.sources) + "\nbv_audit_complete"

    def load(self, data, **changes):
        options = dict(self.options, expected_sha256=sha256(data).hexdigest())
        return SchemaReference(data, **(options | changes))

    def test_separate_scope_stable_reference_and_nonempty_snapshot(self):
        data = build_reference(self.read, **self.options)
        self.assertEqual(len(self.calls), 2)
        for query in self.calls:
            self.assertIn("^brickvault_reference_.+", query)
            self.assertNotIn("^brickvault_restore_.+", query)
        self.assertIn(digest("connection"), self.calls[1])
        guarded(self.read)("SELECT 1;")
        self.assertIn("^brickvault_restore_.+", self.calls[-1])
        for marker in (b'"count":', b".sql", b"SELECT", b"connection"):
            self.assertNotIn(marker, data)
        reference = self.load(data)
        self.assertEqual(reference.checksum, sha256(data).hexdigest())
        self.assertEqual(reference.release_sha256, digest(self.release))
        self.assertEqual(reference.reviewed_sha256, self.history.reviewed_sha256)
        with self.assertRaises(FrozenInstanceError):
            reference.server_major = 17
        probe = read_probe(observations(self.observed, 180001), history=self.history)
        self.assertEqual(reference.server_major, 18)
        self.assertEqual(reference.schema_sha256, probe["schema_sha256"])
        reference.check(probe, self.history)
        self.reviewed["sample.sql"].reverse()
        self.sources["pab_scoring_config"]["count"] = 0
        self.sources = dict(reversed(self.sources.items()))
        self.assertEqual(data, build_reference(self.read, **self.options))

    def test_invalid_registers_rejected_before_read(self):
        sha = digest("one")
        for choices in ([sha, sha], [], (), "hidden", {sha: 1}, [True], ["bad"]):
            with self.assertRaises(ValueError):
                reviewed_digest({"one.sql": choices})
        for invalid in ({}, [], {"../one.sql": [sha]}, {None: [sha]}, {"one": [sha]}):
            with self.assertRaises(ValueError):
                reviewed_digest(invalid)
        for choices in ((sha,), {sha}, frozenset({sha})):
            self.assertEqual(reviewed_digest({"one.sql": choices}), reviewed_digest({"one.sql": [sha]}))
        for release in ({}, {"sample.sql": sha}, self.release | {"sample.sql": sha},
                        self.release | {"other.sql": sha}, self.release | {"sample.sql": [sha]}):
            with self.assertRaises(ValueError):
                build_reference(self.read, release=release, reviewed=self.reviewed)
        self.assertFalse(self.calls)

    def test_exclude_customer_rows_baselines_and_populated_ledgers(self):
        for name, count in (("orders", 1), ("schema_migrations", 1), ("pab_scoring_config", 2),
                            ("inventory_items", False)):
            bad = self.sources | {name: dict(self.sources[name], count=count)}
            with self.assertRaises(ValueError):
                read_probe(observations(bad), schema_only=True)
        baseline = dict(source="schema_baselines", key=["baseline_id"], count=0, definition_sha256=digest("base"))
        with self.assertRaises(ValueError):
            read_probe(observations(self.sources | {"schema_baselines": baseline}), schema_only=True)
        with self.assertRaises(ValueError):
            read_probe(observations(self.observed), schema_only=True, history=self.history)

    def test_drift_in_either_observation_or_session_fails(self):
        for original, alternate in ((digest("connection"), digest("other")),
                                    (self.sources["orders"]["definition_sha256"], digest("different")),
                                    ("bv_audit_complete", ""), ("180007", "180008")):
            self.calls.clear()

            def drift(query):
                result = self.read(query)
                return result if len(self.calls) == 1 else result.replace(original, alternate)

            with self.assertRaises(ValueError):
                build_reference(drift, **self.options)
            self.assertEqual(len(self.calls), 2)

    def test_resealed_invalid_references_and_crossed_policy_fail(self):
        data = build_reference(self.read, **self.options)
        with self.assertRaises(ValueError):
            self.load(data, expected_sha256=digest("wrong"))
        with self.assertRaises(ValueError):
            self.load(data, release=self.release | {"sample.sql": digest("historical")})
        with self.assertRaises(ValueError):
            self.load(data, reviewed=self.reviewed | {"sample.sql": [digest("current")]})
        for change in (dict(format="other"), dict(server_major=True), dict(server_major=1),
                       dict(extra="hidden"), dict(definitions=[]), dict(release_sha256=digest("wrong"))):
            with self.assertRaises(ValueError):
                self.load(encode(decode(data) | change).encode())
        for change in (dict(key=["incorrect"]), dict(definition_sha256="bad"), dict(count=1)):
            record = decode(data)
            record["definitions"]["orders"].update(change)
            with self.assertRaises(ValueError):
                self.load(encode(record).encode())
        for name in ("orders", ACK_TABLE):
            record = decode(data)
            record["definitions"].pop(name)
            with self.assertRaises(ValueError):
                self.load(encode(record).encode())
        for raw in (data + b" ", b'{"hidden":1,"hidden":2}', b'{"hidden":', b"\xffhidden"):
            with self.assertRaises(ValueError) as error:
                self.load(raw)
            self.assertNotIn("hidden", str(error.exception))
            self.assertIsNone(error.exception.__context__)

    def test_acknowledgement_extension_required_by_release_and_history(self):
        self.sources.pop(ACK_TABLE)
        with self.assertRaises(ValueError):
            build_reference(self.read, **self.options)
        self.observed.pop(ACK_TABLE)
        with self.assertRaises(ValueError):
            read_probe(observations(self.observed), history=self.history)
        self.reviewed.pop(ACK_MIGRATION)
        self.release.pop(ACK_MIGRATION)
        history = IndividualHistory(self.records[:1], self.reviewed)
        self.observed["schema_migrations"]["count"] = 1
        reference = self.load(build_reference(self.read, **self.options))
        reference.check(read_probe(observations(self.observed), history=history), history)

    def test_recheck_full_definition_and_ledger_policy(self):
        reference = self.load(build_reference(self.read, **self.options))
        probe = read_probe(observations(self.observed), history=self.history)
        for change in (dict(server_version=170007), dict(schema_sha256=digest("other")), dict(extra=1)):
            with self.assertRaises(ValueError):
                reference.check(probe | change, self.history)
        for change in (dict(definition_sha256=digest("altered")), dict(key=["other"]), dict(count=False)):
            bad = deepcopy(probe)
            bad["sources"]["orders"].update(change)
            with self.assertRaises(ValueError):
                reference.check(bad, self.history)
        wider = self.reviewed | {"sample.sql": self.reviewed["sample.sql"] + [digest("unreviewed")]}
        with self.assertRaises(ValueError):
            reference.check(probe, IndividualHistory(self.records, wider))
        self.observed["orders"]["definition_sha256"] = digest("common drift")
        drift = read_probe(observations(self.observed), history=self.history)
        with self.assertRaises(ValueError):
            reference.check(drift, self.history)
