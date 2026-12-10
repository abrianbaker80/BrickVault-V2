"""Opt-in supervisor for the loopback publication queue."""

import json
import subprocess
import time
import uuid

from instance import DOTNET, NO_WINDOW, Instance, execute, write_private


SETTINGS = "publication-simulator.json"


def publication_status(instance):
    try:
        settings = json.loads((instance.path / SETTINGS).read_text(encoding="utf-8"))
        generation = instance.config.get("publicationRecovery", {}).get("generation")
        if settings.get("generation") != generation:
            return {"status": "restore-review", "simulatorPort": None}
        port = settings["simulatorPort"]
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Invalid simulator port")
    except FileNotFoundError:
        recovery = instance.config.get("publicationRecovery", {})
        return {"status": "restore-review" if recovery and "proof" not in recovery else "disabled", "simulatorPort": None}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "invalid", "simulatorPort": None}
    return {"status": "enabled", "simulatorPort": port}


def configure_publication(instance, port=None):
    from runtime import operation

    with operation(instance):
        settings = instance.path / SETTINGS
        if port is None:
            settings.unlink(missing_ok=True)
        else:
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError("Choose an unprivileged simulator port.")
            current = Instance(instance.path)
            recovery = current.config.get("publicationRecovery")
            commissioned = current.config.get("publicationStoreId")
            if recovery is not None and commissioned is None:
                raise ValueError("Qualify the restored publisher to record its commissioned simulator before enabling it.")
            identity = str(uuid.UUID(execute([DOTNET, current.path / "release/BrickVault.Api.dll", "identify-publication-simulator",
                                              "--port", str(port)], env=current.app_env("bv_worker"), cwd=current.path / "release")))
            if commissioned is not None and commissioned != identity:
                raise ValueError("The simulator does not match the store previously commissioned for this instance.")
            target = {"simulatorPort": port, "storeId": identity}
            if recovery is not None:
                proof = recovery.get("proof")
                if not proof or proof["simulatorPort"] != port or proof["storeId"] != identity:
                    raise ValueError("Qualify the restored publisher for this simulator before enabling it.")
                target["generation"] = recovery["generation"]
            current.config["publicationStoreId"] = identity
            current.save()
            write_private(settings, json.dumps(target))


def qualify_restored_publisher(instance, port, reason):
    from runtime import operation

    with operation(instance):
        current = Instance(instance.path)
        recovery = current.config.get("publicationRecovery")
        if not recovery or (current.path / SETTINGS).exists():
            raise ValueError("Choose a restored instance with simulator publication disabled.")
        store = current.config.get("publicationStoreId")
        if store is None and recovery.get("commissioningAllowed") is not True:
            raise ValueError("Historical simulator identity is unavailable. Restore a point with commissioning evidence or use the retained matching instance.")
        env = current.app_env("bv_worker")
        env["BV_PUBLICATION_RECOVERY_REASON"] = reason
        result = execute([DOTNET, current.path / "release/BrickVault.Api.dll", "qualify-restored-publisher",
                          "--port", str(port)], env=env, cwd=current.path / "release")
        proof = json.loads(result)
        if proof.get("generation") != recovery["generation"]:
            raise ValueError("Recovery proof does not identify this restore.")
        identity = str(uuid.UUID(proof["storeId"]))
        if store is not None and store != identity:
            raise ValueError("Recovery proof does not match the commissioned simulator.")
        recovery["proof"] = {**proof, "simulatorPort": port, "reason": reason}
        recovery["commissioningAllowed"] = False
        current.config["publicationStoreId"] = identity
        current.save()


class PublicationWorker:
    def __init__(self, instance, release):
        self.instance = instance
        self.release = release
        self.child = None
        self.port = None
        self.next_read = self.next_run = 0

    def tick(self):
        now = time.monotonic()
        if now >= self.next_read:
            port = publication_status(self.instance)["simulatorPort"]
            if port != self.port:
                self.port = port
                self.next_run = now
            self.next_read = now + 1
        if self.child is not None:
            if self.child.poll() is None:
                return
            output, _ = self.child.communicate()
            retry = 5
            if self.child.returncode == 0:
                try:
                    value = json.loads(output)["retryAfterSeconds"]
                    if type(value) is int and 1 <= value <= 3600:
                        retry = value
                except (ValueError, KeyError, TypeError):
                    pass
            self.next_run = now + retry
            self.child = None
        if self.port is None or now < self.next_run:
            return
        self.next_run = now + 5
        try:
            self.child = subprocess.Popen(
                [DOTNET, self.release / "BrickVault.Api.dll", "publish-simulator", "--port", str(self.port)],
                cwd=self.release, env={**self.instance.app_env("bv_worker"),
                                       "BV_PUBLICATION_CONFIG": str(self.instance.path / SETTINGS)}, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, creationflags=NO_WINDOW, close_fds=True,
            )
        except OSError:
            # The supervisor remains available; a scheduled cycle can retry starting the scoped child.
            self.child = None

    def stop(self):
        from runtime import end

        if self.child is not None:
            end(self.child)
            self.child.communicate()
