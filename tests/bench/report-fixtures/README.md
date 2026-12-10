# Export report fixtures

Inputs for `tests/bench/test_report_schema.py`. Provenance: all are **source-derived**, written by hand for this repo
from the producers' code on `main` (no app was run, so no real output exists yet); the values are made up, the shapes
are what the code serializes.

| File | Shape | Read from |
|---|---|---|
| `ec-render.json`, `ec-render-no-timing.json` | `effectcraft-cli render --json` | storytold/effectcraft `92b60146a0c`: `apps/effectcraft-cli/src/main.rs` `render()` (`{"rendered": [...]}`), `crates/project/src/render_queue.rs` `RenderTiming` (snake_case; `encode/write/encode_write/audio_seconds` and `gpu_fallback_frames` left out when `None`/0) |
| `fc-export.json`, `fc-export-audio.json` | `filmcraft-cli export --json` | storytold/filmcraft `186828f8`: `apps/filmcraft-cli/src/main.rs` `cli_export`, `crates/engine/src/export_tools.rs` `export_media` (wait: `result`, `offlineMedia`), `crates/export/src/lib.rs` `Report` (`encoder`, `extra_files`, `warnings` left out when empty) |
| `fc-export-queue.json` | `filmcraft-cli export --queue --json` | same commit: `export.queue.add` result, `item_json` |
| `canonical-v1*.json` | canonical v1 | `tools/bench/export-report.schema.json` |

Replace a source-derived file with real `--json` output once CI captures one, and say so here.
