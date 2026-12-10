#!/usr/bin/env bash
# External CI oracle only. Keep this out of app build and release steps.
set -euo pipefail

if [[ "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 ]]; then
    dest="$RUNNER_TEMP/bench-ffmpeg"
    mkdir "$dest"
    # The binary publisher prunes daily builds and retains month-end snapshots.
    asset=ffmpeg-n8.1.3-1018-g945159fc5b-linux64-gpl-8.1.tar.xz
    curl --fail --silent --show-error --location --retry 3 \
        "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/$asset" \
        --output "$dest/$asset"
    (
        cd "$dest"
        printf '%s  %s\n' 3bd3f0fbc19de29dc1ab395ca8539cd4f202d6a95be6a7ff7a8e2ddb966f92da "$asset" | sha256sum --check
        tar -xJf "$asset" --strip-components=2 "${asset%.tar.xz}/bin/ffmpeg" "${asset%.tar.xz}/bin/ffprobe"
    )
    PATH="$dest:$PATH"
    printf '%s\n' "$dest" >> "$GITHUB_PATH"
elif [[ "$RUNNER_OS" == macOS ]]; then
    HOMEBREW_NO_AUTO_UPDATE=1 brew install --force-bottle ffmpeg
    bin="$(brew --prefix ffmpeg)/bin"
    PATH="$bin:$PATH"
    printf '%s\n' "$bin" >> "$GITHUB_PATH"
else
    echo "VMAF oracle is supported on Linux x64 and macOS" >&2
    exit 2
fi

ffmpeg -version
filters="$(ffmpeg -hide_banner -filters)"
if [[ "$filters" != *" libvmaf "* ]]; then
    echo "FFmpeg oracle lacks libvmaf" >&2
    exit 2
fi
