"""Local data-URI images only. Glimmer tower ABI after QEngine features/vision_glimmer.py
(licenses/QEngine.txt). Never open a URL or a path supplied by the client.
"""
import base64
from dataclasses import dataclass
import hashlib
import io
import re
import struct

from .native import I, S, U

@dataclass(frozen=True)
class Image:
    width: int
    height: int
    pixels: bytes
    key: bytes


def extract(messages, enabled):
    result = []
    for m in messages:
        parts = m.get("content")
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                raise ValueError("Malformed content part")
            if part["type"] in ("text", "input_text", "output_text"):
                continue
            if not enabled or part["type"] not in ("image_url", "input_image"):
                raise ValueError("This profile cannot process that media type")
            if len(result) >= 8:
                raise ValueError("At most eight images")
            url = part["image_url"]
            if isinstance(url, dict):
                url = url["url"]
            if not isinstance(url, str):
                raise ValueError("Missing image data")
            head, _, encoded = url.partition(",")
            if not re.fullmatch("data:image/(png|jpeg|jpg|gif|webp|bmp);base64", head) or len(encoded) > 12_000_000:
                raise ValueError("Expected a small inline image")
            from PIL import Image as PILImage
            raw = base64.b64decode(encoded, validate=True)
            try:
                with PILImage.open(io.BytesIO(raw), formats=("PNG","JPEG","GIF","WEBP","BMP")) as image:
                    w, h = image.size
                    if not 0 < w * h <= 8_000_000 or w*h + sum(i.width*i.height for i in result) > 16_000_000:
                        raise ValueError("Pixel budget exceeded")
                    pixels = image.convert("RGB").tobytes()
                    key = hashlib.sha256(struct.pack("<II", w, h) + pixels).digest()
                    result.append(Image(w, h, pixels, key))
            except (OSError, PILImage.DecompressionBombError) as error:
                raise ValueError("Invalid image") from error
    return result


def expand(session, tok, ids, images):
    pad, start, end = (tok.token_to_id(f"<|{name}|>") for name in ("patch", "image_start", "image_end"))
    if ids.count(pad) != len(images):
        raise ValueError("Image placeholder mismatch")
    result, it = [], iter(images)
    for token in ids:
        if token != pad:
            result.append(token)
            continue
        pic = next(it)
        rows = session.lib.qe_vision_tokens(session.h, pic.width, pic.height)
        if not 0 < rows <= 1024:
            raise ValueError("Unsupported image dimensions")
        result.append(start)
        result.extend((1<<30) | (int.from_bytes(hashlib.sha256(pic.key + i.to_bytes(4, "little")).digest()[:4],
                                              "little") & ((1<<30)-1)) for i in range(rows))
        result.append(end)
    return result


def submit(session, images):
    lib, h = session.lib, session.h
    held, keys = [], []
    try:
        for pic in images:
            words = struct.unpack("<QQ", pic.key[:16])
            keys.extend(words)
            job = lib.qe_vision_submit(h, 1, (S*1)(pic.pixels), (I*1)(pic.width), (I*1)(pic.height), (U*2)(*words))
            if job < 0:
                raise RuntimeError(f"Vision tower refused image ({job})")
            held.append(job)
        if len(held) == 1:
            return held.pop()
        job = lib.qe_vision_submit(h, len(images), None, None, None, (U*len(keys))(*keys))
        if job < 0:
            raise RuntimeError("Could not join image jobs")
        return job
    finally:
        for job in held:
            lib.qe_vision_release(h, job)
