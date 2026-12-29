"""No listeners or databases. Use fictional records for all three retained inputs."""

from hashlib import sha256
from unittest import TestCase

from examples import delta_example, example
from qualification import _bytes
from qualification_review import review_rehearsals
from rehearsal_timing import timed_rehearsal
from snapshot import decode, digest, encode
from test_case_decisions import NOW, RECHECK, RELEASE, evaluate, register, reviewed
from test_recovery_rehearsal import handover, returns
from test_rehearsal_timing import receipt, switch


CANDIDATE = "bc" * 20
TREE = "de" * 20
BUILD = digest("installed")
IDENTITY = dict(release=CANDIDATE, tree=TREE, build_sha256=BUILD)


def pin(data):
    return sha256(data).hexdigest()


def paired():
    book = register(example(), delta_example(wrong_bin=True))
    decisions = evaluate(book, [reviewed(book)])
    controls = dict(outstanding_positions=2, counted_units=1)
    sides = ("earlier", "later")
    records = dict(
        register=book, physical=dict(controls=controls), decisions=decisions,
        comparison={}, observations=[], worksheet=[],
        reconciliation={s: dict(order_dispositions={"completed": 1}) for s in sides},
        operations={s: [dict(disposition="fenced")] for s in sides},
        ledgers={s: dict(plan_sha256=p, position_custody=dict(recorded_units=3))
                 for s, p in zip(sides, book["scope"]["plans"], strict=True)},
    )
    summary = dict(mode="paired_migration_rehearsal", release=RELEASE, as_of=NOW, scope=book["scope"],
                   archive_tables_checked=None, outcome="hold", outstanding_evidence=["writer_exclusion"],
                   opening_allowed=False, posting_allowed=False, replay_allowed=False, publish_allowed=False,
                   promotion_allowed=False, cutover_allowed=False, decision_counts=decisions["counts"],
                   physical_controls=controls, case_count=len(book["cases"]),
                   artifact_sha256={key: pin(_bytes(value)) for key, value in records.items()})
    return dict(summary=summary, evidence_sha256=digest(summary), timings={"total_ms": 1}, **records)


class ReviewTests(TestCase):
    def setUp(self):
        self.packet = paired()
        restore = {k: v for k, v in receipt().items() if k not in ("release", "tree")}
        self.timed = encode(timed_rehearsal(switch(), restore, **IDENTITY)).encode()
        self.sim = dict(release=CANDIDATE, scope="fictional", outcome="hold", publish_allowed=False,
                        promotion_allowed=False, returns=returns(), handover=handover())
        self.options = dict(**IDENTITY, as_of=NOW, evidence_sha256=self.packet["evidence_sha256"],
                            packet_sha256=pin(_bytes(self.packet)), timed_sha256=pin(self.timed),
                            recovery_sha256=pin(_bytes(self.sim)))

    def review(self, **updates):
        return review_rehearsals(_bytes(self.packet), self.timed, _bytes(self.sim), **{**self.options, **updates})

    def test_readback_preserves_original_scope_and_expiry(self):
        initial = self.review()
        current = self.review(as_of=RECHECK)
        self.assertEqual(initial["opening"]["decisions"]["resolved"], 1)
        self.assertEqual(current["opening"]["decisions"]["expired"], 1)
        self.assertEqual(current["opening"]["expired"], [self.packet["register"]["cases"][0]["case_id"]])
        self.assertFalse(current["opening"]["same_release"])
        self.assertEqual(current["opening"]["release"], RELEASE)
        self.assertEqual(current["candidate"], IDENTITY)
        self.assertEqual(current["opening"]["captures"]["later"]["fenced"], 1)
        self.assertEqual(current["opening"]["physical"]["outstanding_positions"], 2)
        self.assertEqual(current["outstanding_evidence"], ["writer_exclusion"])
        sim = current["simulated"]
        self.assertEqual((sim["mixed_requests_pending"], sim["unresolved_sends"], sim["notices"]), (0, 1, 1))
        self.assertEqual(sim["returns"]["catch_up"]["shipped"], 0)
        self.assertEqual(sim["returns"]["preserve"]["shipped"], 2)
        self.assertEqual([sim[k]["status"] for k in ("switch", "recovery")], ["within_target"] * 2)
        self.assertEqual(current["operational_result"], "unmeasured")
        self.assertEqual(current["outcome"], "hold")
        self.assertFalse(any(v for k, v in current.items() if k.endswith("_allowed")))
        self.assertEqual(current, decode(encode(current)))

    def test_full_packet_pin_includes_the_original_timings(self):
        for k in ("timed_sha256", "recovery_sha256", "evidence_sha256", "build_sha256", "tree", "release"):
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.review(**{k: "ef" * (20 if k in ("tree", "release") else 32)})
        with self.assertRaises(ValueError):
            self.review(as_of="2026-01-01T00:00:00Z")
        self.packet["timings"]["total_ms"] += 1
        with self.assertRaises(ValueError):
            self.review()

    def test_decisions_are_replayed_even_with_recomputed_packet_pins(self):
        self.packet["decisions"]["cases"][0]["history"][0]["owner_acknowledged"] = False
        summary = self.packet["summary"]
        summary["artifact_sha256"]["decisions"] = pin(_bytes(self.packet["decisions"]))
        self.packet["evidence_sha256"] = digest(summary)
        with self.assertRaises(ValueError):
            self.review(evidence_sha256=digest(summary), packet_sha256=pin(_bytes(self.packet)))

    def test_recheck_both_histories_and_both_return_paths(self):
        for section, key, value in [
            (self.sim, "release", RELEASE), (self.sim, "promotion_allowed", 0),
            (self.sim["handover"], "order_handover", {}),
            (self.sim["handover"]["order_handover"], "unresolved_sends", 0),
            (self.sim["handover"]["history"][0], "frozen", False),
            (self.sim["returns"]["preserve"]["outcome"], "shipped", 0),
            (self.sim["returns"]["catch_up"]["after"], "writes", False),
        ]:
            with self.subTest(key=key):
                old = section[key]
                section[key] = value
                with self.assertRaises(ValueError):
                    self.review(recovery_sha256=pin(_bytes(self.sim)))
                section[key] = old
