"""Exercise the installed Windows station against a disposable HTTPS workspace.

Only the device boundary is synthetic. The process lock, Windows credential
protection, station journal, polling, recovery and broker are the real ones.
"""

import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from instance import NO_WINDOW, ROOT, WIN, child_env, private_dir
from verify import Browser, require
from verify_add_part import base_request, bin_with_capacity, save
from verify_focused import isolated_instance
from verify_intake_receiving import item, purchase, signed_in
from verify_intake_stations import CAMERA, STATIONS, unique_id


# This runs inside the installed interpreter with its release as cwd. Pair
# through the normal enrollment code with no bound physical devices. Simulate
# a camera blocked inside its driver *after* the production journal commits.
INTERRUPTED = """
import argparse, json, pathlib, sys, time
import connector
config = json.loads(sys.stdin.readline())
state = connector.default_state()
assert state == pathlib.Path(config.pop("state"))
connector.enroll(argparse.Namespace(code_stdin=True), state / "station.json", config)
stored = (state / "station.json").read_text(encoding="utf-8")
assert connector.decode_token(json.loads(stored)["token"]) not in stored
class BlockedCamera:
    def __init__(self, settings):
        pass
    def capabilities(self):
        return ["camera_recognition"]
    def execute(self, job):
        assert job["kind"] == "camera_recognition"
        pending = state / "capturing.tmp"
        pending.write_text(job["id"], encoding="ascii")
        pending.replace(state / "capturing")
        time.sleep(120)
        raise AssertionError("The controller did not stop the process.")
connector.Devices = BlockedCamera
sys.argv = ["connector.py", "run"]
sys.exit(connector.main())
"""


def wait_for(test, process, description, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process is not None:
            require(process.poll() is None, "Station stopped while " + description)
        if test():
            return
        time.sleep(.25)
    raise AssertionError("Timed out " + description)


@contextmanager
def running(command, options, payload=None):
    with subprocess.Popen(command, stdin=subprocess.PIPE if payload else subprocess.DEVNULL, **options) as process:
        try:
            if payload:
                process.stdin.write(payload.encode("utf-8"))
                process.stdin.close()
            yield process
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def install(lab):
    profile = lab / "profile"
    private_dir(profile)
    options = dict(env={**child_env(), "LOCALAPPDATA": str(profile)}, creationflags=NO_WINDOW,
                   stdout=subprocess.DEVNULL, stderr=sys.stderr)
    installer = ROOT / "scripts/station/Install-Station.ps1"
    result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", installer,
                             "-InstanceName", "bench-lab", "-Python", sys.executable],
                            check=True, timeout=180, **{**options, "stdout": subprocess.PIPE})
    root = profile / "BrickVault-V2/stations/bench-lab"
    state = root / "state"
    release, = (root / "versions").iterdir()
    digest = (release / "installed").read_text(encoding="utf-8")
    require(len(digest) == 64 and digest.startswith(release.name), "Incomplete installed release identity.")
    command = "--state '" + str(state).replace("'", "''") + "' "
    for action in ("inventory", "pair", "repair", "run"):
        require((command + action).encode("utf-8") in result.stdout, "Missing instance-specific " + action + " command.")
    return state, release, dict(options, cwd=release)


