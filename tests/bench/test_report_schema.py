"""The export-report v1 schema and its reader (tools/bench/report.py): today's EffectCraft and FilmCraft --json
reports parse, anything they leave out reads as unknown (null) and never as zero, and a document that claims v1 but
breaks the schema is refused. Fixtures are source-derived; see report-fixtures/README.md."""
from pathlib import Path
import copy
import importlib.util
import io
import json
import contextlib
import unittest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().with_name('report-fixtures')
_spec = importlib.util.spec_from_file_location('bench_report', ROOT / 'tools/bench/report.py')
report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report)


def load(name: str):
    return json.loads((FIXTURES / name).read_text())


class EffectCraftRender(unittest.TestCase):
    def test_reads_every_rendered_item_with_its_stages(self):
        doc = report.normalize_report(load('ec-render.json'), 'effectcraft')
        self.assertEqual(doc['source'], 'effectcraft-cli render --json')
        self.assertEqual([j['name'] for j in doc['jobs']], ['Main', 'Titles'])
        main = doc['jobs'][0]
        for stage in ('render_seconds', 'encode_seconds', 'write_seconds'):
            self.assertLessEqual(main['stages'][stage], main['wall_seconds'])
        self.assertIsNotNone(main['engine']['encoder'])

    def test_a_stage_or_counter_left_out_is_unknown_not_zero(self):
        main, titles = report.normalize_report(load('ec-render.json'), 'ec')['jobs']
        # Main: no encode_write stage and no gpu_fallback_frames key; Titles (image sequence): no encode stage.
        self.assertIsNone(main['stages']['encode_write_seconds'])
        self.assertIsNone(main['counters']['gpu_fallback_frames'])
        self.assertIsNone(titles['stages']['encode_seconds'])
        self.assertGreater(titles['counters']['gpu_fallback_frames'], 0)
        self.assertIsNone(main['output']['bytes'])
        self.assertIsNone(main['engine']['declines'])

    def test_an_item_without_timing_keeps_its_render_time(self):
        job, = report.normalize_report(load('ec-render-no-timing.json'), 'effectcraft')['jobs']
        self.assertGreater(job['wall_seconds'], 0)
        self.assertIsNone(job['frames'])
        self.assertTrue(all(v is None for v in job['stages'].values()))

    def test_the_cli_error_object_is_not_a_report(self):
        with self.assertRaisesRegex(ValueError, 'error'):
            report.normalize_report({'error': 'no such comp'}, 'effectcraft')

    def test_a_wrongly_typed_field_is_refused(self):
        bad = load('ec-render.json')
        bad['rendered'][0]['timing']['frames'] = '120'
        with self.assertRaisesRegex(ValueError, 'frames'):
            report.normalize_report(bad, 'effectcraft')


class FilmCraftExport(unittest.TestCase):
    def test_reads_the_waited_export_result(self):
        job, = report.normalize_report(load('fc-export.json'), 'filmcraft')['jobs']
        self.assertEqual(job['engine']['encoder_kind'], 'software')
        self.assertGreater(job['output']['bytes'], 0)
        # the range warning of the command and the encoder's fallback warning both survive
        self.assertEqual(len(job['warnings']), 2)
        self.assertEqual(job['counters']['offline_media'], 0)

    def test_what_filmcraft_does_not_measure_is_unknown(self):
        job, = report.normalize_report(load('fc-export-audio.json'), 'fc')['jobs']
        self.assertTrue(all(v is None for v in job['stages'].values()))
        self.assertIsNone(job['engine']['encoder'])
        self.assertIsNone(job['engine']['encoder_kind'])
        self.assertIsNone(job['counters']['offline_media'])
        self.assertIsNone(job['counters']['gpu_fallback_frames'])

    def test_reads_one_job_per_added_queue_item(self):
        doc = report.normalize_report(load('fc-export-queue.json'), 'filmcraft')
        self.assertEqual(doc['source'], 'filmcraft-cli export --queue --json')
        a, b = doc['jobs']
        self.assertEqual(a['engine']['encoder_kind'], 'hardware')
        self.assertEqual(a['counters']['offline_media'], 1)
        self.assertEqual(len(b['output']['extra_files']), 1)

    def test_an_unfinished_export_is_not_a_report(self):
        pending = load('fc-export.json')
        pending['result'] = None
        with self.assertRaisesRegex(ValueError, 'not finished'):
            report.normalize_report(pending, 'filmcraft')
        queue = load('fc-export-queue.json')
        queue['items'][1]['status'] = 'encoding'
        with self.assertRaisesRegex(ValueError, 'items\\[1\\]'):
            report.normalize_report(queue, 'filmcraft')

    def test_another_apps_report_is_refused(self):
        with self.assertRaises(ValueError):
            report.normalize_report(load('ec-render.json'), 'filmcraft')
        with self.assertRaises(ValueError):
            report.normalize_report(load('fc-export.json'), 'effectcraft')


