"""Supervise the private TLS gateway, API and worker for a disposable or operator-owned lab."""

import base64
import hashlib
import hmac
import http.client
import contextlib
import errno
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from instance import (
    API,
    BIN,
    DOTNET,
    EXT,
    NO_WINDOW,
    Instance,
    RELEASE,
    UI,
    WIN,
    child_env,
    lan_endpoint,
    password_hash,
    write_private,
)
from inventory_reconciliation_worker import InventoryReconciliationWorker


def build():
    env = {
        **os.environ,
        "DOTNET_ROOT": str(DOTNET.parent),
        "DOTNET_NOLOGO": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
    }
    npm = shutil.which("npm.cmd" if WIN else "npm")
    if not npm:
        raise RuntimeError("Install Node 24 with npm.")
    subprocess.run([npm, "ci", "--no-fund"], cwd=UI, check=True)
    subprocess.run([npm, "run", "build"], cwd=UI, check=True)
    subprocess.run([DOTNET, "restore", "--locked-mode"], cwd=API, env=env, check=True)
    RELEASE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=RELEASE.parent) as scratch:
        stage = Path(scratch) / "release"
        subprocess.run(
            [DOTNET, "publish", "-c", "Release", "--no-restore", "-o", stage],
            cwd=API,
            env=env,
            check=True,
        )
        shutil.copytree(UI / "dist", stage / "wwwroot", dirs_exist_ok=True)
        old = Path(scratch) / "previous"
        if RELEASE.exists():
            RELEASE.rename(old)
        try:
            stage.rename(RELEASE)
        except Exception:
            if old.exists():
                old.rename(RELEASE)
            raise


def caddyfile(s):
    storage = (s.path / "caddy-store").as_posix()
    if any(c in storage for c in ['"', "\n", "\r", "{", "}"]):
        raise ValueError("Unsupported characters in private instance path.")
    lan_access = ""
    access_order = ""
    if "lanOrigin" in s.config:
        access_order = "\n    order abort before handle"
        lan_access = """
    @external not remote_ip private_ranges
    abort @external"""
    return f"""{{
    admin off
    auto_https disable_redirects
    skip_install_trust{access_order}
    # Reverse-proxy warnings can include the upstream request after private headers are added.
    log {{
        format filter {{
            wrap json
            fields {{
                request>headers delete
                request>uri delete
                headers delete
                resp_headers delete
                response>headers delete
            }}
        }}
    }}
    storage file_system {{
        root "{storage}"
    }}
    servers {{
        protocols h1 h2
    }}
}}
{s.origin} {{
    bind {s.gateway_bind}
    tls internal{lan_access}
    @ready {{
        method GET
        path /internal/ready
        remote_ip 127.0.0.1
        header Authorization "Bearer {{$BV_READY_TOKEN}}"
    }}
    handle @ready {{
        reverse_proxy 127.0.0.1:{s.port+1} {{
            header_up -Authorization
            header_up -X-BrickVault-Actor
            header_up X-BrickVault-Gateway {{$BV_GATEWAY_TOKEN}}
            header_up X-BrickVault-Readiness {{$BV_GATEWAY_TOKEN}}
        }}
    }}
    @signin {{
        method POST
        path /api/v1/session
    }}
    handle @signin {{
        header -WWW-Authenticate
        basic_auth {{
            operator {{$BV_OWNER_HASH}}
        }}
        reverse_proxy 127.0.0.1:{s.port+1} {{
            header_up -Authorization
            header_up X-BrickVault-Actor {{http.auth.user.id}}
            header_up X-BrickVault-Gateway {{$BV_GATEWAY_TOKEN}}
        }}
    }}
    @intake_agent {{
        method POST
        path /api/v1/intake-station-agent/*
    }}
    handle @intake_agent {{
        reverse_proxy 127.0.0.1:{s.port+1} {{
            header_up -X-BrickVault-Actor
            header_up -X-BrickVault-Readiness
            header_up X-BrickVault-Gateway {{$BV_GATEWAY_TOKEN}}
        }}
    }}
    handle {{
        reverse_proxy 127.0.0.1:{s.port+1} {{
            header_up -Authorization
            header_up -X-BrickVault-Actor
            header_up -X-BrickVault-Readiness
            header_up X-BrickVault-Gateway {{$BV_GATEWAY_TOKEN}}
        }}
    }}
}}
"""


