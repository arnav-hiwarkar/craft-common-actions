#!/usr/bin/env python3
"""Read an export report into the canonical v1 shape (export-report.schema.json), for the bench gate.

normalize_report(payload, app) takes one parsed JSON document and returns a v1 dict, or raises ValueError. It reads:
- a canonical v1 report (`"schema": "craft.export-report/v1"`), checked against the schema; a document that claims v1
  and does not match it is an error, never a guess;
- `effectcraft-cli render --json` ({"rendered": [...]}, each item's `timing` is EffectCraft's RenderTiming);
- `filmcraft-cli export --json` (file.exportMedia with wait: its `result` is FilmCraft's export Report) and
  `filmcraft-cli export --queue --json` (export.queue.add: one job per added item).
Every value a producer leaves out becomes null, which means unknown and never zero. An optional top-level `probes`
object (memory, threads, UI passes, output hashes) and `environment` object pass through, checked against the schema.

Stdlib only. The schema file is the single source of truth: this module fills defaults and validates from it, using
the subset of JSON Schema it is written in ($ref, anyOf, const, enum, type, minimum, pattern, minItems, items,
required, properties, additionalProperties, default).

Usage: report.py APP REPORT.json  (prints the v1 report; exit 1 with the reason when it cannot be read)
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import sys

SCHEMA_ID = 'craft.export-report/v1'
SCHEMA = json.loads((Path(__file__).resolve().with_name('export-report.schema.json')).read_text())
APPS = {'effectcraft': 'effectcraft', 'ec': 'effectcraft', 'filmcraft': 'filmcraft', 'fc': 'filmcraft'}
TYPES = {
    'null': lambda v: v is None,
    'boolean': lambda v: isinstance(v, bool),
    'integer': lambda v: isinstance(v, int) and not isinstance(v, bool),
    'number': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    'string': lambda v: isinstance(v, str),
    'array': lambda v: isinstance(v, list),
    'object': lambda v: isinstance(v, dict),
}


def _resolve(schema: dict) -> dict:
    while '$ref' in schema:
        ref = schema['$ref']
        if not ref.startswith('#/$defs/'):
            raise RuntimeError(f'unsupported $ref {ref}')
        schema = SCHEMA['$defs'][ref.removeprefix('#/$defs/')]
    return schema


def _nullable(schema: dict) -> bool:
    schema = _resolve(schema)
    if 'anyOf' in schema:
        return any(_nullable(s) for s in schema['anyOf'])
    types = schema.get('type')
    return types == 'null' or (isinstance(types, list) and 'null' in types) or None in schema.get('enum', ())


def validate(value, schema: dict = SCHEMA, where: str = '$') -> None:
    """Raise ValueError naming the first place `value` breaks `schema`."""
    schema = _resolve(schema)
    if 'anyOf' in schema:
        errors = []
        for option in schema['anyOf']:
            try:
                return validate(value, option, where)
            except ValueError as e:
                errors.append(str(e))
        raise ValueError(' / '.join(errors))
    if 'const' in schema and value != schema['const']:
        raise ValueError(f'{where}: must be {schema["const"]!r}, not {value!r}')
    if 'enum' in schema and not any(value is e or (value == e and type(value) is type(e)) for e in schema['enum']):
        raise ValueError(f'{where}: must be one of {schema["enum"]!r}, not {value!r}')
    if 'type' in schema:
        types = schema['type'] if isinstance(schema['type'], list) else [schema['type']]
        if not any(TYPES[t](value) for t in types):
            raise ValueError(f'{where}: must be {" or ".join(types)}, not {type(value).__name__} {value!r}')
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f'{where}: must be a finite number, not {value!r}')
    if 'minimum' in schema and TYPES['number'](value) and value < schema['minimum']:
        raise ValueError(f'{where}: must be at least {schema["minimum"]}, not {value!r}')
    if 'pattern' in schema and isinstance(value, str) and not re.search(schema['pattern'], value):
        raise ValueError(f'{where}: {value!r} does not match {schema["pattern"]}')
    if isinstance(value, list):
        if len(value) < schema.get('minItems', 0):
            raise ValueError(f'{where}: needs at least {schema["minItems"]} item(s)')
        for i, item in enumerate(value):
            if 'items' in schema:
                validate(item, schema['items'], f'{where}[{i}]')
    if isinstance(value, dict):
        props = schema.get('properties', {})
        for key in schema.get('required', ()):
            if key not in value:
                raise ValueError(f'{where}: missing `{key}`')
        extra = schema.get('additionalProperties', True)
        for key, item in value.items():
            if key in props:
                validate(item, props[key], f'{where}.{key}')
            elif extra is False:
                raise ValueError(f'{where}: unknown key `{key}`')
            elif isinstance(extra, dict):
                validate(item, extra, f'{where}.{key}')


def fill(value, schema: dict = SCHEMA):
    """`value` with every absent property that has a default or may be null filled in (null: unknown), recursively.
    An absent object whose own properties can all be filled is created. Anything else is left for validate()."""
    schema = _resolve(schema)
    if isinstance(value, dict) and 'properties' in schema:
        for key, sub in schema['properties'].items():
            sub = _resolve(sub)
            if key in value:
                value[key] = fill(value[key], sub)
            elif 'default' in sub:
                value[key] = json.loads(json.dumps(sub['default']))
            elif _nullable(sub):
                value[key] = None
            elif sub.get('type') == 'object' and key in schema.get('required', ()):
                value[key] = fill({}, sub)
    elif isinstance(value, list) and 'items' in schema:
        value = [fill(v, schema['items']) for v in value]
    return value


def _opt(d: dict, key: str, kind: str, where: str):
    """d[key], or None when absent or null; a present value of the wrong type is an error."""
    v = d.get(key)
    if v is not None and not TYPES[kind](v):
        raise ValueError(f'{where}.{key}: must be {kind}, not {type(v).__name__} {v!r}')
    return v


def _obj(v, where: str) -> dict:
    if not isinstance(v, dict):
        raise ValueError(f'{where}: must be an object, not {type(v).__name__}')
    return v


def _strings(v, where: str) -> list:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise ValueError(f'{where}: must be a list of strings')
    return v


def _effectcraft_job(item: dict, where: str) -> dict:
    t = _opt(item, 'timing', 'object', where) or {}
    tw = f'{where}.timing'
    wall = _opt(t, 'wall_seconds', 'number', tw)
    return {
        'name': _opt(item, 'comp', 'string', where),
        'output': {'path': _opt(item, 'output', 'string', where)},
        'frames': _opt(t, 'frames', 'integer', tw),
        # timing.wall_seconds is this export; `seconds` (the item's Render Time) also covers extra output modules.
        'wall_seconds': wall if wall is not None else _opt(item, 'seconds', 'number', where),
        'frames_per_second': _opt(t, 'frames_per_second', 'number', tw),
        'stages': {k: _opt(t, k, 'number', tw) for k in
                   ('render_seconds', 'encode_seconds', 'write_seconds', 'encode_write_seconds', 'audio_seconds')},
        # EffectCraft leaves gpu_fallback_frames out when it is 0, and older builds lack it: absent stays unknown.
        'counters': {'gpu_fallback_frames': _opt(t, 'gpu_fallback_frames', 'integer', tw)},
        'engine': {'renderer': _opt(t, 'renderer', 'string', tw), 'encoder': _opt(t, 'encoder', 'string', tw)},
    }


def _filmcraft_job(result: dict, where: str, name, offline, warnings: list) -> dict:
    rw = f'{where}.result'
    encoder = _opt(result, 'encoder', 'string', rw)
    return {
        'name': name,
        'output': {'path': _opt(result, 'path', 'string', rw), 'bytes': _opt(result, 'bytes', 'integer', rw),
                   'extra_files': _strings(result.get('extra_files'), f'{rw}.extra_files')},
        'frames': _opt(result, 'frames', 'integer', rw),
        'wall_seconds': _opt(result, 'seconds', 'number', rw),
        'frames_per_second': _opt(result, 'render_fps', 'number', rw),
        'counters': {'offline_media': len(offline) if isinstance(offline, list) else None},
        # FilmCraft names its own encoder "software" and a hardware encoder by its name; no encoder is left out.
        'engine': {'encoder': encoder,
                   'encoder_kind': None if encoder is None else 'software' if encoder == 'software' else 'hardware'},
        'warnings': warnings + _strings(result.get('warnings'), f'{rw}.warnings'),
    }


def _jobs(payload: dict, app: str) -> tuple[str, list]:
    if 'error' in payload:
        raise ValueError(f'{app} reported an error, not a report: {payload["error"]!r}')
    if app == 'effectcraft':
        if 'rendered' not in payload:
            raise ValueError('not an effectcraft-cli render --json report: no `rendered`')
        items = payload['rendered']
        if not isinstance(items, list):
            raise ValueError('$.rendered: must be a list')
        return 'effectcraft-cli render --json', [_effectcraft_job(_obj(it, f'$.rendered[{i}]'), f'$.rendered[{i}]')
                                                 for i, it in enumerate(items)]
    top = _strings(payload.get('warnings'), '$.warnings')
    if 'result' in payload:
        result = payload['result']
        if result is None:
            raise ValueError('$.result: null, the export has not finished (run with wait)')
        return 'filmcraft-cli export --json', [
            _filmcraft_job(_obj(result, '$.result'), '$', None, payload.get('offlineMedia'), top)]
    if 'items' in payload:
        items = payload['items']
        if not isinstance(items, list):
            raise ValueError('$.items: must be a list')
        added = payload.get('added')
        jobs = []
        for i, it in enumerate(items):
            where = f'$.items[{i}]'
            it = _obj(it, where)
            if isinstance(added, list) and it.get('id') not in added:
                continue
            if it.get('status') != 'done' or not isinstance(it.get('result'), dict):
                raise ValueError(f'{where}: status {it.get("status")!r}, no finished report')
            jobs.append(_filmcraft_job(it['result'], where, _opt(it, 'sequenceName', 'string', where),
                                       it.get('offlineMedia'), list(top)))
        return 'filmcraft-cli export --queue --json', jobs
    raise ValueError('not a filmcraft-cli export --json report: no `result` or `items`')


def normalize_report(payload, app: str) -> dict:
    """The v1 report for `payload` (one parsed JSON document) written by `app`, or ValueError saying why not."""
    if app not in APPS:
        raise ValueError(f'unknown app {app!r}: one of {sorted(APPS)}')
    app = APPS[app]
    payload = _obj(payload, '$')
    if 'schema' in payload:
        if payload['schema'] != SCHEMA_ID:
            raise ValueError(f'$.schema: {payload["schema"]!r} is not {SCHEMA_ID!r}')
        if payload.get('app') != app:
            raise ValueError(f'$.app: {payload.get("app")!r}, expected {app!r}')
        doc = fill(json.loads(json.dumps(payload)))
    else:
        source, jobs = _jobs(payload, app)
        doc = fill({'schema': SCHEMA_ID, 'app': app, 'source': source, 'jobs': jobs,
                    'environment': json.loads(json.dumps(payload['environment'])) if 'environment' in payload else {},
                    'probes': json.loads(json.dumps(payload['probes'])) if 'probes' in payload else None})
    validate(doc)
    return doc


def _reject_constant(name: str):
    raise ValueError(f'{name} is not JSON')


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    app, path = argv
    try:
        payload = json.loads(Path(path).read_text(), parse_constant=_reject_constant)
        print(json.dumps(normalize_report(payload, app), indent=2, sort_keys=True))
    except (OSError, ValueError) as e:
        print(f'report.py: {path}: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
