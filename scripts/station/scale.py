"""Read a bound serial counting scale. All observations must be fresh for this command."""

from collections import deque
from decimal import Decimal, InvalidOperation
import re
import time

# Indicators commonly emit ST,GS, +12.345 g. Bare numbers are accepted only
# when the installer has separately confirmed the instrument is in grams.
LINE = re.compile(
    r"(?:(ST|US|OL)\s*,\s*(?:GS|NT)\s*,\s*)?([+-]?\s*\d{1,8}(?:\.\d{1,6})?)\s*(g|kg|oz|lb)?", re.I
)
GRAMS = {"g": Decimal(1), "kg": Decimal(1000), "oz": Decimal("28.349523125"), "lb": Decimal("453.59237")}


def reading(raw, unitless_grams):
    try:
        match = LINE.fullmatch(raw.decode("ascii").strip())
        if not match:
            return None
        status, quantity, unit = match.groups()
        if status and status.upper() != "ST":
            return None
        if unit is None and not unitless_grams:
            return None
        return Decimal(quantity.replace(" ", "")) * GRAMS[(unit or "g").lower()]
    except (UnicodeError, InvalidOperation):
        return None


def connected_port(identity):
    from serial.tools.list_ports import comports

    # Match the installed hardware identity, never its position in a list or
    # another device which was subsequently assigned the previous COM number.
    ports = [port.device for port in comports() if port.hwid == identity and identity not in ("", "n/a")]
    return ports[0] if len(ports) == 1 else None


def stable_grams(device, unitless_grams):
    values = deque(maxlen=10)
    deadline = time.monotonic() + 7
    device.reset_input_buffer()
    while time.monotonic() < deadline:
        raw = device.read_until(b"\n", size=96)
        value = reading(raw, unitless_grams) if raw.endswith(b"\n") else None
        if value is None:
            values.clear()
            continue
        values.append((time.monotonic(), value))
        if len(values) != values.maxlen:
            continue
        weights = [entry[1] for entry in values]
        if values[-1][0] - values[0][0] >= 0.2 and max(weights) - min(weights) <= Decimal("0.1"):
            return (sum(weights) / len(weights)).quantize(Decimal(".001"))
    raise ValueError("No fresh stable weight from the configured scale.")


class CountingScale:
    def __init__(self, settings):
        self.settings = settings
        self.device = self.zero = None

    def disconnect(self):
        self.zero = None
        if self.device:
            self.device.close()
            self.device = None

    def present(self):
        port = connected_port(self.settings["identity"])
        if self.device:
            try:
                if port != self.device.port:
                    self.disconnect()
                else:
                    self.device.in_waiting  # Check the existing handle across unplug/reconnect.
            except OSError:
                self.disconnect()
        return port is not None

    def measure(self, tare):
        import serial

        if tare:
            self.disconnect()
            port = connected_port(self.settings["identity"])
            if not port:
                raise ValueError("Configured scale unavailable.")
            self.device = serial.Serial(port, 9600, timeout=0.3, write_timeout=0.3)
        if self.device is None or (not tare and self.zero is None):
            raise ValueError("Tare the connected scale before sampling.")
        try:
            value = stable_grams(self.device, self.settings["unitlessGrams"])
        except Exception:
            self.disconnect()
            raise
        if tare:
            self.zero = value
        return value - self.zero