@contextlib.contextmanager
def exclusive(file):
    with file.open("a+b") as f:
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        if WIN:
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def running(s):
    try:
        with exclusive(s.path / "supervisor.lock"):
            return False
    except OSError:
        return True


def launch(args, cwd, env, log):
    with log.open("ab", buffering=0) as out:
        return subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            creationflags=NO_WINDOW,
            close_fds=True,
        )


def end(proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(8)


def readiness_token(s):
    return hmac.digest(
        s.config["gateway"].encode("ascii"), b"foundation/readiness", "sha256"
    ).hex()


def start_gateway(s):
    config = s.path / "Caddyfile"
    write_private(config, caddyfile(s))
    gateway_env = {
        **child_env(),
        "BV_READY_TOKEN": readiness_token(s),
        "BV_OWNER_HASH": s.config["owner_hash"],
        "BV_GATEWAY_TOKEN": s.config["gateway"],
        "XDG_DATA_HOME": str(s.path / "caddy-data"),
        "XDG_CONFIG_HOME": str(s.path / "caddy-config"),
        "APPDATA": str(s.path / "caddy-config"),
    }
    return launch(
        [
            BIN / ("caddy" + EXT),
            "run",
            "--config",
            config,
            "--adapter",
            "caddyfile",
        ],
        s.path,
        gateway_env,
        s.path / "gateway.log",
    )


ORDER_DISCOVERY_SCHEDULE = "order-discovery-schedule.json"


def valid_order_discovery_schedule(port, seconds):
    return type(port) is int and 1024 <= port <= 65535 and type(seconds) is int and 10 <= seconds <= 86400


def order_discovery_status(s):
    config = s.path / ORDER_DISCOVERY_SCHEDULE
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
        port, seconds = data["simulatorPort"], data["intervalSeconds"]
        contents = data.get("collectContents", False)
        if not valid_order_discovery_schedule(port, seconds) or type(contents) is not bool:
            raise ValueError("Invalid schedule")
    except FileNotFoundError:
        return {"status": "disabled", "simulatorPort": None, "intervalSeconds": None, "collectContents": False}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "invalid", "simulatorPort": None, "intervalSeconds": None, "collectContents": False}
    return {"status": "enabled", "simulatorPort": port, "intervalSeconds": seconds, "collectContents": contents}


def configure_order_discovery(s, port=None, seconds=None, collect_contents=False):
    with operation(s):
        config = s.path / ORDER_DISCOVERY_SCHEDULE
        if port is None:
            config.unlink(missing_ok=True)
        else:
            write_private(config, json.dumps({"simulatorPort": port, "intervalSeconds": seconds, "collectContents": collect_contents}))


