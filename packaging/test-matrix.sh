#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Run the built AppImage's --selftest (headless) and --selftest --gui (xvfb)
# in clean containers of the target distros (spec section 14), installing
# only the libGL/fontconfig/xvfb minimum. Uses APPIMAGE_EXTRACT_AND_RUN=1
# because containers have no FUSE.
#
#   packaging/test-matrix.sh [--appimage PATH] [--only IMAGE] [--headless-only]
set -euo pipefail

repo="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
appimage="$repo/out/RadeonVI-Launcher-x86_64.AppImage"
only=""
gui=1
podman="${PODMAN:-podman}"

IMAGES=(
    "docker.io/library/ubuntu:22.04"
    "docker.io/library/debian:12"
    "registry.fedoraproject.org/fedora:latest"
    "docker.io/library/archlinux:latest"
    "registry.opensuse.org/opensuse/tumbleweed:latest"
)

while [[ $# -gt 0 ]]; do
    case "$1" in
        --appimage) appimage="$(readlink -f "${2:?}")"; shift 2 ;;
        --only) only="${2:?}"; shift 2 ;;
        --headless-only) gui=0; shift ;;
        -h|--help) sed -n '5,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done
[[ -f "$appimage" ]] || { echo "error: $appimage not found; run packaging/build-appimage.sh" >&2; exit 1; }
command -v "$podman" >/dev/null || { echo "error: podman is required" >&2; exit 1; }

# Minimal runtime packages per distro family.
deps_cmd() {
    case "$1" in
        *ubuntu*|*debian*)
            echo 'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends libgl1 libegl1 libfontconfig1 libdbus-1-3 libxkbcommon0 libwayland-client0 libwayland-cursor0 libwayland-egl1 libx11-xcb1 xvfb xauth ca-certificates >/dev/null' ;;
        *fedora*)
            echo 'dnf -y -q install mesa-libGL mesa-libEGL fontconfig dbus-libs libxkbcommon libwayland-client libwayland-cursor libwayland-egl libX11-xcb xorg-x11-server-Xvfb xauth which >/dev/null' ;;
        *archlinux*)
            echo 'pacman -Sy --noconfirm --needed libglvnd mesa fontconfig dbus libxkbcommon wayland libx11 xorg-server-xvfb xorg-xauth which >/dev/null' ;;
        *opensuse*)
            echo 'zypper -n -q install Mesa-libGL1 Mesa-libEGL1 fontconfig libdbus-1-3 libxkbcommon0 libwayland-client0 libwayland-cursor0 libwayland-egl1 libX11-xcb1 xvfb-run xauth which >/dev/null' ;;
        *) echo 'true' ;;
    esac
}

# xvfb-run is a Debian script; elsewhere start Xvfb directly.
run_gui='if command -v xvfb-run >/dev/null; then
  xvfb-run -a -s "-screen 0 1920x1080x24" env QT_QPA_PLATFORM=xcb /app/rvl --selftest --gui
else
  Xvfb :99 -screen 0 1920x1080x24 >/dev/null 2>&1 & xpid=$!; sleep 1
  DISPLAY=:99 QT_QPA_PLATFORM=xcb /app/rvl --selftest --gui; rc=$?; kill $xpid; exit $rc
fi'

failures=()
for image in "${IMAGES[@]}"; do
    [[ -z "$only" || "$image" == *"$only"* ]] || continue
    echo
    echo "==> $image"
    script="set -e
$(deps_cmd "$image")
cp /src/rvl.AppImage /app/rvl && chmod +x /app/rvl
export APPIMAGE_EXTRACT_AND_RUN=1 HOME=/tmp/home
mkdir -p \$HOME
/app/rvl --version
/app/rvl --selftest"
    if [[ "$gui" == 1 ]]; then
        script+=$'\n'"$run_gui"
    fi
    if "$podman" run --rm --security-opt label=disable \
        -v "$appimage:/src/rvl.AppImage:ro" --tmpfs /app:exec \
        "$image" sh -c "$script"; then
        echo "PASS $image"
    else
        echo "FAIL $image"
        failures+=("$image")
    fi
done

echo
if (( ${#failures[@]} )); then
    echo "test-matrix: ${#failures[@]} failure(s): ${failures[*]}"
    exit 1
fi
echo "test-matrix: all passed"
