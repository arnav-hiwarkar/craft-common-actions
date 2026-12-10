#!/usr/bin/env python3
"""Run one REFSET case on two builds and retain the same-job evidence."""

import argparse
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
IS_MAC = sys.platform == "darwin"
BASE = "base"
HEAD = "head"
SIDES = (BASE, HEAD)
REPETITIONS = 5
MAC_COUNTERS = {
    "peak memory footprint": "peak_footprint_bytes",
    "instructions retired": "instructions_retired",
}


def load_case(manifest, case_id, tier, edit, fmt, quality):
    spec = importlib.util.spec_from_file_location("refset_manifest", ROOT / "refset/manifest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    case = module.load_manifest(manifest)[case_id]
    if case["tier"] > tier or edit not in case["edits"] or (fmt != "none" and fmt not in case["formats"]):
        raise ValueError(f"{case_id}/{edit}/{fmt} is unavailable at tier {tier}")
    if quality == "vmaf" and not case["vmaf"]:
        raise ValueError(f"{case_id} has no VMAF reference profile")
    if fmt == "none" and quality in ("bytes", "vmaf"):
        raise ValueError(f"{quality} requires an export format")
    return case


def plan():
    yield BASE, 0, True
    yield HEAD, 0, True
    for rep in range(1, REPETITIONS + 1):
        for side in SIDES if rep % 2 else reversed(SIDES):
            yield side, rep, False


def start_load(policy, limit, wait_seconds):
    deadline = time.monotonic() + wait_seconds
    load = os.getloadavg()[0]
    while policy == "wait" and load > limit and time.monotonic() < deadline:
        time.sleep(min(2, max(0, deadline - time.monotonic())))
        load = os.getloadavg()[0]
    if load > limit and policy in ("refuse", "wait"):
        raise ValueError(f"runner load {load:.2f} exceeds {limit:.2f}")
    return load


def mac_counters(stderr):
    counters = {}
    for line in stderr.splitlines():
        match = re.fullmatch(r"\s*(\d+)\s+(.+?)\s*", line)
        if match and match[2] in MAC_COUNTERS:
            # An unavailable hardware counter can be emitted as zero.
            counters[MAC_COUNTERS[match[2]]] = int(match[1]) or None
    return counters


def timed(argv, *, cwd, env, stdout, stderr):
    if IS_MAC:
        argv = ["/usr/bin/time", "-l", *argv]
    start = time.perf_counter()
    with stdout.open("wb") as out, stderr.open("wb") as err:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=out, stderr=err)
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
    metrics = {
        "wall_s": time.perf_counter() - start,
        "cpu_s": usage.ru_utime + usage.ru_stime,
        "max_rss_bytes": usage.ru_maxrss * (1 if IS_MAC else 1024),
        "peak_footprint_bytes": None,
        "instructions_retired": None,
    }
    if IS_MAC:
        metrics.update(mac_counters(stderr.read_text(errors="replace")))
        metrics.update(macos_workload_counters(metrics))
    return proc.returncode, metrics


def macos_workload_counters(metrics):
    footprint = metrics.get("peak_footprint_bytes")
    rss = metrics.get("max_rss_bytes")
    # BSD time gives the direct child's footprint; wait4 includes descendants.
    # A large mismatch can be a wrapper, so this reading cannot prove app memory.
    if not footprint or (rss and footprint * 2 < rss):
        return {"peak_footprint_bytes": None, "instructions_retired": None}
    return {
        "peak_footprint_bytes": footprint,
        "instructions_retired": metrics.get("instructions_retired"),
    }


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def products(directory):
    result = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"sample output contains a symlink: {path.relative_to(directory)}")
        if path.is_file():
            result[path.relative_to(directory).as_posix()] = {
                "bytes": path.stat().st_size,
                "sha256": digest(path),
            }
    return result


