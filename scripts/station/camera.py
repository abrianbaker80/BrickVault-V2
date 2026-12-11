"""DirectShow device identity and a single, explicitly requested recognition capture."""

import hashlib
import json
import math
import re
import subprocess

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RECOGNITION_URL = "https://api.brickognize.com/predict/"


def list_cameras(ffmpeg):
    found = subprocess.run(
        [ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=HIDDEN,
        timeout=10,
    )
    devices = {}
    pending = None
    for line in found.stderr.decode("utf-8", "replace").splitlines():
        item = re.search(r'\]\s+"(.+)"\s+\((video|audio|none)\)\s*$', line)
        if item:
            pending = item[1] if item[2] == "video" else None
            continue
        alt = re.search(r'Alternative name "([^"]+)"', line)
        if alt and pending:
            path = alt[1]
            devices[hashlib.sha256(path.encode()).hexdigest()] = (pending, path)
            pending = None
    return devices


def capture(settings):
    ffmpeg = settings["ffmpeg"]
    entry = list_cameras(ffmpeg).get(settings["identity"])
    if not entry:
        raise ValueError("The selected camera is disconnected.")
    result = subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "dshow",
            "-i",
            "video=" + entry[1],
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-vf",
            "scale=1600:1600:force_original_aspect_ratio=decrease",
            "-f",
            "image2pipe",
            "-c:v",
            "mjpeg",
            "-q:v",
            "3",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=HIDDEN,
        timeout=9,
    )
    image = result.stdout
    if (
        result.returncode
        or not image.startswith(b"\xff\xd8")
        or not image.endswith(b"\xff\xd9")
        or len(image) > 8 * 1024 * 1024
    ):
        raise ValueError("Camera returned no usable JPEG.")
    return image


def score(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1


def colors(result):
    colors = result.get("colors") or []
    valid_colors = [
        row
        for row in colors
        if isinstance(row, dict)
        and isinstance(row.get("name"), str)
        and 0 < len(row["name"]) <= 100
        and score(row.get("score"))
    ]
    return [
        {"name": row["name"], "confidence": row["score"]}
        for row in sorted(valid_colors, key=lambda row: row["score"], reverse=True)[:5]
    ]


def candidates(result):
    types = {"part": "part", "set": "set", "fig": "minifig"}
    rows = []
    ranked_colors = colors(result)
    best_color = ranked_colors[0]["name"] if ranked_colors else None
    for row in result["items"][:8]:
        if not isinstance(row, dict) or row.get("type") not in types or not score(row.get("score")):
            continue
        number, name = row.get("id"), row.get("name")
        if not isinstance(number, str) or not re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", number):
            continue
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 160:
            continue
        rows.append(
            dict(
                itemType=types[row["type"]],
                itemNumber=number,
                name=name.strip(),
                colorName=best_color if row["type"] == "part" else None,
                confidence=row["score"],
            )
        )
    return rows


def recognize(image):
    import requests

    with requests.Session() as session:
        session.trust_env = False
        with session.post(
            RECOGNITION_URL,
            params={"predict_color": "true", "top_k_items": 8},
            timeout=(3, 12),
            files={"query_image": ("part.jpg", image, "image/jpeg")},
            stream=True,
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise ValueError("Recognition is temporarily unavailable.")
            body = bytearray()
            for chunk in response.iter_content(8192):
                body.extend(chunk)
                if len(body) > 256 * 1024:
                    raise ValueError("Recognition response exceeded the limit.")
    result = json.loads(body)
    return {"candidates": candidates(result), "colors": colors(result)}
