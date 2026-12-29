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


class NoStableReading(ValueError):
    def __init__(self, reports, parsed):
        self.reports = reports
        self.parsed = parsed
        super().__init__(f"No stable weight after {reports} complete reports and {parsed} usable values.")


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


def port_identity(port):
    if port.vid is not None and port.pid is not None and port.serial_number:
        return f"usb:{port.vid:04x}:{port.pid:04x}:{port.serial_number}"
    return port.hwid if port.hwid not in (None, "", "n/a") else None


def connected_port(identity):
    from serial.tools.list_ports import comports

    # Match the installed hardware identity, never its position in a list or
    # another device which was subsequently assigned the previous COM number.
    ports = [port.device for port in comports() if identity and port_identity(port) == identity]
    return ports[0] if len(ports) == 1 else None


def frames(device, deadline):
    frame = bytearray()
    # Resetting the input buffer may cut a report in half. Start at the next
    # delimiter and drop any overlong report, including its numeric suffix.
    discard = True
    device.reset_input_buffer()
    while time.monotonic() < deadline:
        for byte in device.read(max(1, min(device.in_waiting, 128))):
            if byte in (10, 13):
                if frame or discard:
                    yield None if discard else bytes(frame)
                frame.clear()
                discard = False
            elif not discard:
                if len(frame) >= 96:
                    discard = True
                else:
                    frame.append(byte)


def stable_grams(device, unitless_grams):
    values = deque()
    reports = parsed = 0
    for raw in frames(device, time.monotonic() + 7):
        value = reading(raw, unitless_grams) if raw is not None else None
        reports += raw is not None
        if value is None:
            values.clear()
            continue
        parsed += 1
        timestamp = time.monotonic()
        if values and timestamp - values[-1][0] > 1:
            values.clear()
        values.append((timestamp, value))
        # Keep at least ten readings and enough earlier reports to cover 200 ms.
        # At high rates the last ten reports alone cannot establish stability.
        while len(values) > 10 and timestamp - values[1][0] >= 0.2:
            values.popleft()
        if len(values) < 10 or timestamp - values[0][0] < 0.2:
            continue
        weights = [entry[1] for entry in values]
        if max(weights) - min(weights) <= Decimal("0.1"):
            return (sum(weights) / len(weights)).quantize(Decimal(".001"))
    raise NoStableReading(reports, parsed)


class CountingScale:
    def __init__(self, settings):
        self.settings = settings
        self.device = self.zero = self.tare_job_id = None

    def disconnect(self):
        self.zero = self.tare_job_id = None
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

    def measure(self, tare, tare_job_id):
        import serial

        if tare:
            self.disconnect()
            port = connected_port(self.settings["identity"])
            if not port:
                raise ValueError("Configured scale unavailable.")
            self.device = serial.Serial(port, 9600, timeout=0.3, write_timeout=0.3)
        if self.device is None or (not tare and (self.zero is None or self.tare_job_id != tare_job_id)):
            raise ValueError("Tare the connected scale before sampling.")
        try:
            value = stable_grams(self.device, self.settings["unitlessGrams"])
        except Exception:
            self.disconnect()
            raise
        if tare:
            self.zero = value
            self.tare_job_id = tare_job_id
        net = value - self.zero
        if abs(net) > Decimal(100000):
            raise ValueError("Weight is outside the supported counting-scale range.")
        return net
