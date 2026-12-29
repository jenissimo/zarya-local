# SPDX-License-Identifier: Apache-2.0
"""Content-free metrics for Zarya --json logs. Durations are sums of work,
which can overlap. Measure elapsed time separately around the process.
"""
import argparse
from collections import defaultdict, deque
import json
import math


# Public reports may include built-in tool labels only. Model-supplied and
# extension-defined names can themselves contain private text.
_TOOLS = frozenset({
    "read", "bash", "fetch", "edit", "write", "grep", "find", "ls", "job",
    "agent", "subagent", "access", "ask_user", "choose_workflow", "start_intent",
    "show_document", "chart",
})


def _count(*values):
    # A reported zero is meaningful, including predicted_n on a one-token turn.
    return next((v for v in values if type(v) is int and 0 <= v < 2**64), None)


def _ms(value, scale=1):
    if type(value) in (int, float) and 0 <= value < 2**63 and math.isfinite(value):
        return round(value * scale, 6)
    return None


def _sum(values):
    known = [x for x in values if x is not None]
    return round(sum(known), 6) if known else None


def _rate(rows, numerator, denominator, factor):
    # Match numerator and denominator on each turn. A replay token count
    # without server timing must not inflate the measured decode rate.
    pairs = [r for r in rows if r.get(numerator) is not None and r.get(denominator)]
    if not pairs:
        return None
    return round(factor * sum(r[numerator] for r in pairs) / sum(r[denominator] for r in pairs), 3)


def _inference(event):
    t = event.get("timings")
    t = t if isinstance(t, dict) else {}
    usage = event.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    fields = dict(
        prompt_tokens=_count(event.get("prompt_tokens"), usage.get("prompt_tokens")),
        cached_tokens=_count(event.get("cached_tokens"), cached, t.get("cached_tokens"), t.get("cache_n")),
        generated_tokens=_count(t.get("predicted_n"), event.get("completion_tokens"), usage.get("completion_tokens")),
        ttft_ms=_ms(event.get("first_delta_s"), 1000),
        prompt_ms=_ms(t.get("prompt_ms")),
        decode_ms=_ms(t.get("predicted_ms")),
        draft_tokens=_count(t.get("draft_n")),
        accepted_tokens=_count(t.get("draft_n_accepted")),
    )
    row = dict(kind="inference", ms=_ms(event.get("wall_s"), 1000), ok=event.get("error") is None)
    row.update((k, v) for k, v in fields.items() if v is not None)
    return row


def summarize(events: list[dict]) -> dict:
    """Return only numeric measurements, flags and tool names in completion order."""
    steps, requests, results = [], [], []
    pending = defaultdict(deque)
    tools = defaultdict(list)
    calls = reminders = 0
    unverified = False
    for event in events:
        kind = event.get("type")
        if kind == "inference":
            row = _inference(event)
            requests.append(row)
            steps.append(row)
        elif kind == "call":
            calls += 1
            name = event.get("name")
            if not isinstance(name, str) or name not in _TOOLS:
                name = "unknown"
            # Result events carry no ID. A helper may finish inside an outer call.
            pending[event.get("inner") is True].append(name)
        elif kind == "result":
            queue = pending[event.get("inner") is True]
            name = queue.popleft() if queue else "unknown"
            ms = _ms(event.get("seconds"), 1000)
            bad = event.get("bad")
            row = dict(kind=name, ms=ms, ok=not bad if type(bad) is bool else None)
            results.append(row)
            tools[name].append(ms)
            steps.append(row)
        elif kind == "note":
            text = event.get("text")
            if isinstance(text, str):
                reminders += text.startswith(("I send the agent back to work:", "Возвращаю агента к работе:"))
                unverified |= text.startswith(("Data preservation is unverified.", "Сохранность данных не проверена."))

    totals = {k: _sum(row.get(k) for row in requests) for k in (
        "prompt_tokens", "cached_tokens", "generated_tokens", "prompt_ms", "decode_ms",
        "draft_tokens", "accepted_tokens",
    )}
    return dict(
        model_calls=len(requests),
        model_ms=_sum(row["ms"] for row in requests) if requests else 0,
        **totals,
        decode_tps=_rate(requests, "generated_tokens", "decode_ms", 1000),
        ttft_ms=next((r["ttft_ms"] for r in requests if "ttft_ms" in r), None),
        acceptance_pct=_rate(requests, "accepted_tokens", "draft_tokens", 100),
        tool_calls=calls,
        tool_ms=_sum(row["ms"] for row in results) if results else 0,
        tools={name: _sum(times) for name, times in tools.items()},
        failed_tools=sum(r["ok"] is False for r in results),
        reminders=reminders,
        preservation_unverified=unverified,
        steps=steps,
    )


def _selftest():
    out = summarize([
        dict(type="inference", wall_s=1, first_delta_s=.2, completion_tokens=99,
             timings=dict(predicted_n=10, predicted_ms=100, draft_n=20, draft_n_accepted=5)),
        dict(type="call", name="agent", args={"task": "private"}),
        dict(type="call", name="read", inner=True),
        dict(type="result", seconds=.1, inner=True, bad=True, text="private"),
        dict(type="result", seconds=.4, bad=False),
        dict(type="inference", wall_s=2, first_delta_s=.3, completion_tokens=30,
             timings=dict(predicted_ms=900, draft_n=5, draft_n_accepted=5)),
        dict(type="inference", completion_tokens=7, timings=None),
        dict(type="note", text="Возвращаю агента к работе: private"),
        dict(type="note", text="Data preservation is unverified."),
    ])
    assert out["generated_tokens"] == 47 and out["decode_tps"] == 40 and out["acceptance_pct"] == 40
    assert out["model_ms"] == 3000 and out["ttft_ms"] == 200
    assert out["tools"] == {"read": 100, "agent": 400} and out["failed_tools"] == 1
    assert out["reminders"] == 1 and out["preservation_unverified"]
    assert "private" not in json.dumps(out)
    replay = summarize([dict(type="inference", timings=dict(predicted_n=0), completion_tokens=1)])
    assert replay["generated_tokens"] == 0 and replay["decode_tps"] is None and replay["ttft_ms"] is None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="?", help="Path to a UTF-8 JSONL run")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    elif not args.log:
        parser.error("provide a JSONL log or --selftest")
    if args.log:
        with open(args.log, encoding="utf-8-sig") as log:
            print(json.dumps(summarize([json.loads(line) for line in log if line.strip()]), allow_nan=False))
