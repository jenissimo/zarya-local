"""Reproducible single-slot correctness gate. Emits only digests, counters and times."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from .glimmer import Glimmer
from .native import Config, open_native

SIZES = (2047, 2048, 2049)


def fingerprint(tokens):
    return hashlib.sha256(struct.pack("<%di" % len(tokens), *tokens)).hexdigest()


def require(value, detail):
    if not value:
        raise RuntimeError(detail)


def source(fmt):
    doc = "".join(f"{i}. Ticket #{i*71}: amount {i%13} USD, region {i%5}.\n" for i in range(180))
    text = "Summarize the data and show the Python code for grouping these tickets by region.\n" + doc
    return fmt.encode({"messages": [{"role": "user", "content": text}]}, "2026-12-28")


def check_boundary(native, fmt):
    inp = source(fmt)
    rows = []
    for n in SIZES:
        native.reset()
        ids = inp[:n-12]+inp[-12:]
        tokens = list(native.generate(ids, 48, trace=True, capture=True))
        s = native.last
        require(len(ids) == n and tokens[0] == s["top"], "Greedy argmax mismatch")
        require(s["kv_prompt"] == n and s["reused"] == 0, "Stale initial KV")
        pos = n
        for width, step in s["steps"]:
            pos += width
            require(pos == step, "Uncommitted speculative tail in KV")
        require(pos == n+len(tokens)-1, "Invalid KV length after stop")
        require(native.slot()[2:4] == [pos, 0], "Slot leaked")
        require(0 <= s["accepted"] <= s["drafted"], "Draft counters")
        rows.append(dict(n=n, input=fingerprint(ids), output=fingerprint(tokens), first=tokens[0], **s))
    return rows


def dialogue(native, fmt):
    tools = [{"type": "function", "function": {"name": "read_items", "description": "Read the order list",
              "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}}]
    # A real role/tool boundary and a stable instruction prefix, independent of wall clock.
    req = {"tools": tools, "messages": [
        {"role": "system", "content": "Reference table\n" + "".join(f"item {i} costs {i%13} euros.\n" for i in range(240))},
        {"role": "user", "content": "Read orders with read_items and return only the sum of their prices."}]}
    first = fmt.encode(req, "2026-12-28")
    # Use the actual generated call, so the engine sees any template differences on replay.
    from .glimmer import schemas
    native.reset()
    reply = {"role": "assistant", "content": "", "tool_calls": []}
    seq = list(native.generate(first, min(640, native.context-len(first))))
    for event in fmt.events(seq, schemas(tools)):
        for k,v in event.items():
            if k == "tool_calls":
                reply[k].extend(v)
            else:
                reply[k] = reply.get(k, "") + v
    require(len(reply["tool_calls"]) == 1, "Expected exactly one tool call")
    req["messages"].extend([reply, {"role":"tool","tool_call_id": reply["tool_calls"][0]["id"],
                                    "content": '{"items":[1,2,7]}'}])
    second = fmt.encode(req, "2026-12-28")
    match = next((i for i,(a,b) in enumerate(zip(first+seq, second)) if a != b), min(len(first+seq),len(second)))
    cached = list(native.generate(second, 48))
    warm = native.last
    native.reset()
    fresh = list(native.generate(second, 48))
    cold = native.last
    require(0 < warm["reused"] <= match and not cold["reused"], "KV prefix accounting")
    diff = next((i for i,(a,b) in enumerate(zip(cached, fresh)) if a != b),
                None if len(cached)==len(fresh) else min(len(cached),len(fresh)))
    return dict(input=fingerprint(second), prefix=match, first_difference=diff,
                cached_hash=fingerprint(cached), full_hash=fingerprint(fresh),
                cached_tokens=warm["reused"], recalculated=len(second)-warm["reused"],
                cached=warm, full=cold)


def rollback(native, fmt):
    """Exercise less predictable text, away from the repeated table used for window tests."""
    ids = fmt.encode({"messages":[{"role":"user","content":
        "Give an unusual short story in Russian about a failed meeting at a train station. "
        "Use dialogue, three invented characters and a surprise ending."}]}, "2026-12-28")
    native.reset()
    tokens = list(native.generate(ids, 192, trace=True))
    s = native.last
    require(s["kv"] == len(ids) + len(tokens) - 1, "Unexpected committed length")
    require(s["drafted"] > s["accepted"], "No rejected drafts exercised")
    require(all(n == len(ids) + sum(w for w,_ in s["steps"][:i+1])
                for i,(_,n) in enumerate(s["steps"])), "Draft tail left behind")
    # Continue from a deliberately edited prefix of the previous response.
    edited = ids + tokens[:len(tokens)//2] + [13, 19, 27]
    continued = list(native.generate(edited, 24))
    reused = native.last["reused"]
    native.reset()
    replay = list(native.generate(edited, 24))
    require(reused > 0 and continued == replay, "Diverged after truncating speculative tail")
    return dict(drafted=s["drafted"], accepted=s["accepted"], rejected=s["drafted"]-s["accepted"],
                steps=s["verified"], kv=s["kv"], edit_reused=reused, replay=fingerprint(replay))


def run(cfg):
    with open_native(cfg) as native:
        fmt = Glimmer(cfg.model)
        rows = check_boundary(native,fmt)
        data = dict(profile=cfg.target, draft=cfg.draft, context=cfg.context, fingerprint=native.fingerprint,
                    load_s=native.load_s, boundary=rows, replay=dialogue(native, fmt),
                    rollback=rollback(native,fmt) if cfg.draft else None)
    return data


def compare(rows, reference):
    for a,b in zip(rows["boundary"], reference["boundary"], strict=True):
        for key in ("input","n","first","logits","output","kv_prompt","kv"):
            require(a[key] == b[key], f"Mismatch at {a['n']} on {key}")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--draft", default="off", choices=("off","META","L3","Q4_K"))
    parser.add_argument("--draft-path", type=Path)
    parser.add_argument("--target", default="INT4")
    parser.add_argument("--target-path", type=Path)
    parser.add_argument("--context", type=int, default=8192)
    a=parser.parse_args()
    cfg=Config(a.library,a.model,a.target,None if a.draft=="off" else a.draft,
               a.target_path,a.draft_path,a.context)
    result=run(cfg)
    with a.out.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    if a.reference:
        compare(result,json.loads(a.reference.read_bytes()))
    d=result["replay"]
    print("KV",d["cached_tokens"],"/",d["full"]["prompt"],"first difference",d["first_difference"],
          "TTFT (cached/full)",d["cached"]["first_s"],d["full"]["first_s"])
    require(d["first_difference"] is None,"Replay mismatch")


if __name__=="__main__":
    main()
