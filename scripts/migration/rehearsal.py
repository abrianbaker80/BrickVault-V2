"""Select a local port range for a disposable migration instance."""

import secrets


def local_port(probe_listener):
    """Check all three listeners used by the foundation before initialization."""
    for _ in range(50):
        port = 20000 + secrets.randbelow(24000)
        try:
            for candidate in range(port, port + 3):
                probe_listener("127.0.0.1", candidate)
        except OSError:
            continue
        return port
    raise RuntimeError("no free local rehearsal port")
