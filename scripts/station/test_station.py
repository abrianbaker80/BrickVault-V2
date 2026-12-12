"""Station boundary tests. Physical devices, paper and cloud recognition are checked separately."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import ctypes
import json
import unittest
from itertools import islice
from unittest.mock import Mock, patch
from uuid import uuid4

import camera
import connector
import labels
import scale


class DeviceTests(unittest.TestCase):
    def test_bag_layout_keeps_complete_text_and_six_points_with_printer_margins(self):
        from PIL import Image, ImageChops, ImageDraw

        fields = dict(itemNumber="LAB-" + "35A255" * 10, condition="used",
                      itemName="Training mechanic with dark blue coveralls and printed tool belt",
                      price="USD 12.50", notes="Fictional accessories inspected")
        original = ImageDraw.ImageDraw.text

        def draw(canvas, xy, line, *args, **kwargs):
            lines.append(line)
            self.assertGreaterEqual(kwargs["font"].size * 72, dpi * 6)
            return original(canvas, xy, line, *args, **kwargs)

        for dpi, size in ((203, (456, 254)), (203, (411, 216)), (300, (608, 319))):
            with self.subTest(dpi=dpi, size=size), patch.object(ImageDraw.ImageDraw, "text", draw):
                lines = []
                image = labels.label_image(fields, size, vertical_dpi=dpi)
                self.assertEqual(image.size, size)
                self.assertEqual("".join("".join(lines).split()), "".join("".join(fields.values()).split()))
                self.assertGreater(len(lines), len(fields))
                bounds = ImageChops.difference(image, Image.new("RGB", size, "white")).getbbox()
                self.assertIsNotNone(bounds)
                x, y, right, bottom = bounds
                self.assertGreaterEqual(min(x, y, size[0] - right, size[1] - bottom), round(size[0] * .032) - 1)

        with self.assertRaisesRegex(ValueError, "legible capacity"):
            labels.label_image(dict(fields, itemName="W" * 160, notes="W" * 160), (411, 216), vertical_dpi=203)

    def test_driver_setup_cannot_submit_after_expiration_and_cleanup_preserves_spool_id(self):
        import win32con as wc

        dc = Mock()
        size = {
            wc.PHYSICALWIDTH: 456,
            wc.PHYSICALHEIGHT: 254,
            wc.LOGPIXELSX: 203,
            wc.LOGPIXELSY: 203,
            wc.HORZRES: 456,
            wc.VERTRES: 254,
        }
        dc.GetDeviceCaps.side_effect = size.__getitem__
        dc.DeleteDC.side_effect = OSError()
        library = Mock()
        library.StartDocW.return_value = 51
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        future = datetime.now(timezone.utc) + timedelta(seconds=10)
        with (
            patch.object(labels, "printer_dc", return_value=dc),
            patch.object(ctypes, "WinDLL", return_value=library),
            patch.object(labels, "label_image") as render,
            patch("PIL.ImageWin.Dib"),
            self.assertLogs("station", "WARNING"),
        ):
            with self.assertRaises(ValueError):
                labels.submit("fixture", "id", {}, past)
            library.StartDocW.assert_not_called()
            self.assertEqual(labels.submit("fixture", "id", {}, future), "51")
            library.StartDocW.assert_called_once()
            render.assert_called_with({}, (456, 254), vertical_dpi=203)

    def test_repair_requires_rejected_credential_and_preserves_binding(self):
        with TemporaryDirectory() as folder:
            state = Path(folder)
            config = {
                "stationId": "old",
                "token": "old-secret",
                "workspaceId": "workspace",
                "origin": "https://test",
                "scale": {"identity": "serial-fixture"},
                "camera": {"identity": "camera-fixture"},
            }
            (state / "station.json").write_text(json.dumps(config))
            journal = state / "jobs-old.sqlite"
            journal.touch()
            args = SimpleNamespace(code_stdin=True)
            with patch.object(connector, "Server") as server, patch.object(connector, "enroll") as enroll:
                with self.assertRaises(ValueError):
                    connector.repair(args, state)
                enroll.assert_not_called()
                server.return_value.post.side_effect = connector.requests.HTTPError(
                    response=SimpleNamespace(status_code=401)
                )
                connector.repair(args, state)
                updated = enroll.call_args.args[2]
                self.assertNotIn("token", updated)
                self.assertNotIn("stationId", updated)
                self.assertEqual(updated["workspaceId"], config["workspaceId"])
                self.assertEqual(updated["scale"], config["scale"])
                self.assertEqual(updated["camera"], config["camera"])
                self.assertTrue(journal.is_file())

    def test_capture_opens_only_selected_external_moniker(self):
        chosen = {"identity": "selected", "ffmpeg": "fixture.exe"}
        with (
            patch.object(camera, "list_cameras", return_value={}),
            patch.object(camera.subprocess, "run") as run,
        ):
            with self.assertRaises(ValueError):
                camera.capture(chosen)
            run.assert_not_called()
        image = b"\xff\xd8example\xff\xd9"
        with (
            patch.object(camera, "list_cameras", return_value={"selected": ("Desk camera", "device-path")}),
            patch.object(camera.subprocess, "run", return_value=Mock(returncode=0, stdout=image)) as run,
        ):
            self.assertEqual(camera.capture(chosen), image)
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("-i") + 1], "video=@device_pnp_device-path")
            self.assertEqual(command[command.index("-frames:v") + 1], "1")

    def test_scale_discards_partial_and_overlong_reports_and_accepts_cr_or_lf(self):
        serial = Mock(in_waiting=128)
        serial.read.side_effect = [b"3.3g\r\n12g\r", b"12g\n", b"x" * 100 + b"12g\r13g\r\n"]
        from time import monotonic

        self.assertEqual(
            list(islice(scale.frames(serial, monotonic() + 1), 5)), [None, b"12g", b"12g", None, b"13g"]
        )

    def test_serial_units_stability_and_identity(self):
        self.assertEqual(scale.reading(b"ST,GS, +12.340 g", False), Decimal("12.340"))
        self.assertEqual(scale.reading(b"0.012 kg", False), Decimal("12"))
        self.assertEqual(scale.reading(b"- 2.00", True), Decimal("-2"))
        for bad in (b"US,GS,13.4g", b"OL,GS,3 g", b"battery 2 ok", b"3.2", b"2.5 gr", b"nan", b"12g 1"):
            self.assertIsNone(scale.reading(bad, False))
        device = scale.CountingScale({"identity": "fixture", "unitlessGrams": False})
        with self.assertRaises(ValueError):
            device.measure(False, "first")

    def test_fast_scale_stream_stabilizes_only_after_the_full_observation_window(self):
        readings = [b"12.34 g"] * 24
        timestamps = [0, *(i / 100 for i in range(len(readings)))]
        with (
            patch.object(scale, "frames", return_value=iter(readings)),
            patch.object(scale.time, "monotonic", side_effect=timestamps) as clock,
        ):
            self.assertEqual(scale.stable_grams(Mock(), False), Decimal("12.340"))
            self.assertEqual(clock.call_count, 22)

    def test_fast_scale_stability_recovers_after_a_changing_reading(self):
        readings = [b"12.55 g"] + [b"12.34 g"] * 29
        timestamps = [0, 0, *(0.5 + i / 128 for i in range(29))]
        with (
            patch.object(scale, "frames", return_value=iter(readings)),
            patch.object(scale.time, "monotonic", side_effect=timestamps) as clock,
        ):
            self.assertEqual(scale.stable_grams(Mock(), False), Decimal("12.340"))
            self.assertEqual(clock.call_count, 29)

    def test_scale_cannot_join_invalid_or_interrupted_reports_into_a_stable_reading(self):
        valid = b"12.34 g"
        cases = {
            "no complete reports": ([None], []),
            "fewer than ten": ([valid] * 9, [i / 20 for i in range(9)]),
            "invalid report divides the window": (
                [valid] * 8 + [b"US,GS,12.34 g"] + [valid] * 8,
                [i / 50 for i in range(16)],
            ),
            "long gap divides the window": (
                [valid] * 16,
                [i / 50 for i in range(8)] + [2 + i / 50 for i in range(8)],
            ),
            "unstable measurements": (
                [valid, b"12.55 g"] * 15,
                [i / 100 for i in range(30)],
            ),
        }
        for description, (readings, timestamps) in cases.items():
            with (
                self.subTest(description),
                patch.object(scale, "frames", return_value=iter(readings)),
                patch.object(scale.time, "monotonic", side_effect=[0, *timestamps]),
            ):
                with self.assertRaises(scale.NoStableReading) as raised:
                    scale.stable_grams(Mock(), False)
                self.assertEqual(raised.exception.reports, sum(frame is not None for frame in readings))
                self.assertEqual(raised.exception.parsed, len(timestamps))

    def test_camera_retains_alternatives_and_unknown_color(self):
        rows = [
            dict(type="part", id="3001", name="Brick", score=0.95),
            dict(type="fig", id="figure", name="Figure", score=0.8),
        ]
        suggestions = camera.candidates({"items": rows, "colors": [{"name": "Red", "score": 0.7}]})
        self.assertEqual(
            [(r["itemType"], r["colorName"]) for r in suggestions], [("part", "Red"), ("minifig", None)]
        )
        self.assertEqual(camera.candidates({"items": rows})[0]["colorName"], None)
        self.assertEqual(camera.candidates({"items": []}), [])

    def test_restricted_origin(self):
        self.assertEqual(connector.origin("https://station.example:25440/"), "https://station.example:25440")
        for value in (
            "http://remote.test",
            "https://a:b@test",
            "https://a.test/path",
            "https://a.test/?id=x",
        ):
            with self.assertRaises(ValueError):
                connector.origin(value)

    def test_restarted_agent_has_no_tare(self):
        a = scale.CountingScale({"identity": "fixture", "unitlessGrams": False})
        serial = Mock(port="COM9")
        with (
            patch.object(scale, "connected_port", return_value="COM9"),
            patch("serial.Serial", return_value=serial),
            patch.object(scale, "stable_grams", side_effect=[Decimal("3.25"), Decimal("9.00")]),
        ):
            self.assertEqual(a.measure(True, "first"), 0)
            with self.assertRaises(ValueError):
                a.measure(False, "different tare")
            self.assertEqual(a.measure(False, "first"), Decimal("5.75"))
            with patch.object(scale, "connected_port", return_value=None):
                self.assertFalse(a.present())
        self.assertIsNone(a.zero)
        with self.assertRaises(ValueError):
            a.measure(False, "first")


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.key = str(uuid4())
        self.job = {
            "id": self.key,
            "kind": "minifig_label",
            "dispatchToken": "example",
            "executeBefore": (datetime.now(timezone.utc) + timedelta(seconds=15)).isoformat(),
            "payload": {},
        }
        self.devices = Mock()
        self.devices.capabilities.return_value = ["minifig_label"]
        self.devices.execute.return_value = {"spoolJobId": "17", "submittedAt": connector.now()}
        self.server = Mock()
        self.server.post.side_effect = lambda path, data, **options: {"job": self.job} if path == "/poll" else {}
        for function in ("encode_token", "decode_token"):
            handle = patch.object(connector, function, side_effect=lambda value: value)
            handle.start()
            self.addCleanup(handle.stop)
        self.path = Path(self.directory.name) / "station.sqlite"
        self.journal = connector.Journal(self.path)
        self.addCleanup(lambda: self.journal.db.close())

    def test_duplicate_dispatch_prints_once(self):
        for _ in range(2):
            connector.step(self.server, self.devices, self.journal)
        self.devices.execute.assert_called_once()
        results = [c.args[1] for c in self.server.post.call_args_list if c.args[0].endswith("/result")]
        self.assertEqual([r["outcome"] for r in results], ["succeeded"])

    def test_restart_after_claim_reports_uncertainty(self):
        self.journal.claim(self.key, "example")
        self.journal.db.close()
        self.journal = connector.Journal(self.path)
        connector.step(self.server, self.devices, self.journal)
        self.devices.execute.assert_not_called()
        self.assertEqual(self.server.post.call_args_list[0].args[1]["outcome"], "uncertain")

    def test_lost_ack_reposts_result_only(self):
        requests = []

        def lost_ack(path, data):
            if path == "/poll":
                return {"job": self.job}
            requests.append(data.copy())
            if len(requests) == 1:
                raise connector.requests.ConnectionError()
            return {}

        self.server.post.side_effect = lost_ack
        with self.assertRaises(connector.requests.ConnectionError):
            connector.step(self.server, self.devices, self.journal)
        self.journal.db.close()
        self.journal = connector.Journal(self.path)
        connector.step(self.server, self.devices, self.journal)
        self.devices.execute.assert_called_once()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])

    def test_capture_lease_checked_at_upload_and_only_submitted_images_are_uncertain(self):
        clock = datetime.now(timezone.utc)
        self.job.update(kind="camera_recognition", executeBefore=(clock + timedelta(seconds=30)).isoformat())
        devices = connector.Devices({"camera": {"identity": "fixture"}})
        with (
            patch.object(devices, "capabilities", return_value=["camera_recognition"]),
            patch.object(camera, "capture", return_value=b"fictional image") as capture,
            patch.object(camera, "datetime") as upload_clock,
            patch.object(connector.requests, "Session") as session,
            self.assertLogs("station", "WARNING"),
        ):
            post = session.return_value.__enter__.return_value.post
            upload_clock.now.return_value = clock + timedelta(seconds=30)
            connector.step(self.server, devices, self.journal)
            capture.assert_called_once()
            post.assert_not_called()
            self.assertEqual(self.server.post.call_args.args[1]["outcome"], "failed_before_effect")

            self.job["id"] = str(uuid4())
            upload_clock.now.return_value = clock
            capture.side_effect = OSError("Device unplugged")
            connector.step(self.server, devices, self.journal)
            post.assert_not_called()
            self.assertEqual(self.server.post.call_args.args[1]["outcome"], "failed_before_effect")

            self.job["id"] = str(uuid4())
            capture.side_effect = None
            post.side_effect = connector.requests.Timeout()
            connector.step(self.server, devices, self.journal)
            post.assert_called_once()
            self.assertEqual(self.server.post.call_args.args[1]["outcome"], "uncertain")

    def test_expired_dispatch_never_acts(self):
        self.job["executeBefore"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        connector.step(self.server, self.devices, self.journal)
        self.devices.execute.assert_not_called()
        self.assertEqual(self.server.post.call_args.args[1]["outcome"], "failed_before_effect")

    def test_driver_error_after_spool_is_uncertain(self):
        self.devices.execute.side_effect = labels.OutputUncertain()
        connector.step(self.server, self.devices, self.journal)
        self.assertEqual(self.server.post.call_args.args[1]["outcome"], "uncertain")

    def test_scale_failure_sends_only_allowlisted_diagnostic(self):
        self.job["kind"] = "scale_tare"
        self.devices.capabilities.return_value = ["scale_tare"]
        cases = [(0, 0, "no_reports"), (12, 0, "unusable_reports"), (12, 12, "unstable_readings")]
        for reports, parsed, reason in cases:
            with self.subTest(reason=reason), self.assertLogs("station", "WARNING"):
                self.job["id"] = str(uuid4())
                self.devices.execute.side_effect = scale.NoStableReading(reports, parsed)
                connector.step(self.server, self.devices, self.journal)
                self.assertEqual(self.server.post.call_args.args[1], {
                    "dispatchToken": "example", "outcome": "failed_before_effect", "evidence": None,
                })
                self.assertEqual(self.server.post.call_args.kwargs, {"headers": {"X-BrickVault-Scale-Failure": reason}})


if __name__ == "__main__":
    unittest.main()
