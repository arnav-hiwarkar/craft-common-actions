#!/usr/bin/env bash
set -euo pipefail

case "$1" in
    prepare)
        if [[ "$BENCH_QUALITY" == vmaf ]]; then
            bash "$BENCH_TOOLS/refset/media.sh" "$BENCH_SHARED/media" --portable-only
            ln "$BENCH_SHARED/media/smoke_sdr709_640x360_30p_2s.y4m" "$BENCH_SHARED/reference"
        fi
        ;;
    build)
        cp "$BENCH_TOOLS/tests/bench/fixtures/smoke-export.py" "$BENCH_BUILD_DIR/export.py"
        ;;
    sample)
        exec python3 "$BENCH_BUILD_DIR/export.py"
        ;;
    *)
        exit 2
        ;;
esac
