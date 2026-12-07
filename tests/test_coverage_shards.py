"""actions/coverage-shards: recorded slow tests are spread over the coverage shards, each run once."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'actions/coverage-shards'))
import coverage_shards  # noqa: E402

TIMES = {
    ('app-gpu', 'tests::blur'): 690.0,
    ('app-track', 'stabilize::tests::huge_fps'): 560.0,
    ('app-ui::it', 'ui_pick::at_2x'): 380.0,
    ('app-gpu', 'tests::fx_distort::turbulent'): 320.0,
    ('app-engine', 'tests::pick_4k'): 420.0,
    ('app-ui::it', 'ui_pick::at_1_5x'): 270.0,
    ('app-effects', 'distort2::tests::unbounded'): 120.0,
}


class PlanTests(unittest.TestCase):
    def test_every_listed_test_goes_to_exactly_one_shard(self):
        for shards in (1, 2, 4, 9):
            with self.subTest(shards=shards):
                plan, _ = coverage_shards.assign(TIMES, shards)
                dealt = [test for shard in plan for test in shard]
                self.assertCountEqual(dealt, TIMES)

    def test_the_slowest_shard_is_lighter_than_a_count_split_can_make_it(self):
        # Four shards: any split by count can put the two slowest tests on one shard.
        _, loads = coverage_shards.assign(TIMES, 4)
        self.assertLess(max(loads), 690.0 + 560.0)
        self.assertLessEqual(max(loads) - min(loads), max(TIMES.values()))

    def test_filtersets_name_this_shards_tests_and_exclude_every_listed_one(self):
        heavy, rest = coverage_shards.plan_filters(TIMES, 1, 4)
        plan, _ = coverage_shards.assign(TIMES, 4)
        for binary, test in plan[0]:
            self.assertIn(f'(binary_id(={binary}) & test(={test}))', heavy)
        for binary, test in plan[1]:
            self.assertNotIn(f'test(={test}))', heavy)
        self.assertTrue(rest.startswith('not ('))
        for binary, test in TIMES:
            self.assertIn(f'(binary_id(={binary}) & test(={test}))', rest)

    def test_no_times_plan_nothing(self):
        self.assertEqual(coverage_shards.plan_filters({}, 2, 4), ('', ''))
        with self.assertRaises(ValueError):
            coverage_shards.plan_filters(TIMES, 5, 4)

    def test_times_file_rejects_what_could_break_a_filterset(self):
        self.assertEqual(coverage_shards.parse_times('# comment\n\n12.5 app-gpu tests::blur  # why\n'),
                         {('app-gpu', 'tests::blur'): 12.5})
        for text in ('1 app tests::a) | all()\n', 'x app tests::a\n', '1 app\n', '1 a t\n2 a t\n', '-1 a t\n',
                     'nan a t\n'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                coverage_shards.parse_times(text)


class RecordTests(unittest.TestCase):
    def test_records_the_median_of_tests_slow_in_some_run(self):
        run1 = ('2026-12-07T07:00:00.1Z         PASS [ 689.968s] (12/1941) app-gpu tests::blur\n'
                '2026-12-07T07:00:00.1Z         SLOW [> 60.000s] app-gpu tests::blur\n'
                '2026-12-07T07:00:00.1Z         PASS [   0.100s] (13/1941) app-gpu tests::quick\n')
        run2 = '        PASS [ 200.000s] (1/9) app-gpu tests::blur\n        FAIL [  70.000s] (2/9) app-ui::it ui::slow\n'
        run3 = '        PASS [ 300.000s] app-gpu tests::blur\n'
        times = coverage_shards.parse_times(coverage_shards.record([run1, run2, run3], 60))
        self.assertEqual(set(times), {('app-gpu', 'tests::blur'), ('app-ui::it', 'ui::slow')})
        self.assertGreater(times[('app-gpu', 'tests::blur')], 200.0)
        self.assertLess(times[('app-gpu', 'tests::blur')], 689.968)


class ShardStepTests(unittest.TestCase):
    def setUp(self):
        workflow = yaml.load((ROOT / '.github/workflows/sonarcloud.yml').read_text(), Loader=yaml.BaseLoader)
        self.step = next(s for s in workflow['jobs']['coverage']['steps'] if s.get('name') == "Run this shard's tests")

    def run_step(self, heavy, other, exits):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # A fake cargo: logs its arguments, writes a profile and exits with the next listed code.
            (root / 'cargo').write_text(
                '#!/bin/bash\nprintf "%s\\n" "$*" >> calls\nmkdir -p profraw\ntouch profraw/t.profraw\n'
                'n=$(wc -l < calls)\nexit "$(sed -n "${n}p" exits)"\n')
            (root / 'cargo').chmod(0o755)
            (root / 'exits').write_text(''.join(f'{code}\n' for code in exits))
            result = subprocess.run(
                ['bash', '-e', '-o', 'pipefail', '-c', self.step['run']], cwd=tmp, capture_output=True, text=True,
                env={**os.environ, 'SHARD': '2', 'TOTAL_SHARDS': '4', 'HEAVY_TESTS': heavy, 'OTHER_TESTS': other,
                     'PATH': f"{tmp}:{os.environ['PATH']}", 'GITHUB_STEP_SUMMARY': str(root / 'summary')})
            calls = (root / 'calls').read_text().splitlines()
            status = (root / 'profdata/shard-2.status').read_text().strip() if result.returncode == 0 else None
            return result, calls, status

    def test_without_times_one_count_partition(self):
        result, calls, status = self.run_step('', '', [0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn('--partition count:2/4', calls[0])
        self.assertNotIn('-E', calls[0].split())

    def test_slow_tests_by_name_then_the_others_by_partition(self):
        result, calls, status = self.run_step('(binary_id(=a) & test(=t))', 'not (x)', [0, 0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 2)
        self.assertIn('-E (binary_id(=a) & test(=t))', calls[0])
        self.assertNotIn('--partition', calls[0])
        self.assertIn('--partition count:2/4 -E not (x)', calls[1])
        self.assertEqual(status, '0')

    def test_a_shard_without_slow_tests_runs_only_its_partition(self):
        result, calls, _ = self.run_step('', 'not (x)', [0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn('--partition count:2/4 -E not (x)', calls[0])

    def test_a_failing_test_in_either_run_is_recorded_and_a_runner_error_fails(self):
        for exits, recorded in (([100, 0], '100'), ([0, 100], '100'), ([100, 100], '100')):
            with self.subTest(exits=exits):
                result, calls, status = self.run_step('h', 'not (x)', exits)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(calls), 2)
                self.assertEqual(status, recorded)
        for exits in ([0, 4], [4]):
            with self.subTest(exits=exits):
                result, _, _ = self.run_step('h', 'not (x)', exits)
                self.assertEqual(result.returncode, 4)


if __name__ == '__main__':
    unittest.main()
