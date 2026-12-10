"""refset/manifest.py and refset/media.sh: the shipped REFSET manifest loads with the planned cases, survives a
dump/load round trip, refuses unknown keys and inconsistent entries, names only locked media, and the portable
fixtures regenerate to the locked bytes. Needs bash and Python >= 3.11; no ffmpeg (pinned fixtures are checked by
the media self-test on CI: `bash refset/media.sh OUT` twice, then compare OUT/media.sha256).
Run: python3 -m unittest tests/refset/test_manifest.py -v
"""
from pathlib import Path
import copy
import importlib.util
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
REFSET = ROOT / 'refset'
_spec = importlib.util.spec_from_file_location('refset_manifest', REFSET / 'manifest.py')
manifest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(manifest)


def media_list():
    out = subprocess.run(['bash', str(REFSET / 'media.sh'), '--list'], check=True, capture_output=True, text=True)
    return {line.split('\t')[0]: line.split('\t')[1] for line in out.stdout.splitlines()}


class ShippedManifest(unittest.TestCase):
    def setUp(self):
        self.cases = manifest.load_manifest(REFSET / 'refset.toml')

    def test_has_the_planned_cases_in_order_and_a_runnable_smoke(self):
        planned = ['T0', 'T0-demo'] + [f'F{i}' for i in range(1, 6)] + [f'E{i}' for i in range(1, 6)]
        self.assertEqual([c for c in self.cases if c != 'SMOKE'], planned)
        smoke = self.cases['SMOKE']
        self.assertEqual((smoke['tier'], smoke['status'], smoke['edits'], smoke['formats']),
                         (0, 'ready', ['e0'], ['h264']))
        self.assertTrue(any(m.endswith('.mp4') for m in smoke['media']))

    def test_only_cases_runnable_here_are_ready(self):
        ready = {c for c, e in self.cases.items() if e['status'] == 'ready'}
        self.assertEqual(ready, {'T0', 'T0-demo', 'SMOKE'})
        for cid, entry in self.cases.items():
            if entry['status'] == 'adapter':
                self.assertTrue(entry['adapter'], cid)

    def test_every_media_name_is_generated_and_locked(self):
        generated = media_list()
        locked = manifest.read_lock(REFSET / 'media.sha256')
        named = {m for e in self.cases.values() for m in e.get('media', [])}
        self.assertLessEqual(named, set(generated))
        self.assertLessEqual(named, locked)
        portable = {n for n, kind in generated.items() if kind == 'portable'}
        self.assertLessEqual(portable, locked)

    def test_round_trip(self):
        text = manifest.dump_manifest(self.cases)
        again = manifest.loads_manifest(text)
        self.assertEqual(again, self.cases)
        self.assertEqual(list(again), list(self.cases))
        self.assertEqual(manifest.dump_manifest(again), text)


class Refusals(unittest.TestCase):
    def setUp(self):
        self.cases = manifest.load_manifest(REFSET / 'refset.toml')

    @staticmethod
    def text(cases):
        # Written by hand: dump_manifest would refuse a broken entry before loads_manifest sees it.
        lines = [f'schema = {manifest.SCHEMA}']
        for entry in cases.values():
            lines += ['', '[[case]]'] + [f'{k} = {manifest._value(v)}' for k, v in entry.items()]
        return '\n'.join(lines) + '\n'

    def refused(self, cid, change):
        cases = copy.deepcopy(self.cases)
        change(cases[cid])
        with self.assertRaises(manifest.ManifestError):
            manifest.loads_manifest(self.text(cases))

    def test_the_unchanged_text_loads(self):
        self.assertEqual(manifest.loads_manifest(self.text(self.cases)), self.cases)

    def test_unknown_keys(self):
        self.refused('E2', lambda c: c.update(colour='red'))
        with self.assertRaises(manifest.ManifestError):
            manifest.loads_manifest('extra = 1\n' + manifest.dump_manifest(self.cases))

    def test_inconsistent_entries(self):
        mutations = {
            'tier outside 0-2': ('E2', lambda c: c.update(tier=3)),
            'tier as bool': ('E2', lambda c: c.update(tier=True)),
            're-export without e0': ('E1', lambda c: c.update(edits=['e1', 'e2'])),
            'edits out of order': ('E2', lambda c: c.update(edits=['e1', 'e0'])),
            'unknown edit': ('E2', lambda c: c.update(edits=['e0', 'e9'])),
            'duplicate format': ('E5', lambda c: c.update(formats=['vp9', 'vp9'])),
            'unknown format': ('E5', lambda c: c.update(formats=['mpeg2'])),
            'vmaf with no format': ('F5', lambda c: c.update(formats=[])),
            'ready without run': ('SMOKE', lambda c: c.pop('run')),
            'ready with adapter list': ('SMOKE', lambda c: c.update(adapter=['x'])),
            'adapter without requirements': ('E2', lambda c: c.update(adapter=[])),
            'adapter with run': ('E2', lambda c: c.update(run=['x'])),
            'tier 0 needing an adapter': ('E2', lambda c: c.update(tier=0)),
            'app not matching id': ('F5', lambda c: c.update(app='effectcraft')),
            'missing required key': ('E3', lambda c: c.pop('validates')),
            'bad ledger id': ('E3', lambda c: c.update(validates=['L94/L95'])),
            'ready media without {media}': ('SMOKE', lambda c: c.update(run=['true'])),
        }
        for name, (cid, change) in mutations.items():
            with self.subTest(name):
                self.refused(cid, change)

    def test_duplicate_id(self):
        text = manifest.dump_manifest(self.cases)
        block = text[text.index('[[case]]\nid = "E5"'):text.index('[[case]]\nid = "SMOKE"')]
        with self.assertRaises(manifest.ManifestError):
            manifest.loads_manifest(text + '\n' + block)

    def test_media_missing_from_the_lock(self):
        locked = manifest.read_lock(REFSET / 'media.sha256')
        with self.assertRaises(manifest.ManifestError):
            manifest.loads_manifest(manifest.dump_manifest(self.cases), locked - {'still6000x4000_rgb.png'})


class PortableMedia(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)

    def run_media(self, refset_dir):
        return subprocess.run(['bash', str(refset_dir / 'media.sh'), str(self.tmpdir / 'out'), '--portable-only'],
                              capture_output=True, text=True)

    def test_portable_fixtures_match_the_lock(self):
        result = self.run_media(REFSET)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_changed_portable_byte_fails_the_check(self):
        copy_dir = self.tmpdir / 'refset'
        copy_dir.mkdir()
        shutil.copy(REFSET / 'media.sh', copy_dir)
        lock = (REFSET / 'media.sha256').read_text().splitlines()
        first = next(i for i, line in enumerate(lock) if line and not line.startswith('#'))
        lock[first] = ('0' if lock[first][0] != '0' else '1') + lock[first][1:]
        (copy_dir / 'media.sha256').write_text('\n'.join(lock) + '\n')
        result = self.run_media(copy_dir)
        self.assertEqual(result.returncode, 1)
        self.assertIn('MISMATCH portable', result.stderr)


if __name__ == '__main__':
    unittest.main()
