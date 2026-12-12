"""Outbound-only, single-workstation device agent. Run under the paired Windows user."""

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import os
import shutil
import sqlite3
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID

import requests

import camera
import labels
import scale

VERSION = "1.0.2"
PROTOCOL = 1
LOG = logging.getLogger("station")


def now():
    return datetime.now(timezone.utc).isoformat()


def encode_token(token):
    import win32crypt

    return base64.b64encode(
        win32crypt.CryptProtectData(token.encode(), "BrickVault station", None, None, None, 1)
    ).decode()


def decode_token(value):
    import win32crypt

    return win32crypt.CryptUnprotectData(base64.b64decode(value), None, None, None, 1)[1].decode()


def origin(value):
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError("Enter the private HTTPS Workbench origin.")
    return "https://" + parts.netloc


class Server:
    def __init__(self, settings):
        self.base = origin(settings["origin"]) + "/api/v1/intake-station-agent"
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.verify = settings["ca"]
        if settings.get("token"):
            self.http.headers["Authorization"] = "Bearer " + decode_token(settings["token"])

    def post(self, path, data, *, headers=None):
        response = self.http.post(self.base + path, json=data, headers=headers, timeout=(4, 12), allow_redirects=False)
        if not 200 <= response.status_code < 300:
            raise requests.HTTPError("Station request declined", response=response)
        return response.json() if response.content else None


class CaptureUnavailable(Exception):
    """Local acquisition failed before recognition could be requested."""


class Devices:
    def __init__(self, settings):
        self.settings = settings
        self.scale = scale.CountingScale(settings["scale"]) if settings.get("scale") else None
        self.camera_available = False
        self.next_camera_check = 0

    def capabilities(self):
        capabilities = []
        cam = self.settings.get("camera")
        if cam:
            if time.monotonic() >= self.next_camera_check:
                self.next_camera_check = time.monotonic() + 15
                try:
                    self.camera_available = cam["identity"] in camera.list_cameras()
                except (OSError, RuntimeError):
                    self.camera_available = False
            if self.camera_available:
                capabilities.append("camera_recognition")
        if self.scale and self.scale.present():
            capabilities.append("scale_tare")
            if self.scale.zero is not None:
                capabilities.append("scale_sample")
        if self.settings.get("printer"):
            import win32print
            import pywintypes

            try:
                handle = win32print.OpenPrinter(self.settings["printer"])
                try:
                    status = win32print.GetPrinter(handle, 2)["Status"]
                    if not status & (
                        win32print.PRINTER_STATUS_OFFLINE
                        | win32print.PRINTER_STATUS_PAPER_OUT
                        | win32print.PRINTER_STATUS_ERROR
                        | win32print.PRINTER_STATUS_PAUSED
                    ):
                        capabilities.append("minifig_label")
                finally:
                    win32print.ClosePrinter(handle)
            except (OSError, pywintypes.error):
                pass
        return capabilities

    def execute(self, job):
        kind = job["kind"]
        if kind == "camera_recognition":
            deadline = datetime.fromisoformat(job["executeBefore"].replace("Z", "+00:00"))
            try:
                image = camera.capture(self.settings["camera"])
            except Exception as exc:
                raise CaptureUnavailable() from exc
            captured = now()
            return {"capturedAt": captured, **camera.recognize(image, execute_before=deadline)}
        if kind in ("scale_tare", "scale_sample"):
            tare_id = job["id"] if kind == "scale_tare" else str(UUID(job["payload"]["tareJobId"]))
            value = self.scale.measure(kind == "scale_tare", tare_id)
            evidence = {"sampledAt": now()}
            if kind == "scale_sample":
                evidence.update(grams=float(value), stable=True, tareJobId=tare_id)
            return evidence
        if kind == "minifig_label":
            deadline = datetime.fromisoformat(job["executeBefore"].replace("Z", "+00:00"))
            number = labels.submit(self.settings["printer"], job["id"], job["payload"], deadline)
            return {"spoolJobId": number, "submittedAt": now()}
        raise ValueError("Unsupported device job.")


