"""Run a short real chat, stream and prompt-cache reset check on one local GPU."""
from __future__ import annotations

import argparse
import http.client
import json
from pathlib import Path
import sys

from .. import portable


def _usage(backend, body, warm, stream=False):
    if stream:
        body = dict(body, stream=True, stream_options={"include_usage": True})
    with backend.request(body, cache_prompt=warm) as res:
        if res.status != 200:
            raise portable.PortableError(f"Unexpected chat HTTP {res.status}")
        if stream:
            events = [s.strip()[6:] for s in res if s.startswith(b"data: ")]
            if not events or events[-1] != b"[DONE]":
                raise portable.PortableError("Incomplete event stream")
            chunks = [json.loads(e) for e in events[:-1] if e]
            if any("error" in item for item in chunks):
                raise portable.PortableError("Server returned an error event")
            usage = next((item["usage"] for item in chunks if item.get("usage")), None)
        else:
            usage = json.load(res).get("usage")
    if not usage:
        raise portable.PortableError("Missing usage statistics")
    return {"prompt": usage["prompt_tokens"], "cached": usage["prompt_tokens_details"]["cached_tokens"],
            "generated": usage["completion_tokens"], "events": len(events) if stream else 0}


def check(backend):
    body = {"messages": [{"role": "user", "content": "Just output one word: hello."}],
            "max_tokens": 24, "temperature": 0.0, "seed": 42}
    tokens = backend.tokenize(body)
    cold = _usage(backend, body, False)
    warm = _usage(backend, body, True, stream=True)
    erased = backend.reset()
    reset = _usage(backend, body, True)
    if (any(v["prompt"] != len(tokens) or v["generated"] < 1 for v in (cold, warm, reset))
            or cold["cached"] != 0 or reset["cached"] != 0 or erased < 1
            or not 0 < warm["cached"] <= len(tokens)):
        raise portable.PortableError("Template, prefix reuse or reset validation failed")
    return {"passed": True, "first_id": tokens[0], "load_s": backend.load_s, "cold": cold,
            "warm": warm, "erased": erased, "reset": reset}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("backend", choices=("cuda", "metal"))
    parser.add_argument("--cache", type=Path, default=portable.CACHE)
    parser.add_argument("--download", action="store_true", help="Allow missing binaries and GGUF downloads")
    args = parser.parse_args()
    cfg = (portable.Config("cuda", "IQ3_XXS", "L3", 8192, cache=args.cache)
           if args.backend == "cuda" else portable.Config("metal", "IQ2_XS", cache=args.cache))
    try:
        with portable.serve(cfg, download=args.download, report=lambda s: print(s, file=sys.stderr)) as backend:
            result = check(backend)
        print(json.dumps({"backend": cfg.backend, "target": cfg.target, "draft": cfg.draft,
                          "context": cfg.context, **result}, indent=2))
    except (OSError, ValueError, RuntimeError, http.client.HTTPException, KeyError) as exc:
        sys.exit(f"Probe failed: {exc}")


if __name__ == "__main__":
    main()
