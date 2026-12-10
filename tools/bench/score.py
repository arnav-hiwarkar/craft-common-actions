#!/usr/bin/env python3
"""Score a distorted video against its reference with VMAF and PSNR-Y, for the bench gate.

ffmpeg and ffprobe run as separate processes (a CI and test oracle only; nothing here ships in an app).

Two scoring traps this guards against:
- Colour tags: when only one side is tagged, ffmpeg converts that side before libvmaf sees it, so an untagged
  reference scored a BT.709-tagged export far too low. Both sides get identical tags here, after the profile
  check below has proven both streams already hold that profile, so no conversion happens.
- Timestamps: libvmaf pairs frames by timestamp, and WebM stores millisecond timestamps, so a 30 fps WebM was
  scored against the wrong reference frames. Both sides are renumbered by frame index (settb=AVTB, setpts=N), so
  frame i is always scored against frame i whatever the container says.

Frame counts and dimensions must match exactly; the scorer refuses to guess a pairing. Only one profile is
supported so far: 8-bit 4:2:0, limited range, BT.709 (or untagged, read as BT.709). Anything else raises
ValueError instead of returning a number that means something else.

Usage: score.py REFERENCE DISTORTED [--ffmpeg PATH] [--ffprobe PATH]  (prints one JSON object)
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

PROFILE = 'sdr-bt709-limited-yuv420p'
PIX_FMT = 'yuv420p'
# ffprobe names for "no tag"; these read as the profile's values.
UNTAGGED = {None, '', 'unknown', 'unspecified', 'reserved'}
TAGS = {'color_range': 'tv', 'color_space': 'bt709', 'color_primaries': 'bt709', 'color_transfer': 'bt709'}
FORCE_TAGS = 'setparams=range=limited:colorspace=bt709:color_primaries=bt709:color_trc=bt709'
PROBE_FIELDS = 'codec_name,width,height,pix_fmt,nb_read_frames,' + ','.join(TAGS)


def probe(path: Path, ffprobe: str) -> dict:
    """The first video stream's shape, profile tags and decoded frame count."""
    proc = subprocess.run([ffprobe, '-v', 'error', '-select_streams', 'v:0', '-count_frames',
                           '-show_entries', f'stream={PROBE_FIELDS}', '-of', 'json', f'file:{path}'],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise ValueError(f'{path}: ffprobe cannot read it: {proc.stderr.strip()[-500:]}')
    streams = json.loads(proc.stdout or '{}').get('streams') or []
    if not streams:
        raise ValueError(f'{path}: no video stream')
    stream = streams[0]
    if stream.get('pix_fmt') != PIX_FMT:
        raise ValueError(f'{path}: pixel format {stream.get("pix_fmt")!r} is not supported; '
                         f'only the {PROFILE} profile is')
    for key, want in TAGS.items():
        if stream.get(key) not in UNTAGGED and stream.get(key) != want:
            raise ValueError(f'{path}: {key}={stream.get(key)!r} is not supported; only the {PROFILE} profile is')
    try:
        frames = int(stream.get('nb_read_frames'))
    except (TypeError, ValueError):
        raise ValueError(f'{path}: frame count unknown') from None
    if frames < 1:
        raise ValueError(f'{path}: no decodable frames')
    return {'codec': stream.get('codec_name'), 'width': stream.get('width'), 'height': stream.get('height'),
            'frames': frames}


def _finite(value, what: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'libvmaf gave no {what}') from None
    if not math.isfinite(number):
        raise ValueError(f'libvmaf gave a non-finite {what}: {value!r}')
    return number


def score(reference: Path, distorted: Path, *, ffmpeg: str = 'ffmpeg', ffprobe: str = 'ffprobe') -> dict:
    """VMAF and PSNR-Y of `distorted` against `reference`, frame i against frame i.

    Raises ValueError when the inputs cannot be scored as one profile with one pairing (missing file, no video,
    unsupported profile, differing dimensions or frame counts, non-finite result). ffmpeg failures propagate as
    subprocess.CalledProcessError.
    """
    ref_path, dist_path = Path(reference).resolve(), Path(distorted).resolve()
    for path in (ref_path, dist_path):
        if not path.is_file():
            raise ValueError(f'{path}: not a file')
    ref, dist = probe(ref_path, ffprobe), probe(dist_path, ffprobe)
    if (ref['width'], ref['height']) != (dist['width'], dist['height']):
        raise ValueError(f'dimensions differ: reference {ref["width"]}x{ref["height"]}, '
                         f'distorted {dist["width"]}x{dist["height"]}')
    if ref['frames'] != dist['frames']:
        raise ValueError(f'frame counts differ: reference {ref["frames"]}, distorted {dist["frames"]}')

    # libvmaf's distorted input comes first.
    graph = (f'[0:v:0]{FORCE_TAGS},settb=AVTB,setpts=N[d];[1:v:0]{FORCE_TAGS},settb=AVTB,setpts=N[r];'
             f'[d][r]libvmaf=feature=name=psnr:n_threads={os.cpu_count() or 1}:log_fmt=json:log_path=vmaf.json')
    # Run in a private directory so the log path needs no filtergraph escaping whatever TMPDIR holds.
    with tempfile.TemporaryDirectory(prefix='bench-score-') as work:
        subprocess.run([ffmpeg, '-hide_banner', '-nostdin', '-loglevel', 'error',
                        '-i', f'file:{dist_path}', '-i', f'file:{ref_path}',
                        '-lavfi', graph, '-f', 'null', '-'], cwd=work, check=True)
        try:
            log = json.loads(Path(work, 'vmaf.json').read_text())
        except (OSError, ValueError) as error:
            raise ValueError(f'libvmaf wrote no readable log: {error}') from None

    scored = len(log.get('frames') or [])
    if scored != ref['frames']:
        raise ValueError(f'libvmaf scored {scored} frames, expected {ref["frames"]}')
    pooled = log.get('pooled_metrics') or {}
    vmaf, psnr_y = pooled.get('vmaf') or {}, pooled.get('psnr_y') or {}
    return {
        'vmaf': _finite(vmaf.get('mean'), 'VMAF mean'),
        'vmaf_min': _finite(vmaf.get('min'), 'VMAF min'),
        'vmaf_harmonic_mean': _finite(vmaf.get('harmonic_mean'), 'VMAF harmonic mean'),
        'psnr_y': _finite(psnr_y.get('mean'), 'PSNR-Y mean'),
        'frames': scored,
        'width': ref['width'],
        'height': ref['height'],
        'profile': PROFILE,
        'reference_codec': ref['codec'],
        'distorted_codec': dist['codec'],
        'libvmaf_version': log.get('version'),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('reference', type=Path)
    parser.add_argument('distorted', type=Path)
    parser.add_argument('--ffmpeg', default='ffmpeg')
    parser.add_argument('--ffprobe', default='ffprobe')
    args = parser.parse_args(argv)
    try:
        result = score(args.reference, args.distorted, ffmpeg=args.ffmpeg, ffprobe=args.ffprobe)
    except ValueError as error:
        print(f'score: {error}', file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