class OrderDiscoveryScheduler:
    """Supervise a separate due-check collector without blocking the application or worker."""

    def __init__(self, instance, release, dll):
        self.instance = instance
        self.release = release
        self.dll = dll
        self.child = self.schedule = self.launched = None
        self.next_reload = self.next_check = 0
        self.invalid = False

    def reload(self, now):
        self.next_reload = now + 1
        config = order_discovery_status(self.instance)
        invalid = config["status"] == "invalid"
        if invalid and not self.invalid:
            print("Order discovery scheduling paused due to invalid configuration.", file=sys.stderr, flush=True)
        self.invalid = invalid
        schedule = (config["simulatorPort"], config["intervalSeconds"], config["collectContents"]) if config["status"] == "enabled" else None
        if schedule != self.schedule:
            self.schedule = schedule
            self.next_check = now

    def tick(self):
        now = time.monotonic()
        if now >= self.next_reload:
            self.reload(now)
        if self.child is not None:
            if self.child.poll() is None:
                return
            output, _ = self.child.communicate()
            exit_code = self.child.returncode
            self.child = None
            if self.launched == self.schedule:
                _, seconds, _ = self.schedule
                try:
                    if exit_code != 0:
                        raise ValueError("Collector failed")
                    retry = json.loads(output)["retryAfterSeconds"]
                    if type(retry) is not int or not 1 <= retry <= seconds:
                        raise ValueError("Invalid retry interval")
                except (ValueError, TypeError, KeyError):
                    print("Order discovery due check failed. Retrying at the configured interval.", file=sys.stderr, flush=True)
                    retry = seconds
                self.next_check = now + retry
        if self.schedule is None or now < self.next_check:
            return
        self.reload(now)
        if self.schedule is None:
            return
        port, seconds, contents = self.schedule
        action = "collect-orders-if-due" if contents else "discover-orders-if-due"
        try:
            self.child = subprocess.Popen(
                [DOTNET, self.dll, action, "--port", str(port), "--interval-seconds", str(seconds)],
                cwd=self.release, env=self.instance.app_env("bv_worker"), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, creationflags=NO_WINDOW, close_fds=True,
            )
        except OSError:
            print("Order discovery collector could not start. Retrying at the configured interval.", file=sys.stderr, flush=True)
            self.next_check = now + seconds
        else:
            self.launched = self.schedule

    def stop(self):
        if self.child is not None:
            end(self.child)
            self.child.communicate()


def supervise(s):
    from publication_worker import PublicationWorker

    with exclusive(s.path / "supervisor.lock"):
        stopfile = s.path / "stop.request"
        stopfile.unlink(missing_ok=True)

        def request_stop(*_):
            stopfile.touch()

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        api = worker = gateway = scheduler = reconciliation = publisher = None
        try:
            s.pg_start()
            release = s.path / "release"
            dll = release / "BrickVault.Api.dll"
            api = launch(
                [DOTNET, dll, "serve"], release, s.app_env("bv_api"), s.path / "api.log"
            )

            def start_worker():
                return launch(
                    [DOTNET, dll, "worker"],
                    release,
                    s.app_env("bv_worker"),
                    s.path / "worker.log",
                )

            worker = start_worker()
            gateway = start_gateway(s)
            scheduler = OrderDiscoveryScheduler(s, release, dll)
            reconciliation = InventoryReconciliationWorker(s, release)
            publisher = PublicationWorker(s, release)
            while not stopfile.exists():
                if api.poll() is not None or gateway.poll() is not None:
                    raise RuntimeError(
                        "An application or gateway process exited; inspect the private service logs."
                    )
                if (s.path / "pause-worker").exists():
                    end(worker)
                    worker = None
                elif not worker or worker.poll() is not None:
                    worker = start_worker()
                scheduler.tick()
                reconciliation.tick()
                publisher.tick()
                time.sleep(0.15)
        finally:
            if reconciliation is not None:
                reconciliation.stop()
            if scheduler is not None:
                scheduler.stop()
            if publisher is not None:
                publisher.stop()
            end(gateway)
            end(api)
            end(worker)
            s.pg_stop()
            stopfile.unlink(missing_ok=True)


def ready(s):
    try:
        context = ssl.create_default_context(cafile=str(s.ca))
        host = urlsplit(s.origin).hostname
        # Verify the canonical TLS name while dialing the local gateway directly.
        with socket.create_connection(("127.0.0.1", s.port), timeout=3) as sock:
            with context.wrap_socket(sock, server_hostname=host) as tls:
                connection = http.client.HTTPConnection(host, s.port, timeout=3)
                connection.sock = tls
                try:
                    connection.request(
                        "GET",
                        "/internal/ready",
                        headers={"Authorization": "Bearer " + readiness_token(s)},
                    )
                    with connection.getresponse() as response:
                        return response.status == 204
                finally:
                    connection.close()
    except (OSError, ValueError, http.client.HTTPException):
        return False


