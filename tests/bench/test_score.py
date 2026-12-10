"""tools/bench/score.py: one elementary stream scores the same in every container whatever its tags and
timestamps say, scrambled frame order shows up as a lower score, and inputs that cannot be paired or are outside
the supported profile are refused.

Every fixture is generated here from ffmpeg's built-in test pattern (generated content, no external media).
Needs ffmpeg and ffprobe with libvmaf and libvpx-vp9; AV1 cases also need an AV1 encoder (libaom-av1, libsvtav1
or librav1e) and decoder. Without them the suite skips, unless BENCH_SCORE_REQUIRE_TOOLS=1 (CI) makes that a failure.
Run: python3 -m unittest tests/bench/test_score.py -v
"""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/bench'))
import score  # noqa: E402

FFMPEG = os.environ.get('BENCH_FFMPEG', 'ffmpeg')
FFPROBE = os.environ.get('BENCH_FFPROBE', 'ffprobe')
REQUIRE = os.environ.get('BENCH_SCORE_REQUIRE_TOOLS') == '1'
os.environ.setdefault('SVT_LOG', '1')  # SVT-AV1 prints its config banner to stderr otherwise
FRAMES = 24
SIZE = '160x96'
# Fast settings and a low bitrate so the encode is visibly lossy and the fixtures build in seconds.
VP9 = ['-c:v', 'libvpx-vp9', '-b:v', '150k', '-deadline', 'realtime', '-cpu-used', '8', '-g', '12']
AV1 = {
    'libaom-av1': ['-c:v', 'libaom-av1', '-b:v', '150k', '-usage', 'realtime', '-cpu-used', '10', '-g', '12'],
    'libsvtav1': ['-c:v', 'libsvtav1', '-b:v', '150k', '-preset', '12', '-g', '12'],
    'librav1e': ['-c:v', 'librav1e', '-b:v', '150k', '-speed', '10', '-g', '12'],
}


def ff_list(kind):
    out = subprocess.run([FFMPEG, '-hide_banner', f'-{kind}'], capture_output=True, text=True).stdout
    # -bsfs prints one name per line; the others print flags then the name.
    column = 0 if kind == 'bsfs' else 1
    return {line.split()[column] for line in out.splitlines() if len(line.split()) > column}


def tools():
    """(AV1 encoder args or None); raises SkipTest when the basics are missing."""
    missing = [tool for tool in (FFMPEG, FFPROBE) if not shutil.which(tool)]
    if not missing:
        filters, encoders, bsfs = ff_list('filters'), ff_list('encoders'), ff_list('bsfs')
        missing = [name for name, have in (('libvmaf', filters), ('shuffleframes', filters),
                                           ('libvpx-vp9', encoders), ('vp9_metadata', bsfs), ('setts', bsfs))
                   if name not in have]
    if missing:
        message = f'missing: {", ".join(missing)}'
        if REQUIRE:
            raise AssertionError(message)
        raise unittest.SkipTest(message)
    decoders, bsfs = ff_list('decoders'), ff_list('bsfs')
    can_decode = bool({'libdav1d', 'libaom-av1', 'av1'} & decoders) and 'av1_metadata' in bsfs
    av1 = next((args for name, args in AV1.items() if name in encoders), None) if can_decode else None
    if av1 is None and REQUIRE:
        raise AssertionError('no AV1 encoder, decoder or av1_metadata in this ffmpeg')
    return av1


def ffmpeg(*args):
    subprocess.run([FFMPEG, '-hide_banner', '-nostdin', '-loglevel', 'error', '-y', *map(str, args)], check=True)


class ScoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.av1 = tools()
        cls.tmp = tempfile.TemporaryDirectory()
        # Characters that break an unescaped filtergraph or a protocol prefix.
        cls.dir = Path(cls.tmp.name, "out dir:a,b;'[c]")
        cls.dir.mkdir()
        cls.ref = cls.dir / 'ref.y4m'
        ffmpeg('-f', 'lavfi', '-i', f'testsrc2=size={SIZE}:rate=30', '-frames:v', FRAMES, '-pix_fmt', 'yuv420p',
               cls.ref)
        cls.vp9 = cls.encode('vp9', VP9)
        cls.vp9_score = cls.score(cls.vp9['ivf'])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def encode(cls, name, args):
        """One elementary stream in IVF, MP4 and WebM (stream copies of the same packets)."""
        ivf = cls.dir / f'{name}.ivf'
        ffmpeg('-i', cls.ref, *args, '-an', '-f', 'ivf', ivf)
        out = {'ivf': ivf}
        for ext in ('mp4', 'webm'):
            out[ext] = cls.dir / f'{name}.{ext}'
            ffmpeg('-i', ivf, '-c', 'copy', out[ext])
        return out

    @classmethod
    def score(cls, distorted, reference=None):
        return score.score(reference or cls.ref, distorted, ffmpeg=FFMPEG, ffprobe=FFPROBE)

    def remux(self, src, name, *args):
        out = self.dir / name
        ffmpeg('-i', src, '-c', 'copy', *args, out)
        return out

    def assertSameScore(self, result, expected):
        self.assertEqual((result['vmaf'], result['psnr_y'], result['frames']),
                         (expected['vmaf'], expected['psnr_y'], expected['frames']))

    def check_containers(self, streams):
        base = self.score(streams['ivf'])
        self.assertEqual(base['frames'], FRAMES)
        identical = self.score(self.ref, self.ref)
        self.assertLess(base['vmaf'], identical['vmaf'])
        self.assertLess(base['psnr_y'], identical['psnr_y'])
        for ext in ('mp4', 'webm'):
            with self.subTest(container=ext):
                self.assertSameScore(self.score(streams[ext]), base)
        return base

    def test_vp9_scores_the_same_in_every_container(self):
        result = self.check_containers(self.vp9)
        json.dumps(result, allow_nan=False)

    def test_av1_scores_the_same_in_every_container(self):
        if self.av1 is None:
            self.skipTest('no AV1 encoder and decoder in this ffmpeg')
        streams = self.encode('av1', self.av1)
        base = self.check_containers(streams)
        tagged = self.remux(streams['ivf'], 'av1-tagged.webm', '-bsf:v',
                            'av1_metadata=color_primaries=1:transfer_characteristics=1:matrix_coefficients=1')
        self.assertSameScore(self.score(tagged), base)

    def test_bt709_tags_on_one_side_change_nothing(self):
        tagged = self.remux(self.vp9['ivf'], 'vp9-tagged.mp4', '-bsf:v', 'vp9_metadata=color_space=bt709')
        self.assertSameScore(self.score(tagged), self.vp9_score)

    def test_misleading_timestamps_change_nothing(self):
        # Irregular, growing gaps and a start offset: pairing by timestamp would mismatch most frames.
        for name, args in (('vp9-irregular.mkv', ['-bsf:v', 'setts=ts=N*N*7']),
                           ('vp9-offset.webm', ['-output_ts_offset', '3.5'])):
            with self.subTest(fixture=name):
                self.assertSameScore(self.score(self.remux(self.vp9['ivf'], name, *args)), self.vp9_score)

    def test_scrambled_frame_order_scores_lower(self):
        scrambled = self.dir / 'ref-scrambled.y4m'
        ffmpeg('-i', self.ref, '-vf', 'shuffleframes=1 0', '-pix_fmt', 'yuv420p', scrambled)
        result = self.score(self.vp9['ivf'], reference=scrambled)
        self.assertEqual(result['frames'], FRAMES)
        self.assertLess(result['vmaf'], self.vp9_score['vmaf'] - 1)
        self.assertLess(result['psnr_y'], self.vp9_score['psnr_y'] - 1)

    def test_differing_frame_counts_are_refused(self):
        short = self.dir / 'vp9-short.webm'
        ffmpeg('-i', self.vp9['ivf'], '-c', 'copy', '-frames:v', FRAMES - 2, short)
        with self.assertRaisesRegex(ValueError, 'frame counts differ'):
            self.score(short)

    def test_differing_dimensions_are_refused(self):
        wide = self.dir / 'vp9-wide.webm'
        ffmpeg('-i', self.ref, '-vf', 'scale=176:96', *VP9, wide)
        with self.assertRaisesRegex(ValueError, 'dimensions differ'):
            self.score(wide)

    def test_unsupported_profiles_are_refused(self):
        yuv444, full = self.dir / 'vp9-444.webm', self.dir / 'vp9-full.webm'
        ffmpeg('-i', self.ref, '-pix_fmt', 'yuv444p', *VP9, yuv444)
        # vp9_metadata does not rewrite the range bit, so the full-range case is encoded with it.
        ffmpeg('-i', self.ref, '-color_range', 'pc', *VP9, full)
        cases = {
            'pixel format': yuv444,
            'color_range': full,
            'color_space': self.remux(self.vp9['ivf'], 'vp9-2020.webm', '-bsf:v', 'vp9_metadata=color_space=bt2020'),
        }
        for what, path in cases.items():
            with self.subTest(case=what):
                with self.assertRaisesRegex(ValueError, f'{what}.*not supported'):
                    self.score(path)
                with self.assertRaisesRegex(ValueError, 'not supported'):
                    self.score(self.ref, reference=path)

    def test_missing_and_non_video_inputs_are_refused(self):
        text = self.dir / 'notes.txt'
        text.write_text('not a video\n')
        for path in (self.dir / 'absent.webm', text, self.dir):
            with self.subTest(path=path.name):
                with self.assertRaises(ValueError):
                    self.score(path)


if __name__ == '__main__':
    unittest.main()
