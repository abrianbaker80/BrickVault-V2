"""Select a local port range for a disposable migration instance."""

from pathlib import Path
import re
import secrets
import sys


_BASE_PORTS = range(20000, 44000)
_LINUX_EPHEMERAL_RANGE = Path("/proc/sys/net/ipv4/ip_local_port_range")


def _ephemeral_range():
    try:
        raw = _LINUX_EPHEMERAL_RANGE.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        raise RuntimeError("Cannot read the Linux ephemeral TCP port range.") from None
    match = re.fullmatch(r"([0-9]{1,5})\s+([0-9]{1,5})", raw.strip(), flags=re.ASCII)
    if match:
        low, high = map(int, match.groups())
        if 1 <= low <= high <= 65535:
            return low, high
    raise RuntimeError("Invalid Linux ephemeral TCP port range.")


def local_port(probe_listener):
    """Check all three listeners used by the foundation before initialization."""
    lower, upper = _BASE_PORTS, range(0)
    if sys.platform == "linux":
        low, high = _ephemeral_range()
        # The lowest ephemeral port cannot be the last port of the triple.
        lower = range(_BASE_PORTS.start, min(_BASE_PORTS.stop, low - 2))
        upper = range(max(_BASE_PORTS.start, high + 1), _BASE_PORTS.stop)
    eligible = len(lower) + len(upper)
    if not eligible:
        raise RuntimeError("No rehearsal port triple fits outside the Linux ephemeral TCP port range.")
    for _ in range(50):
        draw = secrets.randbelow(eligible)
        port = lower[draw] if draw < len(lower) else upper[draw - len(lower)]
        try:
            for candidate in range(port, port + 3):
                probe_listener("127.0.0.1", candidate)
        except OSError:
            continue
        return port
    raise RuntimeError("no free local rehearsal port")
