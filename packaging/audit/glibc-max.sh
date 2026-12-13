#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Fail when any ELF file under DIR needs a glibc symbol version newer than MAX.
# Usage: glibc-max.sh DIR [MAX=2.35]
set -euo pipefail
dir="${1:?usage: glibc-max.sh DIR [MAX]}"
max="${2:-2.35}"
command -v objdump >/dev/null || { echo "glibc-max: objdump (binutils) is required" >&2; exit 2; }

is_elf() { [[ "$(head -c 4 "$1" 2>/dev/null | od -An -tx1 | tr -d ' \n')" == "7f454c46" ]]; }
version_gt() { [[ "$1" != "$2" && "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n1)" == "$1" ]]; }

highest="0"
bad=0
checked=0
while IFS= read -r -d '' f; do
    is_elf "$f" || continue
    checked=$((checked + 1))
    # Qt plugins can have no direct GLIBC references. An empty result is
    # valid, but an unreadable ELF must still fail the audit under pipefail.
    v="$(objdump -T "$f" | sed -nE 's/.*GLIBC_([0-9.]+).*/\1/p' | sort -Vu | tail -n1)"
    [[ -n "$v" ]] || continue
    if version_gt "$v" "$highest"; then highest="$v"; fi
    if version_gt "$v" "$max"; then
        echo "  too new: GLIBC_$v  ${f#"$dir"/}"
        bad=1
    fi
done < <(find "$dir" -type f -print0)

echo "glibc-max: $checked ELF files, highest GLIBC_$highest (limit $max)"
exit "$bad"
