#!/usr/bin/env bash
# Generate the REFSET media fixtures and check them against the lock (refset/media.sha256).
#
#   bash refset/media.sh OUTPUT_DIR [--portable-only] [--allow-unlocked] [--update-lock]
#   bash refset/media.sh --list
#
# Every fixture is original work generated here from our own inputs (clean-room standard, "Fixtures": a file we
# generate with a committed script). No download, no fixture in git. Two kinds:
#   portable  Python standard library only, no compression: the same bytes on every host and Python version.
#   pinned    encoded by ffmpeg (run as a separate process, never linked) or deflated by zlib. Their bytes are locked
#             per toolchain fingerprint (ffmpeg version and library lines, x264 core, zlib runtime, CPU arch): the lock
#             holds one `# pin` group per fingerprint. A pinned file can have multiple digests observed on distinct CI hosts with that fingerprint.
#             A host with a fingerprint the lock lacks reports "unlocked".
# Source frames for the pinned videos come from the same portable generator, so only the encoder is pinned.
#
# Writes OUTPUT_DIR/<fixtures> and OUTPUT_DIR/media.sha256 (same format as the lock, current fingerprint only), so two
# runs compare with `cmp out1/media.sha256 out2/media.sha256`. Exit 0 = everything matches the lock; 1 = a hash
# differs from the lock; 2 = usage or tool error; 3 = portable fixtures match but the lock has no group for this
# fingerprint (0 with --allow-unlocked). --update-lock writes this run's group into refset/media.sha256 (replacing the
# group with the same fingerprint) instead of checking pinned hashes.
#
# Needs: bash, python3 (>= 3.8). Pinned fixtures also need ffmpeg with libx264 and prores_ks on PATH
# (Ubuntu 24.04: `apt-get install ffmpeg`); REFSET_FFMPEG=/path/to/ffmpeg picks another binary.
# Cache key for actions/cache: hashFiles('refset/media.sh') (the lock does not change the bytes).
set -euo pipefail
REFSET_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export REFSET_DIR
exec python3 -I - "$@" <<'PY'
import hashlib
import os
import platform
import subprocess
import sys
import wave
import zlib
from pathlib import Path

LOCK = Path(os.environ['REFSET_DIR']) / 'media.sha256'

# ---------------------------------------------------------------- frame generator (portable, integer only)

def noise_bytes(n, seed):
    """n pseudo-random bytes from SHA-256 in counter mode: identical on every host."""
    out = bytearray()
    i = 0
    while len(out) < n:
        out += hashlib.sha256(seed + i.to_bytes(8, 'little')).digest()
        i += 1
    return bytes(out[:n])