def _start(s):
    proc = None
    if not running(s):
        with (s.path / "supervisor.log").open("ab") as out:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    Path(__file__).with_name("manage.py"),
                    "supervise",
                    "--state",
                    s.path,
                ],
                env=child_env(),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                close_fds=True,
                creationflags=NO_WINDOW,
                start_new_session=not WIN,
            )
    for _ in range(160):
        if proc and proc.poll() is not None:
            raise RuntimeError(
                "Foundation failed to start. Inspect supervisor.log, api.log, worker.log and gateway.log in the private state directory."
            )
        if running(s) and ready(s):
            return
        time.sleep(0.25)
    raise RuntimeError("Private foundation did not become ready.")


def stop_supervisor(s):
    """Request shutdown and wait for the supervisor to exit under the caller's operation lease."""
    if running(s):
        (s.path / "stop.request").touch()
        for _ in range(160):
            if not running(s):
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("Timed out waiting for private foundation to stop.")


def _stop(s):
    stop_supervisor(s)
    s.pg_stop()


@contextlib.contextmanager
def operator_lease(path, *, shared=False):
    """Keep manual transports on one instance selection while allowing native workers to compete."""
    # Both platforms allow locking past EOF, so opening the lease never needs an initialization write.
    with path.open("a+b") as lease:
        if WIN:
            import ctypes
            from ctypes import wintypes
            import msvcrt

            class Overlapped(ctypes.Structure):
                _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                            ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD), ("event", wintypes.HANDLE)]

            lock = ctypes.WinDLL("kernel32", use_last_error=True).LockFileEx
            lock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                             ctypes.POINTER(Overlapped)]
            lock.restype = wintypes.BOOL
            fail_immediately, exclusive_lock, lock_violation = 1, 2, 33
            flags = fail_immediately if shared else fail_immediately | exclusive_lock
            if not lock(msvcrt.get_osfhandle(lease.fileno()), flags, 0, 1, 0, ctypes.byref(Overlapped())):
                failure = ctypes.get_last_error()
                if failure == lock_violation:
                    raise BlockingIOError(errno.EAGAIN, "The operator lease is in use.")
                raise ctypes.WinError(failure)
        else:
            import fcntl

            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(lease, mode | fcntl.LOCK_NB)
        yield


def enter_operator_lease(stack, path, shared, deadline):
    while True:
        try:
            stack.enter_context(operator_lease(path, shared=shared))
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise RuntimeError("Another foundation operation is still in progress.") from None
            time.sleep(0.1)


@contextlib.contextmanager
def operation(s, *, shared=False, wait=True):
    """Serialize lifecycle transitions and fence manual transports against database selection."""
    deadline = time.monotonic() + (120 if wait else 0)
    with contextlib.ExitStack() as stack:
        # A lifecycle contender closes entry before draining existing readers. A transport
        # only holds the entry lease until its shared operational lease has been acquired.
        with contextlib.ExitStack() as entry:
            enter_operator_lease(entry if shared else stack, s.path / "operator-entry.lock", shared, deadline)
            enter_operator_lease(stack, s.path / "operator.lock", shared, deadline)
        current = Instance(s.path)
        s.config, s.database = current.config, current.database
        pending = s.path / "owner-login.next"
        if not shared and pending.exists():
            if hashlib.sha256(pending.read_bytes()).hexdigest() == s.config.get("loginDigest"):
                os.replace(pending, s.path / "owner-login.txt")
            else:
                pending.unlink()
        yield


def start(s):
    with operation(s):
        _start(s)


def stop(s):
    with operation(s):
        _stop(s)


def configure_lan(s, origin):
    lan_endpoint(origin, s.port)
    with operation(s), exclusive(s.path / "supervisor.lock"):
        s.config["lanOrigin"] = origin
        s.save()


def rotate(s):
    with operation(s):
        was_running = running(s)
        if was_running:
            _stop(s)
        owner = secrets.token_urlsafe(24)
        staged = s.path / "owner-login.next"
        write_private(staged, "operator\n" + owner + "\n")
        s.config["owner_hash"] = password_hash(owner)
        s.config["session"] = base64.b64encode(os.urandom(32)).decode()
        s.config["gateway"] = secrets.token_urlsafe(40)
        s.config["loginDigest"] = hashlib.sha256(staged.read_bytes()).hexdigest()
        s.save()
        os.replace(staged, s.path / "owner-login.txt")
        if was_running:
            _start(s)
