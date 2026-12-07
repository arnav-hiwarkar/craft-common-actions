"""The shared drop-caches workflow: which cache entries of the run's branch it deletes."""
from pathlib import Path
import json
import os
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
FAKE_GH = ROOT / 'tests/fixtures/fake-gh'
WORKFLOW = yaml.load((ROOT / '.github/workflows/drop-caches.yml').read_text(), Loader=yaml.BaseLoader)
JOB = WORKFLOW['jobs']['drop']
DELETE = next(s for s in JOB['steps'] if s.get('name') == 'Delete matching entries')


def entry(cache_id, key):
    return {'id': cache_id, 'key': key, 'size_in_bytes': 1000}


class DropCachesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        # The retries wait 15 seconds each; the tests do not.
        sleep = self.state / 'bin/sleep'
        sleep.parent.mkdir()
        sleep.write_text('#!/bin/sh\necho "$*" >> "$FAKE_GH_DIR/sleeps"\n')
        sleep.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_step(self, listings, pattern, fail_delete=''):
        for n, entries in enumerate(listings):
            (self.state / f'caches-{n}.json').write_text(json.dumps({'actions_caches': entries}))
        env = {**os.environ, 'FAKE_GH_DIR': str(self.state), 'FAKE_GH_FAIL_DELETE': fail_delete,
               'PATH': f'{self.state / "bin"}:{FAKE_GH}:{os.environ["PATH"]}',
               'GH_TOKEN': 'token', 'REPO': 'example/app', 'REF': 'refs/heads/main', 'PATTERN': pattern}
        result = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', DELETE['run']],
                                env=env, capture_output=True, text=True)
        calls = [json.loads(line) for line in (self.state / 'calls.jsonl').read_text().splitlines()]
        deleted = [c[-2].rsplit('/', 1)[-1] for c in calls if 'DELETE' in c]
        listed = [c for c in calls if '--paginate' in c]
        return result, deleted, listed

    def test_deletes_only_matching_entries_of_the_runs_branch(self):
        result, deleted, listed = self.run_step(
            [[entry(1, 'freebsd-cargo-v3-abc'), entry(2, 'freebsd-14.3-image'), entry(3, 'x-freebsd-cargo-')]],
            '^freebsd-cargo-')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deleted, ['1'])
        self.assertIn('ref=refs/heads/main', listed[0][2])

    def test_waits_for_an_entry_the_list_does_not_show_yet(self):
        result, deleted, listed = self.run_step([[], [], [entry(7, 'a-gate-nightly-windows-b')]],
                                                '-gate-nightly-windows-')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deleted, ['7'])
        self.assertEqual(len(listed), 3)

    def test_gives_up_quietly_when_nothing_matches(self):
        result, deleted, listed = self.run_step([[entry(1, 'gate-linux')]], '-package-')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deleted, [])
        self.assertEqual(len(listed), 4)
        self.assertIn('No entry on refs/heads/main matches -package-', result.stdout)

    def test_a_failed_delete_warns_and_the_rest_still_go(self):
        result, deleted, _ = self.run_step([[entry(1, 'p-a'), entry(2, 'p-b')]], '^p-', fail_delete='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deleted, ['1', '2'])
        self.assertIn('::warning::could not delete p-a', result.stdout)

    def test_hardened_and_least_privilege(self):
        self.assertEqual(WORKFLOW['permissions'], {})
        self.assertEqual(JOB['permissions'], {'actions': 'write'})
        harden = JOB['steps'][0]
        self.assertRegex(harden['uses'], r'^step-security/harden-runner@[0-9a-f]{40}$')
        self.assertEqual(harden['with']['egress-policy'], 'audit')
        self.assertNotIn('${{', DELETE['run'])


if __name__ == '__main__':
    unittest.main()
