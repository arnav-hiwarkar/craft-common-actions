"""REFSET manifest (refset/refset.toml): the reference cases a bench run can select, with their tier, edits, output
formats and generated media.

    load_manifest(path) -> {case id: entry}         (file order kept)
    dump_manifest(cases) -> TOML text that loads back to the same dict

A case is `ready` when this repository can run it as is (`run` is its argv; `{media}` stands for the media.sh output
directory, `{app}` the app checkout and `{ffmpeg}` the
ffmpeg oracle binary), or `adapter` when the app must still supply what `adapter` lists (project
build scripts, edit command files, extra media). Unknown keys and inconsistent entries are refused with ManifestError.
Media names must be fixtures that refset/media.sh generates and refset/media.sha256 locks.

CLI: python3 refset/manifest.py [refset/refset.toml] [--tier N] [--ready]   prints the selected cases as JSON.
Needs Python >= 3.11 (tomllib).
"""
from pathlib import Path
import argparse
import json
import re
import sys
import tomllib

SCHEMA = 1

# Edit ids in canonical order (MEASUREMENT §2, REFSET §2). e1-e4 re-export after e0 in the same process.
EDITS = {
    'e0': 'cold export: open and export from scratch, caches cleared',
    'e1': 'local edit inside 5 s (text value or colour on one layer; FC: one cutaway grade)',
    'e2': 'retime or ripple (shift a layer 10 frames, stretch 110 %; FC: ripple-trim an A-roll clip 2 s)',
    'e3': 'global edit (comp background or global blur; FC: sequence-wide grade or LUT): full export expected',
    'e4': 'preset change (H.264 to HEVC, 1080p to 4K, bitrate to CQ; FC: 2-pass to 1-pass, match-source)',
    'e5': 'value swap (template field or expression slider; FC: relink one cutaway)',
    'e6': 'open and first frame',
    'e7': 'play 30 frames (FC: bench-decode 90 frames)',
}
REEXPORT = {'e1', 'e2', 'e3', 'e4'}
FORMATS = ('h264', 'hevc', 'prores422', 'prores422hq', 'prores4444', 'vp9', 'av1', 'gif', 'aac')
RESOLUTIONS = ('360', '1080', '2160')
RUNNERS = ('ubuntu', 'macos', 'mac-lab', 'large', 'fork')
CLASSES = ('MICRO', 'QC', 'FT', 'TR', 'HDR', 'UP', 'MIX', 'MG', 'TPL', 'SW', 'IT', 'UI', 'MEM')
APPS = {'T': 'effectcraft', 'E': 'effectcraft', 'F': 'filmcraft'}
STATUSES = ('ready', 'adapter')

# key -> (type, required). Order here is the dump order.
FIELDS = {
    'id': (str, True),
    'title': (str, True),
    'app': (str, True),
    'classes': (list, True),
    'tier': (int, True),
    'status': (str, True),
    'runs_on': (list, True),
    'edits': (list, True),
    'formats': (list, True),
    'res': (list, True),
    'vmaf': (bool, True),
    'max_gb': (float, True),
    'validates': (list, True),
    'provenance': (str, True),
    'media': (list, False),
    'build': (str, False),
    'run': (list, False),
    'adapter': (list, False),
    'notes': (str, False),
}
TOP = {'schema', 'case'}
ID = re.compile(r'^(?:[TFE][0-9]+|T0-demo|SMOKE)$')
LEDGER = re.compile(r'^L[0-9]{3}$')


class ManifestError(ValueError):
    pass


def read_lock(path):
    """Fixture names in a media.sha256 lock (portable and every pin group)."""
    names = set()
    for line in Path(path).read_text().splitlines():
        if line.strip() and not line.startswith('#'):
            sha, sep, name = line.partition('  ')
            if not sep or not re.fullmatch(r'[0-9a-f]{64}', sha):
                raise ManifestError(f'{path}: bad lock line {line!r}')
            names.add(name)
    return names


def _strings(case, key, allowed=None, pattern=None, empty=True):
    vals = case[key]
    if not all(isinstance(v, str) for v in vals):
        raise ManifestError(f'{case["id"]}: {key} must be a list of strings')
    if len(set(vals)) != len(vals):
        raise ManifestError(f'{case["id"]}: {key} has duplicates')
    if not empty and not vals:
        raise ManifestError(f'{case["id"]}: {key} must not be empty')
    for v in vals:
        if allowed is not None and v not in allowed:
            raise ManifestError(f'{case["id"]}: unknown {key} value {v!r}')
        if pattern is not None and not pattern.match(v):
            raise ManifestError(f'{case["id"]}: bad {key} value {v!r}')


