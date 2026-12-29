"""Keep the disposable source stopped while a recovery target is in use."""

from contextlib import contextmanager

from effect_boundary import capture
from values import require


def _selection(lab):
    require(lab.gateway_bind == "127.0.0.1" and lab.port == lab.config["port"])
    return lab.config["id"], lab.config.get("workspaceId"), lab.database, lab.port


class _StoppedSource:
    def __init__(self, lab):
        self.lab = lab
        self.selection = _selection(lab)
        self.active = True

    def check(self):
        from instance import Instance

        require(self.active and _selection(Instance(self.lab.path)) == self.selection)
        # pg_start reuses an existing postmaster. Never borrow or stop one.
        require(not (self.lab.cluster / "postmaster.pid").exists())

    @contextmanager
    def database(self):
        self.check()
        self.lab.pg_start()
        try:
            yield self.lab
        finally:
            self.lab.pg_stop()
        self.check()

    def sample(self):
        with self.database() as lab:
            return capture(lab)


@contextmanager
def frozen_source(lab):
    """Exclude starts and manual transports from managed shutdown through final readback."""
    from instance import Instance
    from runtime import exclusive, operation, ready, running, stop_supervisor

    # operation reloads the instance selection. Pin the caller's identity first
    # and use a separate handle so a stale caller cannot retarget the shutdown.
    expected = _selection(lab)
    current = Instance(lab.path)
    require(_selection(current) == expected)
    with operation(current, wait=False):
        require(_selection(current) == expected)
        require(running(current) and ready(current))
        stop_supervisor(current)
        # Take the supervisor's own lease before any PostgreSQL-only access.
        # running() would observe this lock as a running service.
        with exclusive(current.path / "supervisor.lock"):
            source = _StoppedSource(current)
            try:
                source.check()
                yield source
                source.check()
            finally:
                source.active = False