def sample(args, case, side, rep, warmup):
    trial = args.trials / f"{side}-{rep}"
    logs = args.out / "logs" / trial.name
    output = trial / "products"
    output.mkdir(parents=True)
    logs.mkdir(parents=True)
    checkout = getattr(args, f"{side}_dir")
    env = {
        **os.environ,
        "BENCH_CASE": args.case,
        "BENCH_EDIT": args.edit,
        "BENCH_FORMAT": args.format,
        "BENCH_SHARED": str(args.shared),
        "BENCH_CHECKOUT": str(checkout),
        "BENCH_BUILD_DIR": str(getattr(args, f"{side}_build")),
        "BENCH_OUTPUT_DIR": str(output),
        "BENCH_REPORT": str(logs / "report.json"),
        "BENCH_PROBES": str(logs / "probes.json"),
    }
    load = start_load(args.load_policy, args.max_load, args.wait_seconds)
    status, metrics = timed(
        ["bash", str(args.adapter), "sample"], cwd=checkout, env=env,
        stdout=logs / "stdout.txt", stderr=logs / "stderr.txt",
    )
    record = {
        "side": side, "rep": rep, "warmup": warmup, "exit": status, "load1": load,
        "loaded": args.load_policy == "flag" and load > args.max_load,
        "metrics": metrics, "files": products(output) if status == 0 else {},
        "report": None,
    }
    print(f"{trial.name}: CPU {metrics['cpu_s']:.3f}s, wall {metrics['wall_s']:.3f}s, "
          f"load {load:.2f}, exit {status}", flush=True)
    report_path = logs / "report.json"
    if report_path.is_file():
        from report import normalize_report

        record["report"] = normalize_report(json.loads(report_path.read_text()), case["app"])
    probe_path = logs / "probes.json"
    if probe_path.is_file():
        if case["app"] != "effectcraft":
            raise ValueError("native probe reports currently require an EffectCraft case")
        probes = read_probes(probe_path)
        record["probes"] = {key: probes[key] for key in ("pin_rows", "ui_perf")}
        if IS_MAC and probes["workload_counters"]:
            counters = probes["workload_counters"]
            peaks = [row["peak_footprint_bytes"] for row in counters]
            instructions = [row["instructions_retired"] for row in counters]
            metrics["peak_footprint_bytes"] = max(peaks) if all(peaks) else None
            metrics["instructions_retired"] = sum(instructions) if all(instructions) else None
            record["memory_scope"] = "effectcraft-probe-processes"
    return record


def read_probes(path):
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict) or payload.keys() - {"pin_rows", "ui_perf"}:
        raise ValueError("probe report expects pin_rows and/or ui_perf")
    pins, counters = [], []
    for row in payload.get("pin_rows", []):
        if row.get("ok") is not True:
            raise ValueError("EffectCraft pin probe failed")
        if row["run"] == "open":
            continue
        hashes = row["output_pins"]
        if not isinstance(hashes, list) or not hashes or not all(
            isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) for item in hashes
        ):
            raise ValueError("expected ordered SHA-256 output pins")
        pins.append({
            "scenario": row["scenario"], "run": row["run"],
            "settings": row["settings"], "output_pins": hashes,
        })
        metrics = row.get("metrics", {})
        measured = {
            "peak_footprint_bytes": metrics.get("peak_footprint_bytes"),
            "max_rss_bytes": metrics.get("max_rss_bytes"),
            "instructions_retired": metrics.get("instructions"),
        }
        if any(value is not None and (type(value) is not int or value < 0) for value in measured.values()):
            raise ValueError("EffectCraft probe counters must be non-negative integers or null")
        counters.append(macos_workload_counters(measured))
    ui = payload.get("ui_perf")
    if ui is not None:
        for name in ("uiPasses", "viewerFrames"):
            if type(ui.get(name)) is not int or ui[name] < 0:
                raise ValueError(f"invalid EffectCraft UI count: {name}")
    result = {"pin_rows": pins, "ui_perf": ui, "workload_counters": counters}
    json.dumps(result, allow_nan=False)
    return result


