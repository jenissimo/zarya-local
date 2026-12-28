"""Exercise the single-slot Glimmer image and steering path with in-memory RGB fixtures."""
import argparse
import base64
from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
import re
import sys

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ze import MODEL
from ze.native import Config, open_native
from ze.plan import detect, estimate
from ze.session import Session


def fixture(rgb):
    content = BytesIO()
    Image.new("RGB", (256, 256), rgb).save(content, format="PNG")
    return "data:image/png;base64," + base64.b64encode(content.getvalue()).decode("ascii")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


@contextmanager
def capture(engine):
    # Instrument this instance only. Keep prompt construction and cache policy in Session.
    original = engine.generate
    def recording(*args, **kwargs):
        return original(*args, capture=True, **kwargs)
    engine.generate = recording
    try:
        yield
    finally:
        engine.generate = original


def check(cfg):
    plan = estimate(detect(cfg.index), "native", "INT4", None, 8192, vision=True)
    require(plan.fits, "Insufficient free memory for the image test")
    fixtures = {"red": fixture((255, 0, 0)), "blue": fixture((0, 0, 255))}
    rows = []
    with open_native(cfg) as engine, capture(engine):
        session = Session(engine, plan)
        for color, scale in (("red", 0), ("red", 0), ("blue", 0),
                             ("blue", 0), ("blue", 1), ("blue", 0)):
            req = {"model": MODEL, "messages": [{"role": "user", "content": [
                        {"type": "image_url", "image_url": {"url": fixtures[color]}},
                        {"type": "text", "text": "Name the color in this image. Reply with one English color word only."}]}],
                   "steering_scale": scale, "temperature": 0, "top_p": 1.0, "top_k": 0,
                   "seed": 42, "max_tokens": 96, "reasoning_effort": "low", "cache_prompt": True}
            answer = session.complete(req)
            visible = answer["choices"][0]["message"]["content"]
            st = session.stats[-1]
            row = {k: st[k] for k in ("prompt", "completion", "reused", "logits", "top", "finish")}
            found = re.fullmatch(r"\s*(red|blue)[.!]?\s*", visible, re.I)
            row.update(expected=color, answer=found[1].lower() if found else None, scale=scale)
            print(json.dumps(row), file=sys.stderr, flush=True)
            rows.append(row)
        fingerprint = session.identity
    require(all(r["answer"] == r["expected"] and r["finish"] == "stop" for r in rows),
            "A fixture was misclassified or the response did not stop")
    require(all(0 < rows[i]["reused"] <= rows[i]["prompt"] for i in (1, 3)), "No image KV reuse")
    require(all(rows[i]["reused"] == 0 for i in (0, 2, 4, 5)), "Stale prompt on scope change")
    h = [row["logits"] for row in rows]
    require(h[0] == h[1] and h[2] == h[3] == h[5], "Warm or restored logits differ")
    require(h[0] != h[2] and h[4] != h[5], "Image or vector had no effect")
    return {"passed": True, "identity": fingerprint, "rows": rows}


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for arg in ("library", "model", "vector", "vector-meta"):
        p.add_argument("--" + arg, type=Path, required=True)
    p.add_argument("--device", type=int, default=0)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.out and args.out.exists():
        p.error("Use a new JSON report path")
    cfg = Config(args.library, args.model, target="INT4", draft=None, context=8192,
                 index=args.device, vision=True, vector=args.vector, vector_meta=args.vector_meta)
    result = json.dumps(check(cfg), indent=2)
    if args.out:
        with args.out.open("x", encoding="utf8") as f:
            f.write(result + "\n")
    else:
        print(result)


if __name__ == "__main__":
    main()
