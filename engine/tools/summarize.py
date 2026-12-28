"""Read Zarya Engine paired reports and optional probe results without loading a model."""
import argparse
import json
from pathlib import Path
from statistics import median


def summarize_arm(rows):
    turns = [t for r in rows for t in r["turns"] if t["post_tool"]]
    calls = [t for r in rows for t in r["engine"]]
    out = {key: sum(r[key] for r in rows) for key in
           ("correct", "normal_stop", "passed", "timeout", "requests", "calls", "tool_errors")}
    for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "new_input"):
        out[key] = sum(r[key] for r in rows) if all(r.get(key) is not None for r in rows) else None
    out["seconds"] = round(sum(r["elapsed_s"] for r in rows), 6)
    out["tasks"] = {name: round(sum(r["elapsed_s"] for r in rows if r["task"] == name), 6)
                    for name in sorted({r["task"] for r in rows})}
    out["post_tool_requests"] = len(turns)
    for key in ("first_delta_s", "tool_to_delta_est_s"):
        values = [t.get(key) for t in turns]
        out["median_post_" + key] = median(values) if values and None not in values else None
    out["decode_tps"] = None
    if all(r.get("predicted_ms") and r.get("predicted_n") is not None for r in rows):
        out["decode_tps"] = 1000 * sum(r["predicted_n"] for r in rows) / sum(r["predicted_ms"] for r in rows)
    out["accepted_per_ms"] = None
    if calls and all(e.get("accepted") is not None for e in calls):
        out["accepted"] = sum(e["accepted"] for e in calls)
        out["drafted"] = sum(e["drafted"] for e in calls)
        ms = 1000 * sum(e["elapsed_s"] - e["first_s"] for e in calls)
        out["accepted_per_ms"] = out["accepted"] / ms if ms > 0 else None
    return out


def summarize(report):
    pairs = {}
    for r in report["runs"]:
        group = pairs.setdefault((r["cycle"], r["task"]), {})
        if type(r["reuse"]) is not bool or r["reuse"] in group:
            raise ValueError("Duplicate arm or invalid reuse setting")
        group[r["reuse"]] = r
    if not pairs or any(len(group) != 2 for group in pairs.values()):
        raise ValueError("Need complete pairs grouped by cycle and task")
    a, b = [summarize_arm([g[k] for g in pairs.values()]) for k in (False, True)]
    if a["seconds"] <= 0:
        raise ValueError("Invalid baseline duration")
    same = comparisons = faster = 0
    first = {}
    differences = []
    for (cycle, name), group in pairs.items():
        left, right = group[False], group[True]
        for key in ("effort", "context", "limit_s"):
            if left[key] != right[key]:
                raise ValueError(f"Different {key} across arms")
        faster += right["elapsed_s"] < left["elapsed_s"]
        for side in (left, right):
            if side["engine"]:
                first.setdefault(name, set()).add(side["engine"][0]["prompt_sha256"])
        x, y = left["engine"], right["engine"]
        comparisons += max(len(x), len(y))
        for i in range(max(len(x), len(y))):
            if i < min(len(x), len(y)):
                if any(x[i][key] != y[i][key] for key in ("seed", "temperature")):
                    raise ValueError("Sampling settings differ within pair")
                if x[i]["prompt_sha256"] == y[i]["prompt_sha256"]:
                    same += 1
                    continue
            differences.append([cycle, name, i + 1])
    return dict(pairs=len(pairs), faster=faster, reset=a, reuse=b,
                saved_percent=100 * (1 - b["seconds"] / a["seconds"]),
                equal_inputs=same, compared_inputs=comparisons, different_inputs=differences,
                first_inputs={k: sorted(v) for k, v in first.items()},
                load_s=report["load_s"], load_memory=report["load_memory"],
                memory=report["memory"], planned_mib=report["plan"]["peak_device_mib"])


def probes(directory):
    result = {}
    for family in (("ref", "core", "meta2"), ("iqref", "iq3", "l3")):
        reference = None
        for name in family:
            d = json.loads((directory / (name + ".json")).read_bytes())
            markers = [[x[k] for k in ("n", "input", "output", "logits", "first", "top", "kv_prompt", "kv")]
                       for x in d["boundary"]]
            if [row[0] for row in markers] != [2047, 2048, 2049]:
                raise ValueError("Unexpected window lengths")
            r = d["replay"]
            evidence = (markers, r["input"], r["cached_hash"], r["full_hash"])
            if reference is None:
                reference = evidence
            result[name] = dict(matches_reference=evidence == reference,
                                replay_equal=r["cached_hash"] == r["full_hash"] and r["first_difference"] is None,
                                prefix=r["prefix"], reused=r["cached_tokens"], recalculated=r["recalculated"],
                                first_cached_s=r["cached"]["first_s"], first_full_s=r["full"]["first_s"],
                                rollback=d.get("rollback"))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="*", type=Path, help="JSON report(s) from paired ze bench")
    parser.add_argument("--probes", type=Path, help="Directory with the six named probe JSON reports")
    args = parser.parse_args()
    if not args.reports and not args.probes:
        parser.error("Specify a paired bench report or --probes")
    items = [summarize(json.loads(file.read_bytes())) for file in args.reports]
    if args.probes:
        items.append(probes(args.probes))
    print(json.dumps(items, indent=2, allow_nan=False))