class Canonical(unittest.TestCase):
    def test_a_full_report_reads_back_unchanged(self):
        full = load('canonical-v1.json')
        self.assertEqual(report.normalize_report(copy.deepcopy(full), 'effectcraft'), full)

    def test_a_sparse_report_fills_unknowns_with_null(self):
        job, = (doc := report.normalize_report(load('canonical-v1-sparse.json'), 'filmcraft'))['jobs']
        self.assertIsNone(job['wall_seconds'])
        self.assertIsNone(job['counters']['gpu_fallback_frames'])
        self.assertIsNone(doc['environment']['energy_j'])
        self.assertIsNone(doc['environment']['thermal_state'])
        self.assertIsNone(doc['probes'])
        self.assertEqual(job['warnings'], [])

    def test_every_adapter_output_is_itself_valid_canonical(self):
        for name, app in (('ec-render.json', 'effectcraft'), ('fc-export.json', 'filmcraft'),
                          ('fc-export-queue.json', 'filmcraft')):
            doc = report.normalize_report(load(name), app)
            doc['source'] = 'canonical'
            self.assertEqual(report.normalize_report(copy.deepcopy(doc), app), doc, name)

    def test_malformed_canonical_reports_are_refused(self):
        def broken(change):
            doc = load('canonical-v1.json')
            change(doc)
            return doc

        cases = {
            'other version': lambda d: d.update(schema='craft.export-report/v2'),
            'app mismatch': lambda d: d.update(app='filmcraft'),
            'no jobs': lambda d: d.update(jobs=[]),
            'negative seconds': lambda d: d['jobs'][0].update(wall_seconds=-1),
            'non-finite seconds': lambda d: d['jobs'][0].update(wall_seconds=float('inf')),
            'bool as count': lambda d: d['jobs'][0].update(frames=True),
            'float as count': lambda d: d['jobs'][0]['counters'].update(gpu_fallback_frames=1.5),
            'typo key': lambda d: d['jobs'][0].update(wall_second=1.0),
            'unknown stage': lambda d: d['jobs'][0]['stages'].update(color_seconds=1.0),
            'thermal enum': lambda d: d['environment'].update(thermal_state='hot'),
            'decline stage': lambda d: d['jobs'][0]['engine']['declines'][0].update(stage='mux'),
            'bad sha256': lambda d: d['probes']['outputs'][0].update(sha256='XYZ'),
            'probe type': lambda d: d['probes']['memory'].update(peak_phys_footprint_bytes='800MB'),
            'not an object': lambda d: d['jobs'].append('job'),
        }
        for label, change in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                report.normalize_report(broken(change), 'effectcraft')
        with self.assertRaises(ValueError):
            report.normalize_report(['not', 'an', 'object'], 'effectcraft')
        with self.assertRaises(ValueError):
            report.normalize_report(load('canonical-v1.json'), 'photocraft')

    def test_probes_from_the_app_pass_through_checked(self):
        payload = load('ec-render.json')
        payload['probes'] = {'memory': {'peak_phys_footprint_bytes': 1 << 30}, 'threads': {'rayon': 10}}
        doc = report.normalize_report(payload, 'effectcraft')
        self.assertEqual(doc['probes']['threads']['rayon'], 10)
        payload['probes']['threads']['rayon'] = -2
        with self.assertRaises(ValueError):
            report.normalize_report(payload, 'effectcraft')


class Cli(unittest.TestCase):
    def test_prints_v1_or_fails_with_the_reason(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(report.main(['fc', str(FIXTURES / 'fc-export.json')]), 0)
        self.assertEqual(json.loads(out.getvalue())['schema'], report.SCHEMA_ID)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(report.main(['ec', str(FIXTURES / 'fc-export.json')]), 1)
        self.assertIn('rendered', err.getvalue())


if __name__ == '__main__':
    unittest.main()