def qualify(lab, port):
    state, release, options = install(lab)
    python = release / "venv/Scripts/python.exe"
    agent = [release / "venv/Scripts/pythonw.exe", release / "connector.py", "--state", state, "run"]
    with isolated_instance(lab, "broker", port) as instance:
        owner = signed_in(Browser, instance)
        enrollment = owner.call(STATIONS, "POST", {"name": "Installed test station"})
        station = enrollment["station"]["id"]
        route = f"{STATIONS}/{station}"
        config = dict(state=str(state), origin=instance.origin, ca=str(instance.ca))
        require(instance.origin == f"https://localhost:{port}", "A loopback broker is required.")

        def status(identifier=station):
            return next(s for s in owner.call(STATIONS)["stations"] if s["id"] == identifier)

        pairing = json.dumps(config) + "\n" + enrollment["pairingCode"] + "\n"
        with running([python, "-c", INTERRUPTED], options, pairing) as client:
            wait_for(lambda: CAMERA in status()["capabilities"], client, "waiting for installed station")
            record = status()
            require(record["state"] == "online" and record["protocolVersion"] == 1 and record["agentVersion"],
                    "The installed station did not report its supported protocol.")
            # A competing runner must fail at the lock before polling or accessing evidence.
            duplicate = subprocess.run(agent, timeout=10, **{**options, "stderr": subprocess.PIPE})
            require(duplicate.returncode == 4, "The second runner did not report an occupied station.")
            command = {"commandId": unique_id(), "kind": CAMERA, "draftId": unique_id()}
            job = owner.call(route + "/jobs", "POST", command)
            evidence = route + "/jobs/" + job["id"]
            marker = state / "capturing"
            wait_for(marker.is_file, client, "waiting for the synthetic capture")
            require(marker.read_text(encoding="ascii") == job["id"], "Unexpected capture.")
            require(owner.call(evidence)["state"] == "dispatched", "Job was not dispatched.")
            client.kill()
            client.wait(timeout=10)

        wait_for(lambda: status()["state"] == "offline", None, "waiting for heartbeat expiry", 30)
        part = item(owner, "part", "FIX-01", "Training tile", 7)
        batch = purchase(owner, "Disconnected intake", 3)
        position = bin_with_capacity(owner, "TEST-A", 3)
        manual = base_request(part, batch, position, "TEST-A")
        receipt = save(owner, manual)
        require(receipt == save(owner, manual), "Manual intake did not recover one receipt while offline.")
        with running(agent, options) as restarted:
            wait_for(lambda: owner.call(evidence)["state"] == "uncertain", restarted, "recovering the interrupted job")
            wait_for(lambda: status()["state"] == "online", restarted, "waiting for heartbeat after restart")
            require(status()["capabilities"] == [], "The disconnected camera was still advertised.")
            require(owner.call(route + "/jobs", "POST", command)["state"] == "uncertain",
                    "Replay dispatched the interrupted capture again.")
            drain = state / "drain"
            drain.touch()
            require(restarted.wait(timeout=10) == 0, "Station failed to drain.")
            drain.unlink()

        journal = state / f"jobs-{station}.sqlite"
        with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)) as check:
            rows = check.execute("SELECT id,acknowledged,token='' FROM dispatch").fetchall()
        require(rows == [(job["id"], 1, 1)], "Recovery did not settle exactly one protected claim.")
        owner.call(route + "/revoke", "POST")
        require(subprocess.run(agent, timeout=15, **options).returncode == 3, "Revoked credential was not fenced.")
        replacement = owner.call(STATIONS, "POST", {"name": "Replacement station"})
        subprocess.run([python, release / "connector.py", "repair", "--code-stdin"], timeout=20,
                       input=(replacement["pairingCode"] + "\n").encode(), check=True, **options)
        new_id = replacement["station"]["id"]
        with running(agent, options) as repaired:
            wait_for(lambda: status(new_id)["state"] == "online", repaired, "starting replacement station")
            require(journal.is_file() and (state / f"jobs-{new_id}.sqlite").is_file(), "Station journals crossed.")
            require(owner.call(evidence)["state"] == "uncertain", "Replacement changed earlier evidence.")
            owner.call(f"{STATIONS}/{new_id}/revoke", "POST")
            require(repaired.wait(timeout=15) == 3, "Running station ignored revocation.")
        print("Installed Windows station passed pairing, exclusive start, kill, offline receipt, restart, drain and repair.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if not WIN:
        parser.error("Run this installed-client qualification on Windows.")
    with TemporaryDirectory(prefix="bv-station-") as directory:
        qualify(Path(directory).resolve(), args.port)
