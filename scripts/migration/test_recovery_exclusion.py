"""Real interprocess locks around a fictional supervisor and database."""

from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from recovery_exclusion import frozen_source


FOUNDATION = Path(__file__).resolve().parents[1] / "foundation"
with patch.object(sys, "path", [str(FOUNDATION), *sys.path]):
    from instance import Instance, NO_WINDOW
    import manage
    import runtime


# Exercise the entry points from a second process, even on platforms where
# locks can behave differently between two handles in the same process.
PROBE = """
import errno
import json
import sys
sys.path.insert(0, sys.argv[1])
from instance import Instance
from runtime import exclusive, operation
lab = Instance(sys.argv[2])
admitted = []
for shared in (False, True):
    try:
        with operation(lab, wait=False, shared=shared):
            admitted.append('transport' if shared else 'lifecycle')
    except RuntimeError as exc:
        if not str(exc).startswith('Another foundation operation'):
            raise
try:
    with exclusive(lab.path / 'supervisor.lock'):
        admitted.append('supervisor')
except OSError as exc:
    if exc.errno not in (errno.EACCES, errno.EAGAIN):
        raise
print(json.dumps(admitted))
"""


class RecoveryExclusionTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.config = dict(format=1, port=25555, id=str(uuid4()), database="bv_m2_primary")
        self.write_config()
        self.lab = Instance(self.path)
        self.lab.cluster.mkdir()
        self.pid = self.lab.cluster / "postmaster.pid"
        self.supervisor = self.enterContext(ExitStack())
        self.ready = self.enterContext(patch.object(runtime, "ready", return_value=True))
        # Exercise the real stop request and wait loop. The fictional supervisor
        # releases its lock in response to the first polling delay.
        self.clock = self.enterContext(patch.object(runtime, "time", wraps=time))
        self.clock.sleep.side_effect = self.shutdown
        self.pg_start = self.enterContext(patch.object(Instance, "pg_start"))
        self.pg_stop = self.enterContext(patch.object(Instance, "pg_stop"))

    def write_config(self, **changes):
        (self.path / "instance.json").write_text(json.dumps(dict(self.config, **changes)), encoding="utf-8")

    def supervise(self):
        self.supervisor.enter_context(runtime.exclusive(self.path / "supervisor.lock"))

    def shutdown(self, _):
        request = self.path / "stop.request"
        self.assertTrue(request.is_file())
        request.unlink()
        self.supervisor.close()

    def contenders(self):
        result = subprocess.run([sys.executable, "-I", "-B", "-c", PROBE, str(FOUNDATION), str(self.path)],
                                check=True, capture_output=True, timeout=15, creationflags=NO_WINDOW)
        return json.loads(result.stdout)

    def test_block_lifecycle_transport_and_supervisor_until_both_reads_complete(self):
        self.supervise()

        def shutdown(delay):
            self.assertEqual(self.contenders(), [])
            self.shutdown(delay)

        self.clock.sleep.side_effect = shutdown
        with patch("recovery_exclusion.capture", side_effect=["before", "after"]):
            with frozen_source(self.lab) as source:
                self.assertEqual(source.sample(), "before")
                self.assertEqual(self.contenders(), [])
                self.assertEqual(source.sample(), "after")
                self.assertEqual(self.contenders(), [])
        self.assertEqual(self.contenders(), ["lifecycle", "transport", "supervisor"])
        with self.assertRaises(ValueError):
            source.sample()
        self.assertEqual(self.pg_start.call_count, 2)
        self.assertEqual(self.pg_stop.call_count, 2)

    def test_error_stops_owned_database_and_releases_both_leases(self):
        self.supervise()
        with self.assertRaisesRegex(RuntimeError, "backup failed"):
            with frozen_source(self.lab) as source, source.database():
                self.assertEqual(self.contenders(), [])
                raise RuntimeError("backup failed")
        self.pg_stop.assert_called_once()
        self.assertEqual(self.contenders(), ["lifecycle", "transport", "supervisor"])

    def test_active_transport_refuses_shutdown_without_waiting(self):
        self.supervise()
        with runtime.operation(self.lab, shared=True), self.assertRaisesRegex(RuntimeError, "Another foundation"):
            with frozen_source(self.lab):
                self.fail("admitted concurrent recovery")
        self.clock.sleep.assert_not_called()
        self.pg_start.assert_not_called()

    def test_selection_change_during_lease_acquisition_cannot_retarget_shutdown(self):
        self.supervise()
        operation = runtime.operation
        for change in (dict(id=str(uuid4())), dict(database="bv_m2_other"), dict(workspaceId=str(uuid4())),
                       dict(port=25565)):
            self.write_config()

            def switch(instance, **kwargs):
                self.write_config(**change)
                return operation(instance, **kwargs)

            with self.subTest(change=change), patch.object(runtime, "operation", switch), self.assertRaises(ValueError):
                with frozen_source(self.lab):
                    self.fail("admitted a different instance")
            self.assertEqual(self.lab.config, self.config)
        self.clock.sleep.assert_not_called()
        self.pg_start.assert_not_called()

    def test_never_stop_standalone_postmaster_or_unverified_supervisor(self):
        self.pid.touch()
        with self.assertRaises(ValueError):
            with frozen_source(self.lab):
                self.fail("borrowed a standalone postmaster")
        self.supervise()
        self.ready.return_value = False
        with self.assertRaises(ValueError):
            with frozen_source(self.lab):
                self.fail("stopped an unverified supervisor")
        self.clock.sleep.assert_not_called()
        self.pg_start.assert_not_called()
        self.pg_stop.assert_not_called()

    def test_ordinary_stop_still_cleans_up_the_database(self):
        self.supervise()
        runtime.stop(self.lab)
        self.clock.sleep.assert_called_once()
        self.pg_stop.assert_called_once()

    def test_postmaster_appearing_on_supervisor_exit_is_left_untouched(self):
        self.supervise()

        def replaced(delay):
            self.shutdown(delay)
            self.pid.touch()

        self.clock.sleep.side_effect = replaced
        with self.assertRaises(ValueError):
            with frozen_source(self.lab):
                self.fail("database remained active after shutdown")
        self.assertTrue(self.pid.is_file())
        self.pg_start.assert_not_called()
        self.pg_stop.assert_not_called()
        self.assertEqual(self.contenders(), ["lifecycle", "transport", "supervisor"])

    def test_order_hint_uses_the_transport_lease_and_original_worker_arguments(self):
        self.supervise()
        hint = str(uuid4())
        args = ["manage.py", "hint-simulated-order", "--state", str(self.path), "--order-id", "123", "--hint-id", hint]
        with patch.object(sys, "argv", args), patch.object(Instance, "app_env", return_value={}) as env, \
                patch.object(manage, "execute", return_value="saved") as execute:
            with frozen_source(self.lab), patch.object(self.clock, "monotonic", side_effect=[0, 121]), \
                    self.assertRaisesRegex(RuntimeError, "Another foundation"):
                manage.main()
            execute.assert_not_called()
            env.assert_not_called()
            with patch("builtins.print") as output:
                manage.main()
            output.assert_called_once_with("saved")
            env.assert_called_once_with("bv_worker")
            release = self.lab.path / "release"
            execute.assert_called_once_with([manage.DOTNET, release / "BrickVault.Api.dll", "hint-simulated-order",
                                             "--order-id", "123", "--hint-id", hint], env={}, cwd=release)

    def test_unexpected_postmaster_between_samples_is_never_adopted(self):
        self.supervise()
        with self.assertRaises(ValueError):
            with frozen_source(self.lab) as source:
                self.pid.touch()
                source.sample()
        self.pg_start.assert_not_called()
        self.pg_stop.assert_not_called()
