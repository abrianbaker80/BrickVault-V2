"""One minifigure bag label on the configured queue and exact 2.25 by 1.25 inch form."""

from pathlib import Path
import os

from PIL import Image, ImageDraw, ImageFont


class OutputUncertain(Exception):
    """A spool job existed, so a second print requires inspection."""


def label_image(payload, size):
    width, height = size
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    margin = round(width * 0.036)
    y = margin
    # Give the exact catalog identifier and condition priority on small media.
    fields = [
        (payload["itemNumber"], 0.14, True),
        (payload["condition"], 0.095, False),
        (payload["itemName"], 0.105, True),
    ]
    for key in ("price", "notes"):
        if payload.get(key):
            fields.append((payload[key], 0.085, False))
    for value, fraction, bold in fields:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Bag label lacks a printable field.")
        font = ImageFont.truetype(
            str(fonts / ("arialbd.ttf" if bold else "arial.ttf")), max(9, round(height * fraction))
        )
        line = ""
        available = width - 2 * margin
        for word in value.split():
            candidate = (line + " " + word).strip()
            if draw.textlength(candidate, font=font) <= available:
                line = candidate
                continue
            if line:
                draw.text((margin, y), line, font=font, fill="black", anchor="lt")
                y += font.size + 2
            line = word
            if draw.textlength(line, font=font) > available:
                raise ValueError("Label identifier or word exceeds media width.")
        if line:
            if y + font.size > height - margin:
                raise ValueError("Label content exceeds the selected media.")
            draw.text((margin, y), line, font=font, fill="black", anchor="lt")
            y += font.size + 3
    return image


def printer_dc(queue):
    import win32con as wc
    import win32gui
    import win32print
    import win32ui

    handle = win32print.OpenPrinter(queue)
    try:
        info = win32print.GetPrinter(handle, 2)
        if info["Status"] & (
            win32print.PRINTER_STATUS_OFFLINE
            | win32print.PRINTER_STATUS_PAPER_OUT
            | win32print.PRINTER_STATUS_PAUSED
            | win32print.PRINTER_STATUS_ERROR
        ):
            raise ValueError("The configured label printer needs attention.")
        port = info["pPortName"]
        forms = win32print.DeviceCapabilities(queue, port, wc.DC_PAPERSIZE)
        codes = win32print.DeviceCapabilities(queue, port, wc.DC_PAPERS)
        names = win32print.DeviceCapabilities(queue, port, wc.DC_PAPERNAMES)
        index = next(
            (i for i, s in enumerate(forms) if abs(s["x"] - 571.5) <= 1 and abs(s["y"] - 317.5) <= 1), None
        )
        if index is None:
            raise ValueError("The driver has no 2.25 by 1.25 inch paper form.")
        dm = info["pDevMode"]
        dm.FormName, dm.PaperSize = names[index], codes[index]
        dm.Orientation, dm.Copies = wc.DMORIENT_PORTRAIT, 1
        dm.Fields &= ~(wc.DM_PAPERLENGTH | wc.DM_PAPERWIDTH)
        dm.Fields |= wc.DM_FORMNAME | wc.DM_PAPERSIZE | wc.DM_ORIENTATION | wc.DM_COPIES
        if (
            win32print.DocumentProperties(0, handle, queue, dm, dm, wc.DM_IN_BUFFER | wc.DM_OUT_BUFFER) != 1
            or dm.Copies != 1
        ):
            raise ValueError("Printer rejected the requested form or copy count.")
        return win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", queue, dm))
    finally:
        win32print.ClosePrinter(handle)


def submit(queue, job_id, payload):
    import ctypes
    from ctypes import wintypes
    import win32con as wc
    from PIL import ImageWin

    class DocInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_int),
            ("lpszDocName", wintypes.LPCWSTR),
            ("lpszOutput", wintypes.LPCWSTR),
            ("lpszDatatype", wintypes.LPCWSTR),
            ("fwType", wintypes.DWORD),
        ]

    start_doc = ctypes.WinDLL("gdi32", use_last_error=True).StartDocW
    start_doc.argtypes = (wintypes.HDC, ctypes.POINTER(DocInfo))
    start_doc.restype = ctypes.c_int

    dc = printer_dc(queue)
    started = False
    try:
        width, height = (dc.GetDeviceCaps(k) for k in (wc.PHYSICALWIDTH, wc.PHYSICALHEIGHT))
        dx, dy = (dc.GetDeviceCaps(k) for k in (wc.LOGPIXELSX, wc.LOGPIXELSY))
        if abs(width / dx - 2.25) > 0.025 or abs(height / dy - 1.25) > 0.025:
            raise ValueError("The driver resolved a different media size.")
        printable = tuple(dc.GetDeviceCaps(k) for k in (wc.HORZRES, wc.VERTRES))
        if printable[0] < 0.9 * width or printable[1] < 0.85 * height:
            raise ValueError("The driver printable area is too small.")
        dib = ImageWin.Dib(label_image(payload, printable))
        doc = DocInfo(ctypes.sizeof(DocInfo), "BrickVault bag " + job_id, None, None, 0)
        spool_id = start_doc(dc.GetHandleOutput(), ctypes.byref(doc))
        if spool_id <= 0:
            raise OSError("The printer did not accept the bag label.")
        started = True
        dc.StartPage()
        dib.draw(dc.GetHandleOutput(), (0, 0, *printable))
        dc.EndPage()
        dc.EndDoc()
        return str(spool_id)
    except Exception as exc:
        if started:
            try:
                dc.AbortDoc()
            except Exception:
                pass
            raise OutputUncertain("Inspect the paper and print queue before reprinting.") from exc
        raise
    finally:
        dc.DeleteDC()
