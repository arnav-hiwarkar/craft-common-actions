#!/usr/bin/env bash
# External CI oracle only. Keep this out of app build and release steps.
set -euo pipefail

if [[ "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 ]]; then
    dest="$RUNNER_TEMP/bench-ffmpeg"
    mkdir "$dest"
    asset=ffmpeg-n8.1.4-18-g22b33bc196-linux64-gpl-8.1.tar.xz
    curl --fail --silent --show-error --location --retry 3 \
        "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-12-10-15-30/$asset" \
        --output "$dest/$asset"
    (
        cd "$dest"
        printf '%s  %s\n' 29e752328512a07c005c119a08569aec1698e4250479730aad0e06da7a5cc3d9 "$asset" | sha256sum --check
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
