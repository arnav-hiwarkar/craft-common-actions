#!/usr/bin/env bash
set -euo pipefail

options=()
[[ -z "${BENCH_CPU_GAIN:-}" ]] || options+=(--cpu-gain "$BENCH_CPU_GAIN")
[[ -z "${BENCH_MEMORY_GAIN:-}" ]] || options+=(--memory-gain "$BENCH_MEMORY_GAIN")
[[ "${BENCH_GATE_MEMORY:-true}" != false ]] || options+=(--no-gate-memory)
[[ "${BENCH_REQUIRE_INSTRUCTIONS:-false}" != true ]] || options+=(--require-instructions)
[[ -z "${BASE_SHA:-}" ]] || options+=(--base-sha "$BASE_SHA")
[[ -z "${HEAD_SHA:-}" ]] || options+=(--head-sha "$HEAD_SHA")
root="${BENCH_RUN_ROOT:-$RUNNER_TEMP}"
status=0
python3 "$BENCH_TOOLS/tools/bench/export_ab.py" \
  --base-dir "$BASE_DIR" --head-dir "$HEAD_DIR" \
  --base-build "${BASE_BUILD:-$RUNNER_TEMP/base-build}" --head-build "${HEAD_BUILD:-$RUNNER_TEMP/head-build}" \
  --shared "$BENCH_SHARED" --adapter "$BENCH_ADAPTER" \
  --out "$root/bench-evidence" --trials "$root/bench-trials" \
  --case "$BENCH_CASE" --edit "$BENCH_EDIT" --format "$BENCH_FORMAT" --tier "$BENCH_TIER" \
  --quality "$BENCH_QUALITY" --video-file "${BENCH_VIDEO_FILE:-output.mp4}" \
  --reference "$BENCH_SHARED/reference" --max-vmaf-drop "${BENCH_MAX_VMAF_DROP:-0}" \
  "${options[@]}" || status=$?
python3 - "$root/bench-evidence/summary.json" "$status" <<'PY'
import json
import os
from pathlib import Path
import sys

report = Path(sys.argv[1])
verdict = json.loads(report.read_text())["verdict"] if report.exists() else "error"
with open(os.environ["GITHUB_OUTPUT"], "a") as output:
    print(f"verdict={verdict}", file=output)
    print(f"exit_code={sys.argv[2]}", file=output)
with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
    print(f"## Export A/B verdict: {verdict}", file=summary)
    if report.exists():
        print("\n```json", report.read_text(), "```", sep="\n", file=summary)
PY
exit "$status"
