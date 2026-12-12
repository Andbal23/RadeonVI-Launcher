#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Publish a launcher release from this machine (spec section 13). There is no
# CI: a human runs this script, reads the plan and types the tag to confirm.
#
#   packaging/release.sh vX.Y.Z [--prerelease] [--dry-run] [--skip-build] [--skip-matrix]
#
# Steps: tree clean + VERSION == tag + CHANGELOG section -> build
# (build-appimage.sh) -> test-matrix.sh -> notes -> confirm ->
# git tag -a + git push origin main <tag> -> gh release create.
# --dry-run runs the checks, writes out/notes.md and prints the commands
# without building, tagging, pushing or calling gh.
set -euo pipefail

REPO_SLUG="Andbal23/RadeonVI-Launcher"
APP="RadeonVI-Launcher-x86_64.AppImage"
repo="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
out="$repo/out"

die() { printf 'release: %s\n' "$*" >&2; exit 1; }
log() { printf '\n==> %s\n' "$*"; }

tag=""
prerelease=0
dry_run=0
skip_build=0
skip_matrix=0
for arg in "$@"; do
    case "$arg" in
        --prerelease) prerelease=1 ;;
        --dry-run) dry_run=1 ;;
        --skip-build) skip_build=1 ;;
        --skip-matrix) skip_matrix=1 ;;
        -h|--help) sed -n '5,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        v*) [[ -z "$tag" ]] || die "only one tag"; tag="$arg" ;;
        *) die "unknown argument: $arg (see --help)" ;;
    esac
done
[[ -n "$tag" ]] || die "usage: packaging/release.sh vX.Y.Z [--prerelease] [--dry-run]"
[[ "$tag" =~ ^v([0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?)$ ]] || die "tag must look like v1.2.3 or v1.2.3-beta.1"
version="${BASH_REMATCH[1]}"
if [[ "$version" == *-* && "$prerelease" != 1 ]]; then
    die "$tag has a pre-release suffix; pass --prerelease"
fi

# ----------------------------------------------------------- human only
if [[ "$dry_run" != 1 ]]; then
    if [[ -n "${CI:-}${GITHUB_ACTIONS:-}${GITLAB_CI:-}${BUILDKITE:-}${JENKINS_URL:-}" ]]; then
        die "refusing to run in CI; releases are published by a human"
    fi
    [[ -t 0 && -t 1 ]] || die "refusing to run without an interactive terminal (use --dry-run to test)"
fi

cd "$repo"

# --------------------------------------------------------------- checks
log "Checks"
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "$repo is not a git checkout"
if [[ -n "$(git status --porcelain --untracked-files=normal)" ]]; then
    die "working tree is not clean (commit or stash first)"
fi
file_version="$(tr -d '[:space:]' < VERSION)"
[[ "$file_version" == "$version" ]] || die "VERSION is $file_version, tag is $tag"
[[ -f CHANGELOG.md ]] || die "CHANGELOG.md is missing"
section="$(awk -v v="$version" '
    $0 ~ "^## \\[" v "\\]" { on = 1; next }
    on && /^## / { exit }
    on { print }
' CHANGELOG.md)"
[[ -n "${section//[[:space:]]/}" ]] || die "CHANGELOG.md has no '## [$version]' section"
branch="$(git rev-parse --abbrev-ref HEAD)"
[[ "$branch" == main ]] || die "releases are cut from main (on '$branch')"
if git rev-parse -q --verify "refs/tags/$tag" >/dev/null; then
    die "tag $tag already exists"
fi
origin="$(git remote get-url origin 2>/dev/null || true)"
case "$origin" in
    *github.com[:/]"$REPO_SLUG"|*github.com[:/]"$REPO_SLUG".git) ;;
    "") [[ "$dry_run" == 1 ]] || die "no 'origin' remote; add git@github.com:$REPO_SLUG.git" ;;
    *) die "origin is '$origin', expected github.com/$REPO_SLUG (never push the launcher elsewhere)" ;;