class Journal:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS dispatch(
            id TEXT PRIMARY KEY, token TEXT NOT NULL, result TEXT, acknowledged INTEGER NOT NULL DEFAULT 0)""")
        self.db.commit()

    def claim(self, job_id, token):
        with self.db:
            row = self.db.execute(
                "INSERT OR IGNORE INTO dispatch(id,token) VALUES(?,?)", (job_id, encode_token(token))
            )
        return row.rowcount == 1

    def record(self, job_id, outcome, evidence, *, scale_failure=None):
        result = {"outcome": outcome, "evidence": evidence}
        if scale_failure:
            result["scaleFailure"] = scale_failure
        with self.db:
            self.db.execute(
                "UPDATE dispatch SET result=? WHERE id=? AND result IS NULL",
                (json.dumps(result), job_id),
            )

    def flush(self, server):
        for job_id, protected, result in self.db.execute(
            "SELECT id,token,result FROM dispatch WHERE acknowledged=0"
        ).fetchall():
            if result is None:
                # Process stopped after durable claim. Never repeat the hardware operation.
                self.record(job_id, "uncertain", None)
                result = self.db.execute("SELECT result FROM dispatch WHERE id=?", (job_id,)).fetchone()[0]
            payload = json.loads(result)
            failure = payload.pop("scaleFailure", None)
            # Older brokers can settle the same failure from the unchanged JSON body.
            options = {"headers": {"X-BrickVault-Scale-Failure": failure}} if failure else {}
            try:
                server.post("/jobs/" + job_id + "/result",
                            {"dispatchToken": decode_token(protected), **payload}, **options)
            except requests.HTTPError as exc:
                if exc.response.status_code not in (404, 409, 410):
                    raise
                LOG.warning("Server requires reconciliation of device job %s.", job_id)
            with self.db:
                self.db.execute("UPDATE dispatch SET acknowledged=1,token='' WHERE id=?", (job_id,))


def step(server, devices, journal):
    journal.flush(server)
    capabilities = devices.capabilities()
    reply = server.post(
        "/poll", {"protocolVersion": PROTOCOL, "agentVersion": VERSION, "capabilities": capabilities}
    )
    job = reply["job"]
    if job is None:
        return False
    job_id = str(UUID(job["id"]))
    if not journal.claim(job_id, job["dispatchToken"]):
        return True
    outcome, evidence, scale_failure = "failed_before_effect", None, None
    try:
        deadline = datetime.fromisoformat(job["executeBefore"].replace("Z", "+00:00"))
        if deadline > datetime.now(timezone.utc) and job["kind"] in capabilities:
            evidence = devices.execute(job)
            outcome = "succeeded"
    except (CaptureUnavailable, camera.CaptureExpired) as exc:
        LOG.warning("Camera capture was not submitted (%s).", type(exc).__name__)
    except labels.OutputUncertain:
        outcome = "uncertain"
    except scale.NoStableReading as exc:
        LOG.warning("%s", exc)
        scale_failure = "unstable_readings"
        if not exc.reports:
            scale_failure = "no_reports"
        elif not exc.parsed:
            scale_failure = "unusable_reports"
    except Exception as exc:
        # Report failure by class only. Driver/provider text may contain image, port or local account details.
        LOG.warning("Device %s did not complete (%s).", job["kind"], type(exc).__name__)
        if job["kind"] == "camera_recognition":
            outcome = "uncertain"
    journal.record(job_id, outcome, evidence, scale_failure=scale_failure)
    journal.flush(server)
    return True


class StationBusy(Exception):
    """Another connector owns this station's journal and devices."""


@contextmanager
def exclusive(state):
    import msvcrt

    with (state / "station.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError as exc:
            raise StationBusy() from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def serve(state, settings):
    server = Server(settings)
    devices = Devices(settings)
    journal = Journal(state / ("jobs-" + str(UUID(settings["stationId"])) + ".sqlite"))
    delay = 1
    LOG.info("Started station connector %s.", VERSION)
    while not (state / "drain").exists():
        try:
            worked = step(server, devices, journal)
            delay = 1 if worked else 2
        except (requests.RequestException, ValueError, KeyError, OSError) as exc:
            if isinstance(exc, requests.HTTPError) and exc.response.status_code in (401, 403):
                LOG.error("Station credential requires operator attention.")
                return 3
            LOG.warning("Station unavailable (%s).", type(exc).__name__)
            delay = min(30, max(2, delay * 2))
        for _ in range(delay):
            if (state / "drain").exists():
                break
            time.sleep(1)
    LOG.info("Station drained.")
    return 0


def inventory(ffmpeg):
    import win32print
    from serial.tools.list_ports import comports

    cameras = {key: value[0] for key, value in camera.list_cameras().items()} if ffmpeg else {}
    printers = [
        row[2]
        for row in win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        )
    ]
    return {
        "cameras": cameras,
        "ports": [
            {"description": p.description, "identity": scale.port_identity(p), "port": p.device}
            for p in comports()
            if scale.port_identity(p)
        ],
        "printers": printers,
    }


