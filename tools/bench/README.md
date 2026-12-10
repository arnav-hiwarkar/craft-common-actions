# Same-job export A/B gate

Call `.github/workflows/bench-gate.yml` from an app's benchmark branch. Use
full commit SHAs for both revisions and pin the gate workflow to a reviewed
revision. The reusable workflow checks out its own scripts at the same revision
as the called YAML. Keep caller permissions at `contents: read`.

```yaml
jobs:
  demo:
    uses: arnav-hiwarkar/craft-common-actions/.github/workflows/bench-gate.yml@xc/base
    with:
      base-sha: ${{ github.event.pull_request.base.sha }}
      head-sha: ${{ github.event.pull_request.head.sha }}
      adapter: ci/export-bench.sh
      tier: 0
      case: T0
      edit: e0
      format: gif
      quality: bytes
      artifact-name: ec-demo
```

The workflow executes a Bash adapter from the reviewed head checkout. Only use
trusted benchmark branches, app SHAs and adapters. The job sends no inherited
secrets and disables credential persistence in the checkouts.

| Adapter phase | Contract |
| --- | --- |
| `prepare` | Run once from head. Stage immutable input files in `BENCH_SHARED`. For VMAF, create the lossless SDR reference at `BENCH_SHARED/reference`. |
| `build` | Run for each distinct checkout, with `BENCH_CHECKOUT` and `BENCH_BUILD_DIR` set. Build the required CLI(s) with identical flags and profile, and isolate the build outputs by directory. |
| `sample` | Run from each checkout after both builds finish. End with `exec` of the prebuilt workload so process counters describe it. Write outputs under the empty `BENCH_OUTPUT_DIR` and optionally write the app JSON report to `BENCH_REPORT` or native probes to `BENCH_PROBES`. |

All phases receive `BENCH_CASE`, `BENCH_EDIT`, `BENCH_FORMAT`, `BENCH_SHARED`
and `BENCH_TOOLS`. An e1–e4 adapter includes the cold export and the edit in one
process. It can use the app's own report for per-export stage timings. The gate
compares CPU and memory for the full sample. Use isolated product paths and
fixed settings for each sample. Do setup, reference generation, and scoring
outside the timed command.

Each call compares one manifest case, edit and format. The T0 demo adapter
above exercises one of the microbench scenarios. A caller can use a matrix
for several cells, with distinct artifact names. Manifest tiers describe which
cases a job may run. App adapters supply the project build, media and edit
scripts listed as requirements in the manifest, including real footage for a
footage claim. The smoke adapter uses original generated media.

## Reading the result

- Base and head each warm up once. Five fresh observations per side follow in
  ABBA order. The job records starts, load, command exits, and SHA-256 and length
  of all product files in `samples.json`.
- The gate fails for CPU regression above the greater of 3% and four times
  baseline MAD. Memory fails above 10%. macOS uses peak footprint and retired
  instructions when available. A footprint far below descendant RSS is
  treated as unknown because it can be from a wrapper. Native EffectCraft pin
  reports use peak footprint and instructions from the measured child runs;
  keep the same process scope on both sides. Linux records maximum RSS. Wall time is reported
  in the summary.
- Use `cpu-gain` or `memory-gain` to verify a minimum improvement. A green
  regression-only run is a regression check. The named improvement must reach
  the requested percentage and clear baseline MAD when applied.
- Set `gate-memory: false` for report-only memory. The summary keeps the
  measurements and omits their status from the verdict. A memory-gain claim
  requires memory gating.
- Select `bytes` when every output must be identical, `vmaf` for lossy
  comparisons against one fixed source, or `metrics` for a workload with no
  output under test. VMAF checks one SDR 8-bit limited-range BT.709 video per
  distinct SHA-256, pairs frames by index, rejects mismatched decoded sizes or
  counts, and compares the worst scores from each side. Set `video-file` to the
  product path and `max-vmaf-drop` to the permitted decline.
- A missing required measurement or incomplete sample set is inconclusive.
  `summary.json` carries the verdict, both SHAs, medians, thresholds and
  quality evidence. Exit codes are 0 for pass, 3 for a failed gate and 2 for
  an inconclusive or errored run.

Export reports are normalized against [schema v1](export-report.schema.json).
An absent measurement remains `null`. The FFmpeg binary is a CI oracle and
fixture tool used as a subprocess. It is outside app build and release steps.

### EffectCraft probe evidence

A probe adapter can put raw xtask bench rows in `BENCH_PROBES` under
`pin_rows` and the native `ui.perf` snapshot result under `ui_perf` in the
same JSON object. Keep the raw pin row order and include the thread count in
`settings.threads`. Select `quality: pins` to require the complete ordered
pin sets to match across repetitions and builds. The UI snapshot is evidence
for inspection, with its elapsed window, counts, and pass times.

The REFSET media lock lists exact SHA-256 digests by toolchain fingerprint.
A toolchain can have multiple observed encoded digests for a fixture when CI
hosts differ. The job still checks the generated digest against the lock and
requires two generations on its runner to match exactly.