esac
echo "  tag $tag, version $version, branch $branch, origin ${origin:-<none>}"

# ---------------------------------------------------------------- build
mkdir -p "$out"
if [[ "$dry_run" == 1 ]]; then
    log "Dry run: skipping build, test matrix, tag, push and gh"
else
    command -v gh >/dev/null || die "gh (GitHub CLI) is required"
    gh auth status >/dev/null 2>&1 || die "gh is not logged in (gh auth login)"
    if [[ "$skip_build" != 1 ]]; then
        log "Building"
        bash packaging/build-appimage.sh --version "$version"
    fi
    if [[ "$skip_matrix" != 1 ]]; then
        log "Test matrix"
        bash packaging/test-matrix.sh --appimage "$out/$APP"
    fi
    for f in "$APP" "$APP.zsync" SHA256SUMS; do
        [[ -f "$out/$f" ]] || die "missing $out/$f"
    done
    (cd "$out" && sha256sum -c SHA256SUMS) || die "SHA256SUMS does not match the built files"
    built="$(APPIMAGE_EXTRACT_AND_RUN=1 "$out/$APP" --version 2>/dev/null || true)"
    [[ "$built" == *"$version"* ]] || die "built AppImage reports '$built', expected $version"
fi

# ---------------------------------------------------------------- notes
log "Release notes -> out/notes.md"
sums="(SHA256SUMS is attached to the release)"
[[ -f "$out/SHA256SUMS" ]] && sums="$(cat "$out/SHA256SUMS")"
cat > "$out/notes.md" <<NOTES
${section}

## Install

1. Download \`$APP\`.
2. Make it executable: \`chmod +x $APP\`
3. Run it. The AppImage uses a static runtime and needs no libfuse2. Without
   FUSE, run it with \`--appimage-extract-and-run\`.

Already installed? The launcher offers the update itself (Engine & Updates).
AppImageUpdate and Gear Lever can use the \`.zsync\` file for delta updates.

## Telepítés (HU)

1. Töltsd le: \`$APP\`.
2. Tedd futtathatóvá: \`chmod +x $APP\`
3. Indítsd el. Az AppImage statikus futtatókörnyezetet használ, nem kell
   hozzá libfuse2. FUSE nélkül így futtasd: \`--appimage-extract-and-run\`.

Ha már telepítve van, az indító maga felajánlja a frissítést (Motor és
frissítések). Az AppImageUpdate és a Gear Lever a \`.zsync\` fájllal
különbségi frissítést tud végezni.

## SHA-256

\`\`\`
${sums}
\`\`\`

Not affiliated with AMD or Rockstar Games.
NOTES

pre_flag=()
[[ "$prerelease" == 1 ]] && pre_flag=(--prerelease)
gh_cmd=(gh release create "$tag"
    "$out/$APP" "$out/$APP.zsync" "$out/SHA256SUMS"
    -R "$REPO_SLUG" --verify-tag
    --title "RadeonVI Launcher $tag"
    --notes-file "$out/notes.md" "${pre_flag[@]}")

log "Plan"
printf '  git tag -a %s -m "RadeonVI Launcher %s"\n' "$tag" "$tag"
printf '  git push origin main %s\n' "$tag"
printf '  %q ' "${gh_cmd[@]}"; echo

if [[ "$dry_run" == 1 ]]; then
    log "Dry run finished; nothing was tagged, pushed or published"
    exit 0
fi

# -------------------------------------------------------------- confirm
echo
read -r -p "Type the tag ($tag) to publish, anything else aborts: " answer
[[ "$answer" == "$tag" ]] || die "aborted"

log "Tagging and pushing"
git tag -a "$tag" -m "RadeonVI Launcher $tag"
git push origin main "$tag"

log "Creating the GitHub release"
"${gh_cmd[@]}"
log "Published $tag"
