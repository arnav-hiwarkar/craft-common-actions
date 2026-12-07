"""The shared failure-issue workflow: when it opens, updates and closes a workflow's issue."""
from pathlib import Path
import json
import os
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
FAKE_GH = ROOT / 'tests/fixtures/fake-gh'
WORKFLOW = yaml.load((ROOT / '.github/workflows/failure-issue.yml').read_text(), Loader=yaml.BaseLoader)
JOB = WORKFLOW['jobs']['track']
TRACK = next(s for s in JOB['steps'] if s.get('name', '').startswith('Open, update or close'))


def job(name, conclusion):
    return {'name': name, 'conclusion': conclusion}


class FailureIssueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_step(self, conclusion, issues=(), jobs=(), event='push'):
        (self.state / 'issues.json').write_text(json.dumps(list(issues)))
        (self.state / 'jobs.json').write_text(json.dumps({'jobs': list(jobs)}))
        env = {**os.environ, 'FAKE_GH_DIR': str(self.state), 'PATH': f'{FAKE_GH}:{os.environ["PATH"]}',
               'GH_TOKEN': 'token', 'GH_REPO': 'example/app', 'LABEL': 'ci-failure', 'WORKFLOW': 'CI',
               'BRANCH': 'main', 'EVENT': event, 'RUN_ID': '42', 'RUN_URL': 'https://example/runs/42',
               'SHA': '0123456789abcdef', 'CONCLUSION': conclusion}
        result = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', TRACK['run']],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in (self.state / 'calls.jsonl').read_text().splitlines()]
        return [c for c in calls if c[:2] not in (['issue', 'list'], ['run', 'view'])]

    def test_a_first_failure_opens_an_issue_naming_the_failed_jobs(self):
        writes = self.run_step('failure', jobs=[job('gate / test', 'failure'), job('lint', 'success'),
                                                job('gate / windows', 'timed_out')])
        create = next(c for c in writes if c[:2] == ['issue', 'create'])
        self.assertEqual(create[create.index('--title') + 1], 'CI is failing on main')
        self.assertEqual(create[create.index('--label') + 1], 'ci-failure')
        body = create[create.index('--body') + 1]
        self.assertIn('gate / test, gate / windows', body)
        self.assertIn('0123456', body)
        self.assertNotIn('lint', body)

    def test_a_later_failure_comments_on_the_open_issue(self):
        writes = self.run_step('failure', issues=[{'number': 5, 'title': 'CI is failing on main'}],
                               jobs=[job('gate', 'failure')])
        self.assertEqual([c[:3] for c in writes], [['issue', 'comment', '5']])

    def test_a_scheduled_failure_gets_its_own_issue(self):
        writes = self.run_step('failure', issues=[{'number': 5, 'title': 'CI is failing on main'}],
                               jobs=[job('gate', 'failure')], event='schedule')
        create = next(c for c in writes if c[:2] == ['issue', 'create'])
        self.assertEqual(create[create.index('--title') + 1], 'CI (scheduled) is failing on main')

    def test_a_pass_that_ran_something_closes_the_issue(self):
        writes = self.run_step('success', issues=[{'number': 5, 'title': 'CI is failing on main'}],
                               jobs=[job('gate / main CI turn', 'success'), job('gate / test', 'success')])
        self.assertEqual([c[:3] for c in writes], [['issue', 'comment', '5'], ['issue', 'close', '5']])

    def test_a_superseded_pass_leaves_the_issue_open(self):
        writes = self.run_step('success', issues=[{'number': 5, 'title': 'CI is failing on main'}],
                               jobs=[job('gate / main CI turn', 'success'), job('gate / test', 'skipped')])
        self.assertEqual(writes, [])

    def test_a_pass_without_an_issue_writes_nothing(self):
        self.assertEqual(self.run_step('success', jobs=[job('gate', 'success')]), [])

    def test_hardened_and_least_privilege(self):
        self.assertEqual(WORKFLOW['permissions'], {})
        self.assertEqual(JOB['permissions'], {'actions': 'read', 'issues': 'write'})
        harden = JOB['steps'][0]
        self.assertRegex(harden['uses'], r'^step-security/harden-runner@[0-9a-f]{40}$')
        self.assertEqual(harden['with']['egress-policy'], 'audit')
        self.assertNotIn('${{', TRACK['run'])


if __name__ == '__main__':
    unittest.main()