def pair(args, state):
    cfg = state / "station.json"
    if cfg.exists():
        raise ValueError("A station is already paired in this directory.")
    ca = Path(args.ca).resolve(strict=True)
    settings = {"origin": origin(args.origin), "ca": str(ca)}
    ffmpeg = shutil.which("ffmpeg") if not args.ffmpeg else str(Path(args.ffmpeg).resolve(strict=True))
    found = inventory(ffmpeg)
    if args.camera:
        if not args.send_captures_to_brickognize or args.camera not in found["cameras"]:
            raise ValueError("Select a present camera and explicitly enable operator-requested recognition.")
        settings["camera"] = {"identity": args.camera, "ffmpeg": ffmpeg}
    if args.scale:
        if not scale.connected_port(args.scale):
            raise ValueError("Choose the unique hardware identity of a present counting scale.")
        settings["scale"] = {"identity": args.scale, "unitlessGrams": args.unitless_grams}
    if args.printer:
        if args.printer not in found["printers"]:
            raise ValueError("Select a registered label printer.")
        settings["printer"] = args.printer
    if not any(settings.get(x) for x in ("camera", "scale", "printer")):
        raise ValueError("Select at least one device.")
    enroll(args, cfg, settings)


def repair(args, state):
    cfg = state / "station.json"
    previous = json.loads(cfg.read_text(encoding="utf-8"))
    try:
        Server(previous).post(
            "/poll", {"protocolVersion": PROTOCOL, "agentVersion": VERSION, "capabilities": []}
        )
    except requests.HTTPError as exc:
        if exc.response.status_code != 401:
            raise
    else:
        raise ValueError("Revoke the existing binding in Workbench before enrolling its replacement.")
    # Preserve the private device binding and old dispatch journal. The new
    # broker station ID gets its own journal and cannot replay old work.
    settings = {k: v for k, v in previous.items() if k not in ("token", "stationId")}
    enroll(args, cfg, settings)


def enroll(args, cfg, settings):
    code = (
        sys.stdin.readline(128).strip()
        if args.code_stdin
        else getpass.getpass("Single-use pairing code: ").strip()
    )
    result = Server(settings).post(
        "/pair", {"pairingCode": code, "protocolVersion": PROTOCOL, "agentVersion": VERSION}
    )
    if result["protocolVersion"] != PROTOCOL:
        raise ValueError("Incompatible server protocol.")
    if settings.get("workspaceId") and result["workspaceId"] != settings["workspaceId"]:
        raise ValueError("The new pairing code belongs to a different workspace.")
    settings.update(
        stationId=str(UUID(result["stationId"])),
        workspaceId=str(UUID(result["workspaceId"])),
        token=encode_token(result["agentToken"]),
    )
    tmp = cfg.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as file:
        json.dump(settings, file)
        file.flush()
        os.fsync(file.fileno())
    tmp.replace(cfg)
    print("Workstation paired.")


def default_state():
    # Installed releases live under stations/<instance>/versions/<digest>.
    # A manual launch from a custom release must never use the primary binding.
    stations = Path(os.environ["LOCALAPPDATA"]) / "BrickVault-V2" / "stations"
    release = Path(__file__).resolve().parent
    if release.parent.name == "versions" and release.parent.parent.parent == stations.resolve():
        return release.parent.parent / "state"
    return stations / "intake-station" / "state"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--state",
        type=Path,
        default=default_state(),
    )
    tasks = parser.add_subparsers(dest="action", required=True)
    scan = tasks.add_parser("inventory")
    scan.add_argument("--ffmpeg", default=shutil.which("ffmpeg"))
    bind = tasks.add_parser("pair")
    bind.add_argument("--origin", required=True)
    bind.add_argument("--ca", required=True)
    bind.add_argument("--camera")
    bind.add_argument("--ffmpeg")
    bind.add_argument("--send-captures-to-brickognize", action="store_true")
    bind.add_argument("--scale")
    bind.add_argument("--unitless-grams", action="store_true")
    bind.add_argument("--printer")
    bind.add_argument(
        "--code-stdin", action="store_true", help="Read the one-time code from a private input pipe."
    )
    fix = tasks.add_parser("repair", help="Enroll a replacement after Workbench revokes the current binding.")
    fix.add_argument(
        "--code-stdin", action="store_true", help="Read the one-time code from a private input pipe."
    )
    tasks.add_parser("run")
    args = parser.parse_args()
    if args.action == "inventory":
        print(json.dumps(inventory(args.ffmpeg), indent=2))
        return 0
    if not args.state.is_dir():
        raise ValueError("Install the station before pairing.")
    logger = RotatingFileHandler(args.state / "station.log", maxBytes=131072, backupCount=2, encoding="utf-8")
    logger.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(logger)
    LOG.setLevel(logging.INFO)
    with exclusive(args.state):
        if args.action in ("pair", "repair"):
            (pair if args.action == "pair" else repair)(args, args.state)
            return 0
        return serve(args.state, json.loads((args.state / "station.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except StationBusy:
        message = "This station is already running. Stop its connector before starting another one."
        LOG.error(message)
        if sys.stderr:
            print(message, file=sys.stderr)
        sys.exit(4)
