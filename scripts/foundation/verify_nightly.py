"""Exercise resumable nightly publication and invalid capture handling with a synthetic stream."""

from contextlib import redirect_stdout
from datetime import timedelta
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

import backup_mirror
import nightly
from offhost import FORMAT, RecoveryError, read_receipt


class NightlyChecks(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.directory = Path(self.scratch.name)
        self.settings = {
            "sourceId": str(uuid.uuid4()),
            "workspaceId": str(uuid.uuid4()),
            "maxBytes": 4096,
            "reserveBytes": 1024,
            "transport": str(self.directory / "route.json"),
            "receiptSigningKey": "fixture-key",
            "receiptTrust": "fixture-trust",
        }
        self.settings["receiptTrust"] = str(self.directory / "trust.json")
        Path(self.settings["receiptTrust"]).write_text("{}")
        self.content = b"synthetic encrypted capture fixture"
        self.point = nightly.utcnow().strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex
        self.receipt = {
            "point": self.point,
            "bytes": len(self.content),
            "sha256": hashlib.sha256(self.content).hexdigest(),
            "format": FORMAT,
            "sourceInstance": self.settings["sourceId"],
            "workspaceId": self.settings["workspaceId"],
        }

    def receive(self, folder, data=None, **changes):
        header = json.dumps(self.receipt | changes).encode("utf-8")
        stream = io.BytesIO(header + b"\n" + (self.content if data is None else data))
        return nightly.receive(stream, folder, self.settings, "test-context")

    def test_pre_change_capture_queues_publication_and_keeps_the_nightly_schedule(self):
        source = io.BytesIO(json.dumps(self.receipt).encode("utf-8") + b"\n" + self.content)
        capture_point = self.directory / "points" / self.point
        local_receipt = capture_point / "local" / (self.point + ".json")
        with (
            patch.object(nightly, "capture_transport"),
            patch.object(nightly, "binding", return_value="test-context"),
            patch.object(nightly, "capture_command", return_value=["fixture-capture"]),
            patch.object(nightly.subprocess, "Popen") as command,
            patch.object(nightly, "publish_point", return_value={"verifiedAt": "fixture"}) as publish,
            redirect_stdout(io.StringIO()),
        ):
            proc = command.return_value.__enter__.return_value
            proc.stdout = source
            proc.wait.return_value = 0
            proc.poll.return_value = 0
            nightly.capture_before_change(self.settings, self.directory)
            publish.assert_not_called()
            self.assertEqual(nightly.status_data(self.directory), {})
            self.assertEqual((capture_point / (self.point + ".age")).read_bytes(), self.content)
            self.assertEqual(read_receipt(local_receipt, self.point), read_receipt(capture_point / "pending.json", self.point))

            queued = self.point
            self.point = nightly.utcnow().strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex
            self.receipt["point"] = self.point

            def scheduled_capture(points, settings, context):
                folder = points / self.point
                folder.mkdir()
                return self.receive(folder)

            with patch.object(nightly, "capture", side_effect=scheduled_capture) as scheduled:
                nightly.run(self.settings, self.directory)
            scheduled.assert_called_once()
            self.assertEqual([call.args[1] for call in publish.call_args_list], [queued, self.point])
            self.assertFalse((capture_point / "pending.json").exists())
            self.assertEqual(read_receipt(local_receipt, queued)["point"], queued)
            self.assertEqual(nightly.status_data(self.directory)["lastPoint"], self.point)

    def test_pending_is_bound_to_the_original_optional_mirror_and_group(self):
        settings = self.settings | {"hostKeyAlias": "guest"}
        route = SimpleNamespace(
            base="sample:BrickVault-V2/", config="test-profile", config_sha256="0" * 64
        )
        mirror = {"directory": str(self.directory / "mirror"), "group": "readers"}
        original = settings | {"mirrorExport": mirror}
        context = nightly.binding(original, route)
        equivalent = mirror | {
            "directory": str(self.directory / "ancestor" / ".." / "mirror")
        }
        self.assertEqual(
            context, nightly.binding(settings | {"mirrorExport": equivalent}, route)
        )
        point_dir = self.directory / "points" / self.point
        point_dir.mkdir(parents=True)
        (point_dir / "pending.json").write_text(
            json.dumps(self.receipt | {"publicationContext": context})
        )
        with (
            patch.object(nightly, "capture_transport", return_value=route),
            patch.object(
                nightly,
                "capture",
                side_effect=RecoveryError("Guest offline in fixture"),
            ),
            patch.object(nightly, "publish_verified_copy") as publish,
        ):
            for changed in [
                None,
                mirror | {"group": "other"},
                mirror | {"directory": str(self.directory / "other")},
            ]:
                with self.assertRaises(RecoveryError):
                    nightly.run(settings | {"mirrorExport": changed}, self.directory)
                publish.assert_not_called()
                self.assertTrue((point_dir / "pending.json").exists())
                self.assertFalse((point_dir / (self.point + ".json")).exists())

    def test_source_size_and_digest(self):
        for changes in (
            {"sourceInstance": str(uuid.uuid4())},
            {"workspaceId": str(uuid.uuid4())},
            {"bytes": 0},
            {"bytes": 4097},
            {"sha256": "0" * 64},
            {"data": self.content[:-1]},
            {"data": self.content + b"extra"},
        ):
            with (
                self.subTest(changes=changes),
                tempfile.TemporaryDirectory(dir=self.directory) as tmp,
            ):
                with self.assertRaises(RecoveryError):
                    self.receive(Path(tmp), **changes)
                self.assertFalse((Path(tmp) / "pending.json").exists())

    @staticmethod
    def authenticate_fixture(staged, receipt, trust):
        staged.write_bytes(b"signed fixture")
        return receipt

    def test_workstation_repairs_damaged_history_and_keeps_newer_point(self):
        target, state = self.directory / "mirror", self.directory / "state"
        target.mkdir()
        state.mkdir()
        older = (nightly.utcnow() - timedelta(days=1)).strftime(
            "%Y%m%dT%H%M%SZ-"
        ) + uuid.uuid4().hex
        old_receipt = dict(self.receipt, point=older)
        (target / (older + ".json")).write_text(json.dumps(old_receipt))
        (target / (older + ".age")).write_bytes(b"damaged")
        config = self.settings | {
            "state": state,
            "mirror": target,
            "sshConfig": "fixture",
        }

        def ssh(command, **kwargs):
            if command[-1] == "list":
                return SimpleNamespace(
                    stdout=b"\n".join(
                        json.dumps(r).encode() for r in [old_receipt, self.receipt]
                    )
                )
            self.assertIn(command[-1], {"get " + older, "get " + self.point})
            kwargs["stdout"].write(self.content)
            return SimpleNamespace(returncode=0)

        with (
            patch.object(
                backup_mirror, "managed_dir", side_effect=lambda path, purpose: path
            ),
            patch.object(backup_mirror.subprocess, "run", side_effect=ssh),
            patch.object(
                backup_mirror,
                "authenticate_receipt",
                side_effect=self.authenticate_fixture,
            ),
            redirect_stdout(io.StringIO()),
        ):
            backup_mirror.catch_up(config)
            self.assertEqual((target / (older + ".age")).read_bytes(), self.content)
            self.assertEqual(
                (target / (self.point + ".age")).read_bytes(), self.content
            )
            self.assertEqual(
                [f.read_bytes() for f in (state / "quarantine").iterdir()], [b"damaged"]
            )
            self.assertEqual(
                json.loads((state / "status.json").read_text())["point"], self.point
            )
            conflict = json.dumps(old_receipt | {"sha256": "0" * 64})
            (target / (older + ".json")).write_text(conflict)
            (target / (self.point + ".age")).unlink()
            with self.assertRaises(RecoveryError):
                backup_mirror.catch_up(config)
            self.assertEqual((target / (older + ".json")).read_text(), conflict)
            self.assertEqual(
                (target / (self.point + ".age")).read_bytes(), self.content
            )

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0,
        "requires a Linux controller account",
    )
    def test_controller_repairs_historical_export_while_capturing_a_new_point(self):
        import grp

        root = self.directory / "export"
        root.mkdir(mode=0o750)
        export = {"directory": str(root), "group": grp.getgrgid(os.getgid()).gr_name}
        settings = self.settings | {"mirrorExport": export, "exportAuditLimit": 1}
        old = (nightly.utcnow() - timedelta(days=1)).strftime(
            "%Y%m%dT%H%M%SZ-"
        ) + uuid.uuid4().hex
        old_dir = self.directory / "points" / old
        old_dir.mkdir(parents=True)
        receipt = self.receipt | {"point": old, "publicationContext": "test-context"}
        source = old_dir / (old + ".age")
        source.write_bytes(self.content)
        (old_dir / (old + ".receipt.json")).write_text("old signed fixture")
        (old_dir / (old + ".json")).write_text(json.dumps(receipt))
        backup_mirror.export_point(source, receipt, export)
        previous_sidecar = root / old / (old + ".receipt.json")
        previous_sidecar.unlink()
        nightly.inspect_exports(old_dir.parent, settings, {}, "rotated-profile")
        self.assertFalse(previous_sidecar.exists())
        identity = nightly.mirror_identity(export)
        other_group = settings | {
            "priorMirrorExports": {"test-context": [identity[0], "other"]}
        }
        nightly.inspect_exports(old_dir.parent, other_group, {}, "rotated-profile")
        self.assertFalse(previous_sidecar.exists())
        prior = settings | {"priorMirrorExports": {"test-context": identity}}
        nightly.inspect_exports(old_dir.parent, prior, {}, "rotated-profile")
        self.assertEqual(previous_sidecar.read_text(), "old signed fixture")
        file = root / old / (old + ".age")
        file.write_bytes(b"damaged")
        self.assertEqual(source.read_bytes(), self.content)

        def capture(points, settings, context):
            directory = points / self.point
            directory.mkdir()
            return self.receive(directory)

        def signed_fixture(route, directory, receipt, key, trust):
            (directory / (receipt["point"] + ".receipt.json")).write_text(
                "signed fixture"
            )

        with (
            patch.object(nightly, "capture_transport"),
            patch.object(nightly, "binding", return_value="test-context"),
            patch.object(nightly, "capture", side_effect=capture) as captures,
            patch.object(nightly, "publish_verified_copy"),
            patch.object(nightly, "publish_signed", side_effect=signed_fixture),
            redirect_stdout(io.StringIO()),
        ):
            nightly.run(settings, self.directory)
            self.assertEqual(file.read_bytes(), self.content)
            self.assertEqual(
                [f.read_bytes() for f in (old_dir / "quarantine").iterdir()],
                [b"damaged"],
            )
            self.assertEqual(
                (root / self.point / (self.point + ".age")).read_bytes(), self.content
            )
            self.assertEqual(
                nightly.status_data(self.directory)["exportAuditCursor"], old
            )
            file.unlink()
            settings["exportAuditLimit"] = 8
            nightly.run(settings, self.directory)
            self.assertEqual(file.read_bytes(), self.content)
            local_receipt = root / old / (old + ".json")
            conflict = json.dumps(receipt | {"sourceInstance": str(uuid.uuid4())})
            local_receipt.write_text(conflict)
            self.point = nightly.utcnow().strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex
            self.receipt["point"] = self.point
            with self.assertRaises(RecoveryError):
                nightly.run(settings, self.directory, before_change=True)
            self.assertEqual(local_receipt.read_text(), conflict)
            self.assertEqual(
                nightly.status_data(self.directory)["lastPoint"], self.point
            )
            self.assertIn(old, nightly.status_data(self.directory)["exportErrors"])
            self.assertEqual(
                (root / self.point / (self.point + ".age")).read_bytes(), self.content
            )
            local_receipt.write_text(json.dumps(receipt))
            nightly.run(settings, self.directory)
            self.assertEqual(nightly.status_data(self.directory)["exportErrors"], {})
            self.assertEqual(captures.call_count, 2)

    def test_workstation_preserves_last_verified_point_after_repeated_failures(self):
        config = {
            **self.settings,
            "state": self.directory / "state",
            "mirror": self.directory / "mirror",
            "sshConfig": "fixture",
        }
        for path in (config["mirror"], config["state"]):
            path.mkdir()
        (config["state"] / ".brickvault-v2-offhost").write_text("nightly-mirror-state")
        (config["mirror"] / (self.point + ".age")).write_bytes(self.content)
        with (
            patch.object(
                backup_mirror, "managed_dir", side_effect=lambda path, purpose: path
            ),
            patch.object(backup_mirror.subprocess, "run") as response,
            patch.object(
                backup_mirror,
                "authenticate_receipt",
                side_effect=self.authenticate_fixture,
            ),
            redirect_stdout(io.StringIO()),
        ):
            response.return_value.stdout = json.dumps(self.receipt).encode() + b"\n"
            backup_mirror.catch_up(config)
            backup_mirror.health(config)
            verified = json.loads((config["state"] / "status.json").read_text())
            response.side_effect = subprocess.CalledProcessError(255, "fixture")
            for _ in range(2):
                with self.assertRaises(subprocess.CalledProcessError):
                    backup_mirror.catch_up(config)
                with self.assertRaises(RecoveryError):
                    backup_mirror.health(config)
                status = json.loads((config["state"] / "status.json").read_text())
                self.assertEqual(
                    (status["point"], status["verifiedAt"]),
                    (self.point, verified["verifiedAt"]),
                )
                self.assertEqual(status["state"], "failed")

    def test_pending_retries_without_recapture_and_stale_alarm(self):
        def capture(points, settings, context):
            directory = points / self.point
            directory.mkdir()
            return self.receive(directory)

        with (
            patch.object(nightly, "capture_transport"),
            patch.object(nightly, "binding", return_value="test-context"),
            patch.object(nightly, "capture", side_effect=capture) as capture_call,
            patch.object(nightly, "publish_verified_copy") as publish,
            patch.object(nightly, "publish_signed"),
            redirect_stdout(io.StringIO()),
        ):
            publish.side_effect = RecoveryError("Provider unavailable in fixture")
            with self.assertRaises(RecoveryError):
                nightly.run(self.settings, self.directory)
            point_dir = self.directory / "points" / self.point
            self.assertTrue((point_dir / "pending.json").is_file())
            self.assertFalse((point_dir / (self.point + ".json")).exists())
            with self.assertRaises(RecoveryError):
                nightly.health(self.directory, 30)
            publish.side_effect = None
            nightly.run(self.settings, self.directory)
            nightly.run(self.settings, self.directory)
            self.assertFalse((point_dir / "pending.json").exists())
            self.assertEqual(
                read_receipt(point_dir / (self.point + ".json"), self.point)["sha256"],
                self.receipt["sha256"],
            )
            self.assertEqual(capture_call.call_count, 1)
            self.assertEqual(publish.call_count, 2)
            nightly.health(self.directory, 30)
            previous = nightly.status_data(self.directory)
            capture_call.side_effect = RecoveryError("Guest offline in fixture")
            for _ in range(2):
                with self.assertRaises(RecoveryError):
                    nightly.run(self.settings, self.directory, before_change=True)
                with self.assertRaises(RecoveryError):
                    nightly.health(self.directory, 30)
                status = nightly.status_data(self.directory)
                self.assertEqual(
                    (status["lastPoint"], status["verifiedAt"]),
                    (previous["lastPoint"], previous["verifiedAt"]),
                )
            self.point = nightly.utcnow().strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex
            self.receipt["point"] = self.point
            capture_call.side_effect = capture
            nightly.run(self.settings, self.directory, before_change=True)
            nightly.run(self.settings, self.directory)
            self.assertNotEqual(
                previous["lastPoint"], nightly.status_data(self.directory)["lastPoint"]
            )
            self.assertEqual(len(list((self.directory / "points").glob("*/*.json"))), 2)
            self.assertEqual(publish.call_count, 3)
            with patch.object(
                nightly, "utcnow", return_value=nightly.utcnow() + timedelta(hours=31)
            ):
                with self.assertRaises(RecoveryError):
                    nightly.health(self.directory, 30)


if __name__ == "__main__":
    unittest.main()
