#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Check every ELF file in an AppDir:
#   1. each DT_NEEDED library is either bundled (any file of that name in the
#      AppDir) or listed in allowed-host-libs.txt;
#   2. ldd (with LD_LIBRARY_PATH set the way the PyInstaller bootloader does)
#      reports no "not found".
# Usage: ldd-audit.sh APPDIR [ALLOWED_LIST]
set -euo pipefail
appdir="${1:?usage: ldd-audit.sh APPDIR [ALLOWED_LIST]}"
allowed_file="${2:-$(dirname "$0")/allowed-host-libs.txt}"
internal="$appdir/usr/bin/radeonvi-launcher/_internal"

is_elf() { [[ "$(head -c 4 "$1" 2>/dev/null | od -An -tx1 | tr -d ' \n')" == "7f454c46" ]]; }

mapfile -t allowed < <(grep -v -E '^\s*(#|$)' "$allowed_file")
is_allowed() {
    local name="$1" pat
    for pat in "${allowed[@]}"; do
        # shellcheck disable=SC2053 # glob match on purpose
        [[ "$name" == $pat ]] && return 0
    done
    return 1
}

declare -A bundled=()
while IFS= read -r -d '' f; do bundled["$(basename "$f")"]=1; done \
    < <(find "$appdir" \( -type f -o -type l \) -print0)

bad=0
checked=0
while IFS= read -r -d '' f; do
    is_elf "$f" || continue
    checked=$((checked + 1))
    rel="${f#"$appdir"/}"
    while IFS= read -r lib; do
        [[ -n "$lib" ]] || continue
        if [[ -z "${bundled[$lib]:-}" ]] && ! is_allowed "$lib"; then
            echo "  unbundled dependency: $lib  (needed by $rel)"
            bad=1
        fi
    done < <(readelf -d "$f" 2>/dev/null | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p')
    if out="$(LD_LIBRARY_PATH="$internal" ldd "$f" 2>&1)"; then
        if grep -q 'not found' <<<"$out"; then
            grep 'not found' <<<"$out" | sed "s|^|  $rel: |"
            bad=1
        fi
    fi
done < <(find "$appdir" -type f \( -name '*.so*' -o -perm -u+x \) -print0)

echo "ldd-audit: $checked ELF files checked"
exit "$bad"
