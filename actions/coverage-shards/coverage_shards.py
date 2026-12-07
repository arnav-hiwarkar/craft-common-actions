#!/usr/bin/env python3
"""Balance sharded coverage runs by recorded test times.

nextest's `count:` and `hash:` partitions give each shard the same number of tests, whatever they
cost. Under coverage instrumentation a few tests take minutes each, so the shard that draws two or
three of them finishes long after the others. With a file of recorded times, every shard deals
the listed tests out the same way, longest first, each to the shard with the least recorded time so
far. Each shard runs its share of those tests, then its `count:` share of all the other tests.
Every test still runs in exactly one shard: the listed ones by name, the rest by partition.

    coverage_shards.py plan TIMES SHARD SHARDS     write `heavy=` and `rest=` filtersets to
                                                   $GITHUB_OUTPUT (or stdout)
    coverage_shards.py record [--min-seconds S] LOG...
                                                   print a times file from nextest output (job
                                                   logs of earlier runs)

Times file: one test per line, `<seconds> <binary-id> <test-name>`; `#` starts a comment.
"""
import os
import re
import statistics
import sys

# Rust test paths and nextest binary ids; anything else could break out of a filterset matcher.
NAME = re.compile(r'^[A-Za-z0-9_:./-]+$')
# nextest's result line, as it appears in a job log: `PASS [  12.345s] (12/345) <binary-id> <test>`.
RESULT = re.compile(r'\b(?:PASS|FAIL|SLOW|LEAK) \[\s*([0-9]+(?:\.[0-9]+)?)s\]\s+(?:\(\s*\d+/\d+\)\s+)?(\S+)\s+(\S+)\s*$')


def parse_times(text, source='times file'):
    tests = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split('#', 1)[0].strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) != 3:
            raise ValueError(f'{source}:{number}: expected `<seconds> <binary-id> <test-name>`')
        seconds, binary, test = fields
        try:
            value = float(seconds)
        except ValueError:
            raise ValueError(f'{source}:{number}: `{seconds}` is not a number of seconds') from None
        if not value >= 0 or value == float('inf'):
            raise ValueError(f'{source}:{number}: `{seconds}` is not a number of seconds')
        for name in (binary, test):
            if not NAME.match(name):
                raise ValueError(f'{source}:{number}: `{name}` has characters a test name cannot have')
        if (binary, test) in tests:
            raise ValueError(f'{source}:{number}: {binary} {test} is listed twice')
        tests[(binary, test)] = value
    return tests


def assign(tests, shards):
    """Longest first, each to the shard with the least time so far (ties: the lowest shard)."""
    loads = [0.0] * shards
    plan = [[] for _ in range(shards)]
    for (binary, test), seconds in sorted(tests.items(), key=lambda item: (-item[1], item[0])):
        shard = min(range(shards), key=lambda k: (loads[k], k))
        loads[shard] += seconds
        plan[shard].append((binary, test))
    return plan, loads


def filterset(tests):
    return ' | '.join(f'(binary_id(={binary}) & test(={test}))' for binary, test in sorted(tests))


def plan_filters(tests, shard, shards):
    """(this shard's listed tests, every test that is not listed), as nextest filtersets."""
    if not 1 <= shard <= shards:
        raise ValueError(f'shard {shard} is not between 1 and {shards}')
    if not tests:
        return '', ''
    plan, _ = assign(tests, shards)
    return filterset(plan[shard - 1]), f'not ({filterset(tests)})'


def record(logs, min_seconds):
    """The median time of every test that took at least min_seconds in some run, longest first."""
    seen = {}
    for text in logs:
        for line in text.splitlines():
            match = RESULT.search(line)
            if match:
                seconds, binary, test = match.groups()
                if NAME.match(binary) and NAME.match(test):
                    seen.setdefault((binary, test), []).append(float(seconds))
    rows = [(statistics.median(times), key) for key, times in seen.items() if max(times) >= min_seconds]
    rows.sort(key=lambda row: (-row[0], row[1]))
    return ''.join(f'{seconds:.1f} {binary} {test}\n' for seconds, (binary, test) in rows)


def main(argv):
    if len(argv) == 4 and argv[0] == 'plan':
        path, shard, shards = argv[1], int(argv[2]), int(argv[3])
        with open(path, encoding='utf-8') as f:
            tests = parse_times(f.read(), path)
        heavy, rest = plan_filters(tests, shard, shards)
        plan, loads = assign(tests, shards)
        print(f'{len(tests)} tests with recorded times in {path}; shard {shard}/{shards} runs '
              f'{len(plan[shard - 1])} of them ({loads[shard - 1]:.0f} s recorded), the other shards '
              + ', '.join(f'{len(p)} ({load:.0f} s)' for k, (p, load) in enumerate(zip(plan, loads), 1) if k != shard),
              file=sys.stderr)
        output = os.environ.get('GITHUB_OUTPUT')
        lines = f'heavy={heavy}\nrest={rest}\n'
        if output:
            with open(output, 'a', encoding='utf-8') as f:
                f.write(lines)
        else:
            sys.stdout.write(lines)
        return 0
    if argv and argv[0] == 'record':
        args, min_seconds = argv[1:], 60.0
        if len(args) >= 2 and args[0] == '--min-seconds':
            min_seconds, args = float(args[1]), args[2:]
        if not args:
            raise ValueError('record needs at least one log file')
        logs = []
        for path in args:
            with open(path, encoding='utf-8', errors='replace') as f:
                logs.append(f.read())
        sys.stdout.write(record(logs, min_seconds))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError) as error:
        print(f'::error::coverage-shards: {error}')
        sys.exit(1)