LIMITED_Y = bytes(16 + (v * 219) // 255 for v in range(256))


class Pattern:
    """8-bit 4:2:0 limited-range BT.709 frames: a scrolling luma ramp with the frame index drawn as 16 bit blocks
    (top third), a scrolling blocky noise texture (middle third), a box crossing a grey field (bottom third), and
    chroma ramps that move every frame. Every frame differs and carries its own index, so a dropped, repeated or
    shuffled frame is visible to a scorer."""

    def __init__(self, w, h, frames, seed):
        assert w % 2 == 0 and h % 2 == 0
        self.w, self.h, self.frames = w, h, frames
        self.band = (h // 3) & ~1
        self.ramp = bytes(16 + (x * 219) // (w - 1) for x in range(w)) * 2
        self.bit = max(8, (w // 80) & ~1)
        self.scroll = max(2, w // 160)
        span = w + self.scroll * frames
        cell = 4
        rows = (self.band + cell - 1) // cell
        cols = (span + cell - 1) // cell
        raw = noise_bytes(rows * cols, seed).translate(LIMITED_Y)
        self.noise = []
        for r in range(rows):
            src = raw[r * cols:(r + 1) * cols]
            row = bytearray(cols * cell)
            for k in range(cell):
                row[k::cell] = src
            self.noise.append(bytes(row))
        self.box = (h // 6) & ~1
        cw = w // 2
        self.vramp = bytes(96 + (x % 64) for x in range(cw)) * 2

    def frame(self, f):
        w, h, band = self.w, self.h, self.band
        y = bytearray(w * h)
        off = (f * self.scroll * 2) % w
        top = self.ramp[off:off + w]
        y[0:w * band] = top * band
        for bitn in range(16):
            val = 235 if (f >> bitn) & 1 else 16
            x0 = bitn * self.bit
            if x0 + self.bit > w:
                break
            blk = bytes([val]) * self.bit
            for r in range(self.bit):
                y[r * w + x0:r * w + x0 + self.bit] = blk
        noff = f * self.scroll
        for r in range(band):
            row = self.noise[r // 4][noff:noff + w]
            y[(band + r) * w:(band + r + 1) * w] = row
        start = 2 * band
        y[start * w:] = bytes([80]) * (w * (h - start))
        bx = (f * self.scroll * 3) % (w - self.box)
        by = start + ((f * 2) % max(1, h - start - self.box))
        blk = bytes([235]) * self.box
        for r in range(by, min(h, by + self.box)):
            y[r * w + bx:r * w + bx + self.box] = blk
        cw, ch = w // 2, h // 2
        u = b''.join(bytes([96 + ((r + 2 * f) % 64)]) * cw for r in range(ch))
        voff = f % cw
        vrow = self.vramp[voff:voff + cw]
        v = vrow * ch
        return bytes(y), u, v


def y4m_header(w, h, fps):
    return f'YUV4MPEG2 W{w} H{h} F{fps}:1 Ip A1:1 C420mpeg2 XCOLORRANGE=LIMITED\n'.encode()


def y4m_stream(w, h, fps, frames, seed):
    p = Pattern(w, h, frames, seed)
    yield y4m_header(w, h, fps)
    for f in range(frames):
        yy, uu, vv = p.frame(f)
        yield b'FRAME\n'
        yield yy
        yield uu
        yield vv


def lowerthird_stream(w, h, frames):
    """yuva444p10le little-endian: transparent except a bar that slides in over the first second and an accent
    stripe; alpha is fully opaque on the bar."""
    def le(v, n):
        return v.to_bytes(2, 'little') * n
    y0, c0, a0 = le(64, w), le(512, w), le(0, w)
    top, bot = (h * 72) // 100, (h * 86) // 100
    stripe = top + (bot - top) // 8
    for f in range(frames):
        bar = (w * 6 * min(f, 30)) // (10 * 30)
        rest = w - bar
        planes = [[], [], [], []]
        for r in range(h):
            if top <= r < bot and bar:
                accent = r < stripe
                planes[0].append(le(860 if accent else 700, bar) + le(64, rest))
                planes[1].append(le(400 if accent else 600, bar) + le(512, rest))
                planes[2].append(le(700 if accent else 480, bar) + le(512, rest))
                planes[3].append(le(1023, bar) + le(0, rest))
            else:
                planes[0].append(y0)
                planes[1].append(c0)
                planes[2].append(c0)
                planes[3].append(a0)
        for plane in planes:
            yield b''.join(plane)

# ---------------------------------------------------------------- fixtures

def write_y4m(out, w, h, fps, frames, seed):
    with open(out, 'wb') as fh:
        for chunk in y4m_stream(w, h, fps, frames, seed):
            fh.write(chunk)


def write_tone(out, seconds):
    """1 kHz triangle at 48 kHz, stereo, 16-bit, about -12 dBFS peak: integer samples, no libm."""
    amp = 8192
    period = []
    for i in range(48):
        period.append((i * 4 * amp) // 48 - amp if i < 24 else amp - ((i - 24) * 4 * amp) // 48)
    frame = b''.join(v.to_bytes(2, 'little', signed=True) * 2 for v in period)
    with wave.open(str(out), 'wb') as wv:
        wv.setnchannels(2)
        wv.setsampwidth(2)
        wv.setframerate(48000)
        wv.writeframes(frame * (1000 * seconds))


def write_png(out, w, h):
    """Oversized RGB still: x ramp in red, y ramp in green, 100 px checker in blue, white grid every 500 px. No
    ancillary chunks (no time or text), so the bytes depend only on zlib."""
    red = bytes((x * 255) // (w - 1) for x in range(w))
    blues = [bytes(200 if ((x // 100) + k) % 2 else 40 for x in range(w)) for k in range(2)]
    white = b'\x00' + b'\xff' * (3 * w)
    comp = zlib.compressobj(6, zlib.DEFLATED, 15, 9, zlib.Z_DEFAULT_STRATEGY)
    idat = bytearray()
    for r in range(h):
        if r % 500 == 0:
            idat += comp.compress(white)
            continue
        row = bytearray(3 * w)
        row[0::3] = red
        row[1::3] = bytes([(r * 255) // (h - 1)]) * w
        row[2::3] = blues[(r // 100) % 2]
        for gx in range(0, w, 500):
            row[3 * gx:3 * gx + 3] = b'\xff\xff\xff'
        idat += comp.compress(b'\x00' + bytes(row))
    idat += comp.flush()

    def chunk(kind, data):
        return (len(data).to_bytes(4, 'big') + kind + data
                + zlib.crc32(kind + data).to_bytes(4, 'big'))
    ihdr = w.to_bytes(4, 'big') + h.to_bytes(4, 'big') + bytes([8, 2, 0, 0, 0])
    Path(out).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', bytes(idat)) + chunk(b'IEND', b''))


FFMPEG_BIN = os.environ.get('REFSET_FFMPEG') or 'ffmpeg'
FFMPEG = [FFMPEG_BIN, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y']
BT709 = ['-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv']
EXACT = ['-fflags', '+bitexact', '-flags:v', '+bitexact', '-map_metadata', '-1', '-map_chapters', '-1']
X264 = ['-c:v', 'libx264', '-threads', '1', '-x264-params', 'colorprim=bt709:transfer=bt709:colormatrix=bt709', '-preset', 'medium', '-crf', '20', '-g', '30', '-profile:v', 'high',
        '-pix_fmt', 'yuv420p']


def ffmpeg(args, feed=None):
    proc = subprocess.Popen(FFMPEG + args, stdin=subprocess.PIPE if feed else subprocess.DEVNULL)
    try:
        if feed:
            for chunk in feed:
                proc.stdin.write(chunk)
            proc.stdin.close()
    except BrokenPipeError:
        pass
    if proc.wait() != 0:
        sys.exit(f'media.sh: ffmpeg failed: {" ".join(args)}')


def make_smoke_mp4(out, src):
    ffmpeg(['-f', 'yuv4mpegpipe'] + BT709 + ['-i', str(src)] + X264 + BT709 + EXACT + ['-movflags', '+faststart', str(out)])


def make_clip1080(out):
    ffmpeg(['-f', 'yuv4mpegpipe'] + BT709 + ['-i', '-'] + X264 + BT709 + EXACT + ['-movflags', '+faststart', str(out)],
           y4m_stream(1920, 1080, 30, 150, b'refset/clip1080'))


def make_lowerthird(out):
    ffmpeg(['-f', 'rawvideo', '-pix_fmt', 'yuva444p10le', '-video_size', '1920x1080', '-framerate', '30']
           + BT709 + ['-i', '-', '-c:v', 'prores_ks', '-profile:v', '4444', '-threads', '1', '-dct', 'int',
                      '-pix_fmt', 'yuva444p10le'] + BT709 + EXACT + [str(out)],
           lowerthird_stream(1920, 1080, 150))


SMOKE_Y4M = 'smoke_sdr709_640x360_30p_2s.y4m'
# (name, kind, maker, why). Order matters: the smoke MP4 encodes the smoke Y4M.
FIXTURES = [
    (SMOKE_Y4M, 'portable', lambda d: write_y4m(d / SMOKE_Y4M, 640, 360, 30, 60, b'refset/smoke'),
     'SMOKE quality reference: lossless source the scorer compares the encode against'),
    ('tone_tri1k_48k_s16_2ch_5s.wav', 'portable', lambda d: write_tone(d / 'tone_tri1k_48k_s16_2ch_5s.wav', 5),
     'audio bed for FC cases; integer synthesis'),
    ('smoke_sdr709_640x360_30p_2s.mp4', 'pinned',
     lambda d: make_smoke_mp4(d / 'smoke_sdr709_640x360_30p_2s.mp4', d / SMOKE_Y4M),
     'SMOKE: short moving SDR BT.709 H.264 (CPU control decode + quality control)'),
    ('clip1080_sdr709_30p_5s.mp4', 'pinned', lambda d: make_clip1080(d / 'clip1080_sdr709_30p_5s.mp4'),
     'footage for F5 and E5 at 1080p (tier 1)'),
    ('lowerthird1080_prores4444_30p_5s.mov', 'pinned',
     lambda d: make_lowerthird(d / 'lowerthird1080_prores4444_30p_5s.mov'),
     'F5 alpha overlay (ProRes 4444 lower third)'),
    ('still6000x4000_rgb.png', 'pinned', lambda d: write_png(d / 'still6000x4000_rgb.png', 6000, 4000),
     'E2 oversized still (6000 px shown at about 12 %)'),
]

# ---------------------------------------------------------------- lock

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def fingerprint(outdir):
    lines = []
    try:
        ver = subprocess.run([FFMPEG_BIN, '-version'], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as err:
        sys.exit(f'media.sh: ffmpeg is needed for pinned fixtures: {err}')
    for line in ver.splitlines():
        if line.startswith('ffmpeg version'):
            lines.append(line.split(' Copyright')[0].strip())
        elif line.startswith(('libavcodec', 'libavformat')):
            lines.append(' '.join(line.split()))
    data = (outdir / 'smoke_sdr709_640x360_30p_2s.mp4').read_bytes()
    at = data.find(b'x264 - core ')
    lines.append(data[at:data.find(b' - ', at + 12)].decode('ascii', 'replace') if at >= 0 else 'x264 unknown')
    lines.append(f'zlib {zlib.ZLIB_RUNTIME_VERSION}')
    lines.append(platform.machine().lower().replace('amd64', 'x86_64').replace('aarch64', 'arm64'))
    desc = ' | '.join(lines)
    return hashlib.sha256(desc.encode()).hexdigest()[:16], desc


def parse_lock(text):
    """Portable and per-toolchain SHA-256 sets, grouped by filename."""
    portable, pins, group = {}, {}, None
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if line.startswith('# portable'):
            group = portable
        elif line.startswith('# pin '):
            parts = line[6:].split(' ', 1)
            group = {}
            pins[parts[0]] = (parts[1] if len(parts) > 1 else '', group)
        elif line.startswith('#'):
            continue
        else:
            sha, sep, name = line.partition('  ')
            if group is None or not sep or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
                sys.exit(f'media.sh: {LOCK}:{n}: bad lock line')
            group.setdefault(name, set()).add(sha)
    return portable, pins


def render_lock(portable, pins):
    out = ['# REFSET media lock, format 1. Written by refset/media.sh; regenerate and check with:',
           '#   bash refset/media.sh OUTPUT_DIR',
           '# portable = Python stdlib only, same bytes everywhere. pin <fingerprint> = per-toolchain bytes.',
           '# portable']
    out += [f'{sha}  {name}' for name, hashes in portable.items() for sha in sorted(hashes)]
    for fp, (desc, files) in pins.items():
        out.append(f'# pin {fp} {desc}')
        out += [f'{sha}  {name}' for name, hashes in files.items() for sha in sorted(hashes)]
    return '\n'.join(out) + '\n'


def main(argv):
    flags = {a for a in argv if a.startswith('--')}
    args = [a for a in argv if not a.startswith('--')]
    unknown = flags - {'--portable-only', '--allow-unlocked', '--update-lock', '--list'}
    if unknown or ('--list' not in flags and len(args) != 1):
        print(__doc__ or 'usage: bash refset/media.sh OUTPUT_DIR [--portable-only] [--allow-unlocked] '
              '[--update-lock] | --list', file=sys.stderr)
        return 2
    if '--list' in flags:
        for name, kind, _, why in FIXTURES:
            print(f'{name}\t{kind}\t{why}')
        return 0
    outdir = Path(args[0])
    outdir.mkdir(parents=True, exist_ok=True)
    kinds = ['portable'] if '--portable-only' in flags else ['portable', 'pinned']
    got = {}
    for name, kind, make, _ in FIXTURES:
        if kind in kinds:
            make(outdir)
            got[name] = (kind, sha256(outdir / name))
    lock_portable, lock_pins = parse_lock(LOCK.read_text()) if LOCK.exists() else ({}, {})
    cur_portable = {name: {sha} for name, (kind, sha) in got.items() if kind == 'portable'}
    cur_pinned = {name: {sha} for name, (kind, sha) in got.items() if kind == 'pinned'}
    pins = {}
    if cur_pinned:
        fp, desc = fingerprint(outdir)
        pins[fp] = (desc, cur_pinned)
    (outdir / 'media.sha256').write_text(render_lock(cur_portable, pins))

    status = 0
    for name, hashes in cur_portable.items():
        if lock_portable.get(name) != hashes:
            print(f'MISMATCH portable {name}', file=sys.stderr)
            status = 1
    if cur_pinned:
        if '--update-lock' in flags:
            merged = dict(lock_pins)
            previous = lock_pins.get(fp, ('', {}))[1]
            merged[fp] = (desc, {name: previous.get(name, set()) | hashes for name, hashes in cur_pinned.items()})
            LOCK.write_text(render_lock(lock_portable or cur_portable, merged))
            print(f'media.sh: wrote pin group {fp} to {LOCK}')
        elif fp in lock_pins:
            locked = lock_pins[fp][1]
            for name, hashes in cur_pinned.items():
                if not hashes <= locked.get(name, set()):
                    print(f'MISMATCH pinned {name} [{fp}]: got {next(iter(hashes))}', file=sys.stderr)
                    status = 1
        elif status == 0:
            print(f'UNLOCKED pin group {fp} ({desc}): add it with --update-lock or copy it from '
                  f'{outdir / "media.sha256"}', file=sys.stderr)
            status = 0 if '--allow-unlocked' in flags else 3
    if status == 0:
        print(f'media.sh: {len(got)} fixtures in {outdir} match the lock')
    return status


sys.exit(main(sys.argv[1:]))
PY
