from contextlib import redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

DRIVER = Path(__file__).resolve().parents[2] / "tools/bench/export_ab.py"
SPEC = importlib.util.spec_from_file_location("export_ab", DRIVER)
ab = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ab)


def observations(base, head, *, warmup=200):
    series = {"base": base, "head": head}
    return [
        {
            "side": side, "rep": rep, "exit": 0, "warmup": warm, "loaded": False,
            "metrics": {
                "cpu_s": warmup if warm else series[side][rep - 1],
                "wall_s": 10 if side == "head" else 1,
                "max_rss_bytes": 1000, "peak_footprint_bytes": 1000,
            },
            "files": {"output.mov": {"sha256": "equal", "bytes": 100}},
        }
        for side, rep, warm in ab.plan()
    ]


class BenchGateTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            cpu_pct=3, mad_factor=4, cpu_gain=None, memory_gain=None,
            gate_memory=True, require_instructions=False, quality="bytes",
        )

    def test_warmup_and_interleaving(self):
        plan = list(ab.plan())
        self.assertEqual(plan[:2], [("base", 0, True), ("head", 0, True)])
        self.assertEqual([side for side, _, _ in plan[2:]], list(("base", "head", "head", "base") * 2 + ("base", "head")))

    def test_control_ignores_wall_and_warmup(self):
        report = ab.evaluate(self.args, observations([100] * 5, [100] * 5))
        self.assertEqual(report["verdict"], "pass")
        self.assertEqual(report["metrics"]["cpu_s"]["base_median"], 100)
        self.assertGreater(report["metrics"]["wall_s"]["head"], report["metrics"]["wall_s"]["base"])

    def test_regression_and_noise_budget(self):
        report = ab.evaluate(self.args, observations([100] * 5, [105] * 5))
        self.assertEqual(report["metrics"]["cpu_s"]["status"], "regression")
        self.assertEqual(report["verdict"], "fail")
        report = ab.evaluate(self.args, observations([98, 98, 100, 102, 102], [105] * 5))
        self.assertEqual(report["verdict"], "pass")

    def test_claim_must_exceed_noise_and_reach_threshold(self):
        self.args.cpu_gain = 3
        report = ab.evaluate(self.args, observations([98, 98, 100, 102, 102], [96] * 5))
        self.assertEqual(report["metrics"]["cpu_s"]["status"], "claim-unproven")
        self.assertEqual(report["verdict"], "fail")
        report = ab.evaluate(self.args, observations([100] * 5, [96] * 5))
        self.assertEqual(report["verdict"], "pass")

    def test_report_only_memory_preserves_measurements_without_failing(self):
        rows = observations([100] * 5, [100] * 5)
        memory = "peak_footprint_bytes" if ab.IS_MAC else "max_rss_bytes"
        for row in rows:
            if row["side"] == "head":
                row["metrics"][memory] *= 2
        self.assertEqual(ab.evaluate(self.args, rows)["verdict"], "fail")
        self.args.gate_memory = False
        report = ab.evaluate(self.args, rows)
        self.assertEqual(report["verdict"], "pass")
        self.assertEqual(report["metrics"][memory]["status"], "report-only")
        self.assertGreater(report["metrics"][memory]["head_median"], report["metrics"][memory]["base_median"])

    def test_memory_claim_requires_memory_gating(self):
        paths = ["adapter", "base-dir", "head-dir", "base-build", "head-build", "shared", "out", "trials"]
        argv = [arg for path in paths for arg in (f"--{path}", path)]
        argv += ["--case", "T0-demo", "--edit", "e0", "--format", "gif", "--tier", "0", "--quality", "pins"]
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            ab.arguments(argv + ["--no-gate-memory", "--memory-gain", "1"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--memory-gain requires memory gating", stderr.getvalue())

    def test_loaded_pair_missing_memory_and_changed_bytes(self):
        rows = observations([100] * 5, [100] * 5)
        rows[-1]["loaded"] = True
        self.assertEqual(ab.evaluate(self.args, rows)["verdict"], "inconclusive")
        rows[-1]["loaded"] = False
        memory = "peak_footprint_bytes" if ab.IS_MAC else "max_rss_bytes"
        rows[-1]["metrics"][memory] = None
        self.assertEqual(ab.evaluate(self.args, rows)["verdict"], "inconclusive")
        rows[-1]["metrics"][memory] = 1000
        rows[-1]["files"] = {"output.mov": {"sha256": "different", "bytes": 100}}
        self.assertEqual(ab.evaluate(self.args, rows)["quality"]["status"], "different-bytes")

    def test_macos_counts_are_bytes_and_zero_is_unknown(self):
        counters = ab.mac_counters("      123  peak memory footprint\n      0  instructions retired\n")
        self.assertEqual(counters, {"peak_footprint_bytes": 123, "instructions_retired": None})

    def test_effectcraft_probe_pins_are_ordered_and_required(self):
        pin_row = {
            "ok": True, "scenario": "ui-text", "run": "frame",
            "settings": {"threads": 2}, "output_pins": ["a" * 64, "b" * 64],
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "probes.json"
            path.write_text(json.dumps({
                "pin_rows": [dict(pin_row, run="open", output_pins=[]), pin_row],
                "ui_perf": {"uiPasses": 3, "viewerFrames": 2},
            }))
            probes = ab.read_probes(path)

        self.args.quality = "pins"
        rows = observations([100] * 5, [100] * 5)
        self.assertEqual(ab.evaluate(self.args, rows)["verdict"], "inconclusive")
        for row in rows:
            row["probes"] = probes
        self.assertEqual(ab.evaluate(self.args, rows)["verdict"], "pass")
        pin_row["output_pins"] = pin_row["output_pins"][::-1]
        rows[-1]["probes"] = {"pin_rows": [pin_row]}
        self.assertEqual(ab.evaluate(self.args, rows)["quality"]["status"], "different-pins")

    def test_macos_wrapper_counters_cannot_prove_a_memory_claim(self):
        native = {"peak_footprint_bytes": 400, "max_rss_bytes": 412, "instructions_retired": 300}
        wrapper = dict(native, peak_footprint_bytes=1, instructions_retired=2)
        self.assertEqual(ab.macos_workload_counters(wrapper), {
            "peak_footprint_bytes": None, "instructions_retired": None,
        })
        self.assertEqual(ab.macos_workload_counters(native)["peak_footprint_bytes"], 400)
