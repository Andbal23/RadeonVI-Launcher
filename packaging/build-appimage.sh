#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Build RadeonVI-Launcher-x86_64.AppImage (spec section 12).
#
#   packaging/build-appimage.sh [--version X.Y.Z] [--out DIR] [--no-cache]
#                               [--allow-host-glibc] [--skip-selftest]
#
# 1. podman build of packaging/container/Containerfile (ubuntu:22.04, glibc 2.35)
# 2. podman run of inner-build.sh with the repo mounted read-only
# 3. on the host: appimagetool --comp zstd -u <update info> (+ .zsync),
#    SHA256SUMS, size and startup budgets
#
# --allow-host-glibc builds without the container, directly on this host.
# The result is labelled non-portable because it requires the host's glibc.
# Environment: APPIMAGETOOL, APPIMAGE_RUNTIME_FILE (passed as --runtime-file,
# for offline builds), PODMAN.
set -euo pipefail

repo="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
out="$repo/out"
version=""
allow_host=0
no_cache=()
skip_selftest="${RVL_SKIP_SELFTEST:-0}"
image="radeonvi-launcher-build:22.04"
app="RadeonVI-Launcher-x86_64.AppImage"
update_info="gh-releases-zsync|Andbal23|RadeonVI-Launcher|latest|RadeonVI-Launcher-x86_64.AppImage.zsync"
size_budget_mb=70

usage() { sed -n '5,18p' "$0" | sed 's/^# \{0,1\}//'; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
log() { printf '\n==> %s\n' "$*"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version) version="${2:?--version needs a value}"; shift 2 ;;
        --out) out="$(readlink -m "${2:?--out needs a value}")"; shift 2 ;;
        --no-cache) no_cache=(--no-cache); shift ;;
        --allow-host-glibc) allow_host=1; shift ;;
        --skip-selftest) skip_selftest=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown argument: $1 (see --help)" ;;
    esac
done

version="${version:-$(tr -d '[:space:]' < "$repo/VERSION")}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$ ]] || die "bad version '$version'"
git_sha="$(git -C "$repo" rev-parse --short=10 HEAD 2>/dev/null || echo unknown)"
appimagetool="${APPIMAGETOOL:-$(command -v appimagetool || true)}"
[[ -n "$appimagetool" && -x "$appimagetool" ]] || die "appimagetool not found (set APPIMAGETOOL)"
command -v zsyncmake >/dev/null || die "zsyncmake not found (needed for the .zsync delta file)"
mkdir -p "$out"

if [[ "$allow_host" == 1 ]]; then
    log "HOST BUILD: the AppImage will need this host's glibc ($(ldd --version | head -n1 | awk '{print $NF}')) or newer"
    host_py="${RVL_PYTHON:-python3}"
    RVL_SRC="$repo" RVL_OUT="$out" RVL_PYTHON="$host_py" RVL_VERSION="$version" RVL_GIT_SHA="$git_sha" \
    RVL_HOST_BUILD=1 RVL_GLIBC_MAX=99.99 RVL_SKIP_SELFTEST="$skip_selftest" \
        bash "$repo/packaging/container/inner-build.sh"
    app_out="RadeonVI-Launcher-x86_64-nonportable.AppImage"
else
    podman="${PODMAN:-podman}"
    command -v "$podman" >/dev/null || die "podman is required (or pass --allow-host-glibc)"
    log "Building the container image $image"
    "$podman" build "${no_cache[@]}" -t "$image" -f "$repo/packaging/container/Containerfile" \
        "$repo/packaging/container"
    log "Running inner-build.sh in the container"
    "$podman" run --rm \
        --userns=keep-id \
        --security-opt label=disable \
        -v "$repo:/src:ro" \
        -v "$out:/out" \
        -e RVL_VERSION="$version" \
        -e RVL_GIT_SHA="$git_sha" \
        -e RVL_SKIP_SELFTEST="$skip_selftest" \
        "$image" bash /src/packaging/container/inner-build.sh
    app_out="$app"
fi

[[ -x "$out/AppDir/AppRun" ]] || die "inner build produced no AppDir"

log "Validating metadata with the host AppStream"
if command -v appstreamcli >/dev/null; then
    appstreamcli validate --no-net "$out/AppDir/usr/share/metainfo/io.github.andbal23.RadeonVILauncher.metainfo.xml"
fi

log "Packing $app_out"
runtime_args=()
if [[ -n "${APPIMAGE_RUNTIME_FILE:-}" ]]; then
    runtime_args=(--runtime-file "$APPIMAGE_RUNTIME_FILE")
fi
rm -f "$out/$app_out" "$out/$app_out.zsync"
(
    cd "$out"
    ARCH=x86_64 VERSION="$version" "$appimagetool" --comp zstd --no-appstream \
        "${runtime_args[@]}" -u "$update_info" AppDir "$app_out"
)
[[ -f "$out/$app_out" ]] || die "appimagetool did not produce $app_out"
[[ -f "$out/$app_out.zsync" ]] || echo "warning: no .zsync was generated" >&2

log "Checksums"
(
    cd "$out"
    files=("$app_out")
    [[ -f "$app_out.zsync" ]] && files+=("$app_out.zsync")
    sha256sum "${files[@]}" > SHA256SUMS
    cat SHA256SUMS
)

log "Budgets"
size_bytes="$(stat -c %s "$out/$app_out")"
size_mb=$(( (size_bytes + 1048575) / 1048576 ))
echo "  size: ${size_mb} MB (budget ${size_budget_mb} MB)"
(( size_mb <= size_budget_mb )) || die "AppImage is ${size_mb} MB, over the ${size_budget_mb} MB budget"
start_ns=$(date +%s%N)
APPIMAGE_EXTRACT_AND_RUN=0 "$out/$app_out" --version >/dev/null 2>&1 || \
    APPIMAGE_EXTRACT_AND_RUN=1 "$out/$app_out" --version >/dev/null
elapsed_ms=$(( ($(date +%s%N) - start_ns) / 1000000 ))
echo "  --version: ${elapsed_ms} ms (budget 500 ms, warm cache)"
(( elapsed_ms <= 500 )) || echo "warning: --version took ${elapsed_ms} ms" >&2

log "Done: $out/$app_out"