def check_case(case, lock_names=None):
    cid = case.get('id', '?')
    unknown = set(case) - set(FIELDS)
    if unknown:
        raise ManifestError(f'{cid}: unknown keys {sorted(unknown)}')
    for key, (kind, required) in FIELDS.items():
        if key not in case:
            if required:
                raise ManifestError(f'{cid}: missing {key}')
            continue
        val = case[key]
        if kind is float:
            ok = isinstance(val, (int, float)) and not isinstance(val, bool)
        elif kind is int:
            ok = isinstance(val, int) and not isinstance(val, bool)
        else:
            ok = isinstance(val, kind)
        if not ok:
            raise ManifestError(f'{cid}: {key} must be {kind.__name__}')
    if not ID.match(cid):
        raise ManifestError(f'{cid}: bad id')
    app = APPS.get(cid[0]) if cid != 'SMOKE' else 'none'
    if case['app'] != app:
        raise ManifestError(f'{cid}: app must be {app!r}')
    if case['tier'] not in (0, 1, 2):
        raise ManifestError(f'{cid}: tier must be 0, 1 or 2')
    if case['status'] not in STATUSES:
        raise ManifestError(f'{cid}: status must be one of {STATUSES}')
    if not 0 < case['max_gb'] <= 64:
        raise ManifestError(f'{cid}: max_gb must be in (0, 64]')
    _strings(case, 'classes', CLASSES, empty=False)
    _strings(case, 'runs_on', RUNNERS, empty=False)
    _strings(case, 'edits', EDITS, empty=False)
    _strings(case, 'formats', FORMATS)
    _strings(case, 'res', RESOLUTIONS)
    _strings(case, 'validates', pattern=LEDGER)
    order = list(EDITS)
    if case['edits'] != sorted(case['edits'], key=order.index):
        raise ManifestError(f'{cid}: edits must be in canonical order e0..e7')
    if REEXPORT & set(case['edits']) and 'e0' not in case['edits']:
        raise ManifestError(f'{cid}: re-export edits e1-e4 need e0 in the same run')
    if case['vmaf'] and not (case['formats'] and 'e0' in case['edits']):
        raise ManifestError(f'{cid}: vmaf needs an output format and e0')
    if case['status'] == 'ready':
        if not case.get('run') or 'adapter' in case:
            raise ManifestError(f'{cid}: a ready case has a run argv and no adapter list')
        _strings(case, 'run', empty=False)
    else:
        if not case.get('adapter') or 'run' in case:
            raise ManifestError(f'{cid}: an adapter case lists its adapter requirements and has no run argv')
        _strings(case, 'adapter', empty=False)
    if case['tier'] == 0 and (case['status'] != 'ready' or 'ubuntu' not in case['runs_on']):
        raise ManifestError(f'{cid}: tier 0 runs on every PR, so it must be ready and run on ubuntu')
    if 'media' in case:
        _strings(case, 'media', empty=False)
        if lock_names is not None:
            missing = [m for m in case['media'] if m not in lock_names]
            if missing:
                raise ManifestError(f'{cid}: media not in the lock: {missing}')
        if not any('{media}' in a for a in case.get('run', [])) and case['status'] == 'ready':
            raise ManifestError(f'{cid}: a ready case with media must use {{media}} in run')


def loads_manifest(text, lock_names=None):
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise ManifestError(f'not TOML: {err}') from err
    unknown = set(doc) - TOP
    if unknown:
        raise ManifestError(f'unknown top-level keys {sorted(unknown)}')
    if doc.get('schema') != SCHEMA:
        raise ManifestError(f'schema must be {SCHEMA}')
    cases = doc.get('case')
    if not isinstance(cases, list) or not cases:
        raise ManifestError('no [[case]] entries')
    out = {}
    for case in cases:
        if not isinstance(case, dict):
            raise ManifestError('each case must be a table')
        check_case(case, lock_names)
        if case['id'] in out:
            raise ManifestError(f'{case["id"]}: duplicate id')
        out[case['id']] = {k: case[k] for k in FIELDS if k in case}
    return out


def load_manifest(path, lock=None):
    """Load and check a manifest. `lock` defaults to media.sha256 next to it; media names are checked against it."""
    path = Path(path)
    lock = Path(lock) if lock else path.with_name('media.sha256')
    names = read_lock(lock) if lock.exists() else None
    return loads_manifest(path.read_text(), names)


def _value(v):
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    return '[' + ', '.join(_value(x) for x in v) + ']'


def dump_manifest(cases):
    """TOML text for {id: entry}; checks each entry first (without a lock)."""
    lines = [f'schema = {SCHEMA}']
    for cid, case in cases.items():
        if case.get('id') != cid:
            raise ManifestError(f'{cid}: key and id differ')
        check_case(case)
        lines += ['', '[[case]]']
        lines += [f'{k} = {_value(case[k])}' for k in FIELDS if k in case]
    return '\n'.join(lines) + '\n'


def main(argv):
    parser = argparse.ArgumentParser(description='Print REFSET cases as JSON.')
    parser.add_argument('path', nargs='?', default=Path(__file__).with_name('refset.toml'))
    parser.add_argument('--tier', type=int, help='only cases at this tier or lower')
    parser.add_argument('--ready', action='store_true', help='only cases runnable here as is')
    args = parser.parse_args(argv)
    try:
        cases = load_manifest(args.path)
    except ManifestError as err:
        print(f'manifest: {err}', file=sys.stderr)
        return 1
    if args.tier is not None:
        cases = {k: v for k, v in cases.items() if v['tier'] <= args.tier}
    if args.ready:
        cases = {k: v for k, v in cases.items() if v['status'] == 'ready'}
    print(json.dumps(cases, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