def compare_metric(rows, key, regression_pct, mad_factor, gain_pct):
    by_side = {
        side: [row["metrics"].get(key) for row in rows if row["side"] == side]
        for side in SIDES
    }
    if any(len(values) != REPETITIONS or any(
        value is None or not math.isfinite(value) or value <= 0 for value in values
    ) for values in by_side.values()):
        return {"status": "unknown"}
    base, head = (statistics.median(by_side[side]) for side in SIDES)
    base_mad = statistics.median(abs(value - base) for value in by_side[BASE])
    budget = max(base * regression_pct / 100, mad_factor * base_mad)
    gain = (base - head) / base * 100
    return {
        "base_median": base, "head_median": head, "base_mad": base_mad,
        "head_mad": statistics.median(abs(value - head) for value in by_side[HEAD]),
        "regression_budget": budget, "gain_pct": gain,
        "status": "regression" if head - base > budget else (
            "claim-unproven" if gain_pct is not None and (
                gain < gain_pct or base - head <= mad_factor * base_mad
            ) else "pass"
        ),
    }


def compare_quality(args, rows):
    if args.quality == "metrics":
        return {"status": "not-requested"}
    if args.quality == "pins":
        pins = [row.get("probes", {}).get("pin_rows") for row in rows]
        if any(not value for value in pins):
            return {"status": "unknown", "reason": "missing EffectCraft output pins"}
        return {"status": "pass" if all(value == pins[0] for value in pins) else "different-pins"}
    if any(not row["files"] or any(f["bytes"] == 0 for f in row["files"].values()) for row in rows):
        return {"status": "unknown", "reason": "empty or missing output"}
    if args.quality == "bytes":
        same = all(row["files"] == rows[0]["files"] for row in rows)
        return {"status": "pass" if same else "different-bytes"}

    from score import score

    if not args.reference.is_file():
        raise ValueError("VMAF requires a reference file")
    reference_sha256 = digest(args.reference)
    scores = {}
    hashes = {side: set() for side in SIDES}
    video = args.video_file
    for row in rows:
        if video not in row["files"]:
            return {"status": "unknown", "reason": f"missing {video}"}
        sha256 = row["files"][video]["sha256"]
        hashes[row["side"]].add(sha256)
        if sha256 not in scores:
            path = args.trials / f"{row['side']}-{row['rep']}" / "products" / video
            scores[sha256] = score(args.reference, path)
    worst = {side: min(scores[sha]["vmaf"] for sha in hashes[side]) for side in SIDES}
    drop = worst[BASE] - worst[HEAD]
    score_counts = {side: len(hashes[side]) for side in SIDES}
    return {
        "status": "quality-regression" if drop > args.max_vmaf_drop else "pass",
        "reference_sha256": reference_sha256, "worst_vmaf": worst, "vmaf_drop": drop,
        "distinct_outputs": score_counts, "scores": scores,
    }


def evaluate(args, rows):
    rejected_pairs = {row["rep"] for row in rows if row["loaded"] and not row["warmup"]}
    usable = [row for row in rows if not row["warmup"] and row["rep"] not in rejected_pairs]
    if any(row["exit"] for row in rows):
        return {"verdict": "error", "reason": "benchmark command returned nonzero"}
    if len(usable) != 2 * REPETITIONS:
        return {"verdict": "inconclusive", "reason": "fewer than five clean pairs"}
    memory = "peak_footprint_bytes" if IS_MAC else "max_rss_bytes"
    metrics = {
        "cpu_s": compare_metric(usable, "cpu_s", args.cpu_pct, args.mad_factor, args.cpu_gain),
        memory: compare_metric(usable, memory, 10, 0, args.memory_gain),
        "wall_s": {side: statistics.median(
            row["metrics"]["wall_s"] for row in usable if row["side"] == side
        ) for side in SIDES},
    }
    required = ["cpu_s"]
    if args.gate_memory:
        required.append(memory)
    if IS_MAC:
        counter = "instructions_retired"
        metrics[counter] = compare_metric(usable, counter, args.cpu_pct, args.mad_factor, None)
        if args.require_instructions or metrics[counter]["status"] != "unknown":
            required.append(counter)
    if len({row.get("memory_scope") for row in usable}) > 1:
        metrics[memory] = {"status": "unknown", "reason": "different process scopes"}
    if not args.gate_memory:
        metrics[memory]["status"] = "report-only"
    quality = compare_quality(args, usable)
    statuses = {metrics[key]["status"] for key in required} | {quality["status"]}
    if "unknown" in statuses:
        verdict = "inconclusive"
    elif statuses <= {"pass", "not-requested"}:
        verdict = "pass"
    else:
        verdict = "fail"
    return {"verdict": verdict, "metrics": metrics, "quality": quality}


