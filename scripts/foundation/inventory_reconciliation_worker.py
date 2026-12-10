"""Owner-configured worker for requested loopback inventory reconciliations."""

import json
import subprocess
import time

from instance import DOTNET, NO_WINDOW, Instance, write_private


SETTINGS = "inventory-reconciliation-simulator.json"


def inventory_reconciliation_status(instance):
    try:
        port = json.loads((instance.path / SETTINGS).read_text(encoding="utf-8"))["simulatorPort"]
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Invalid simulator port.")
    except FileNotFoundError:
        return {"status": "disabled", "simulatorPort": None}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "invalid", "simulatorPort": None}
    return {"status": "enabled", "simulatorPort": port}


def configure_inventory_reconciliation(instance, port=None):
    from runtime import operation

    with operation(instance):
        path = instance.path / SETTINGS
        if port is None:
            path.unlink(missing_ok=True)
        else:
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError("Choose an unprivileged simulator port.")
            write_private(path, json.dumps({"simulatorPort": port}))


class InventoryReconciliationWorker:
    def __init__(self, instance, release):
        self.instance = instance
        self.release = release
        self.child = self.port = self.launched_port = None
        self.next_reload = self.next_run = 0

    def reload(self, now):
        port = inventory_reconciliation_status(self.instance)["simulatorPort"]
        if port != self.port:
            self.port = port
            self.next_run = now
        self.next_reload = now + 1

    def tick(self):
        now = time.monotonic()
        if now >= self.next_reload:
            self.reload(now)
        if self.child is not None:
            if self.child.poll() is None:
                return
            output, _ = self.child.communicate()
            if self.launched_port == self.port:
                try:
                    retry = json.loads(output)["retryAfterSeconds"] if self.child.returncode == 0 else 5
                    if type(retry) is not int or not 1 <= retry <= 3600:
                        raise ValueError("Invalid retry delay.")
                except (ValueError, KeyError, TypeError):
                    retry = 5
                self.next_run = now + retry
            self.child = None
        if self.port is None or now < self.next_run:
            return
        self.reload(now)
        if self.port is None:
            return
        self.next_run = now + 5
        try:
            self.child = subprocess.Popen(
                [DOTNET, self.release / "BrickVault.Api.dll", "collect-inventory-reconciliation", "--port", str(self.port)],
                cwd=self.release, env=Instance(self.instance.path).app_env("bv_worker"), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, creationflags=NO_WINDOW, close_fds=True,
            )
            self.launched_port = self.port
        except OSError:
            self.child = None

    def stop(self):
        from runtime import end

        if self.child is not None:
            end(self.child)
            self.child.communicate()