def finite_nonnegative(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("expected a finite non-negative number")
    return number


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("adapter", "base-dir", "head-dir", "base-build", "head-build",
                 "shared", "out", "trials"):
        parser.add_argument(f"--{flag}", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--manifest", type=Path, default=ROOT / "refset/refset.toml")
    for flag in ("case", "edit", "format"):
        parser.add_argument(f"--{flag}", required=True)
    parser.add_argument("--tier", type=int, choices=range(3), required=True)
    parser.add_argument("--quality", choices=("metrics", "bytes", "pins", "vmaf"), required=True)
    parser.add_argument("--reference", type=lambda value: Path(value).resolve())
    parser.add_argument("--video-file", default="output.mp4")
    parser.add_argument("--max-vmaf-drop", type=finite_nonnegative, default=0)
    parser.add_argument("--base-sha")
    parser.add_argument("--head-sha")
    parser.add_argument("--cpu-pct", type=finite_nonnegative, default=3)
    parser.add_argument("--mad-factor", type=finite_nonnegative, default=4)
    parser.add_argument("--cpu-gain", type=finite_nonnegative)
    parser.add_argument("--memory-gain", type=finite_nonnegative)
    parser.add_argument("--no-gate-memory", dest="gate_memory", action="store_false",
                        help="report memory without using it in the verdict")
    parser.add_argument("--require-instructions", action="store_true")
    parser.add_argument("--load-policy", choices=("record", "flag", "refuse", "wait"), default="record")
    parser.add_argument("--max-load", type=finite_nonnegative, default=(os.cpu_count() or 2) / 2)
    parser.add_argument("--wait-seconds", type=finite_nonnegative, default=60)
    args = parser.parse_args(argv)
    if args.quality == "vmaf" and args.reference is None:
        parser.error("--reference is required for VMAF")
    if args.require_instructions and not IS_MAC:
        parser.error("--require-instructions needs a macOS runner")
    if not args.gate_memory and args.memory_gain is not None:
        parser.error("--memory-gain requires memory gating")
    return args


def main():
    args = arguments()
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    result = {"verdict": "error"}
    try:
        args.trials.mkdir(parents=True)
        case = load_case(args.manifest, args.case, args.tier, args.edit, args.format, args.quality)
        for side, rep, warmup in plan():
            row = sample(args, case, side, rep, warmup)
            rows.append(row)
            if row["exit"]:
                break
        result = evaluate(args, rows)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        result["reason"] = str(exc)

    summary = {
        "case": args.case, "edit": args.edit, "format": args.format, "tier": args.tier,
        "base_sha": args.base_sha, "head_sha": args.head_sha, "platform": platform.platform(),
        "thresholds": {
            "cpu_pct": args.cpu_pct, "mad_factor": args.mad_factor, "cpu_gain_pct": args.cpu_gain,
            "memory_gain_pct": args.memory_gain, "max_vmaf_drop": args.max_vmaf_drop,
        },
        **result,
    }
    (args.out / "samples.json").write_text(json.dumps(rows, indent=2, allow_nan=False) + "\n")
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(json.dumps(summary, allow_nan=False))
    return {"pass": 0, "fail": 3, "error": 2, "inconclusive": 2}[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
