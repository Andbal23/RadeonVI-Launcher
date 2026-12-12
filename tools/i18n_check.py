#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Translation catalog check: key and placeholder parity between languages.

Usage::

    python3 tools/i18n_check.py [--root src/radeonvi_launcher/i18n] [--reference en]

For every area in ``i18n/<lang>/<area>.json`` it reports:

* keys missing in a language, or present only there;
* placeholders (``{name}``) that differ between the reference and a language;
* plural values that lack ``one``/``other`` or mix strings and plurals;
* files that are not flat JSON objects of strings/plural objects;
* area files that exist for one language only.

Exit status: 0 clean, 1 problems found, 2 usage error. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import string
import sys
from pathlib import Path
from typing import Any

PLURAL_FORMS = ("one", "other")
DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "src" / "radeonvi_launcher" / "i18n"


def placeholders(text: str) -> set[str]:
    """Field names used by ``str.format`` in ``text`` (``{{`` escapes ignored)."""
    names: set[str] = set()
    try:
        for _literal, field, _spec, _conv in string.Formatter().parse(text):
            if field is not None:
                names.add(field.split(".", 1)[0].split("[", 1)[0])
    except ValueError:
        names.add("<malformed>")
    return names


def value_placeholders(value: Any) -> set[str]:
    if isinstance(value, dict):
        out: set[str] = set()
        for form in PLURAL_FORMS:
            if isinstance(value.get(form), str):
                out |= placeholders(value[form])
        return out
    return placeholders(value) if isinstance(value, str) else set()


def load(path: Path, problems: list[str]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"{path}: unreadable JSON ({exc})")
        return {}
    if not isinstance(data, dict):
        problems.append(f"{path}: not a JSON object")
        return {}
    for key, value in data.items():
        if isinstance(value, str):
            continue
        if isinstance(value, dict):
            missing = [f for f in PLURAL_FORMS if not isinstance(value.get(f), str)]
            extra = [k for k in value if k not in PLURAL_FORMS]
            if missing:
                problems.append(f"{path}: {key}: plural lacks {', '.join(missing)}")
            if extra:
                problems.append(f"{path}: {key}: unknown plural forms {', '.join(extra)}")
            continue
        problems.append(f"{path}: {key}: value must be a string or a plural object")
    return data


def check(root: Path, reference: str = "en") -> list[str]:
    problems: list[str] = []
    if not (root / reference).is_dir():
        return [f"{root}: no '{reference}' catalog directory"]
    langs = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
    areas = sorted({f.stem for lang in langs for f in (root / lang).glob("*.json")})
    for area in areas:
        ref_path = root / reference / f"{area}.json"
        if not ref_path.is_file():
            problems.append(f"{area}: missing {ref_path}")
            continue
        ref = load(ref_path, problems)
        for lang in langs:
            if lang == reference:
                continue
            path = root / lang / f"{area}.json"
            if not path.is_file():
                problems.append(f"{area}: missing {path}")
                continue
            other = load(path, problems)
            for key in sorted(ref.keys() - other.keys()):
                problems.append(f"{lang}/{area}.json: missing key {key}")
            for key in sorted(other.keys() - ref.keys()):
                problems.append(f"{lang}/{area}.json: extra key {key}")
            for key in sorted(ref.keys() & other.keys()):
                a, b = ref[key], other[key]
                if isinstance(a, dict) != isinstance(b, dict):
                    problems.append(f"{lang}/{area}.json: {key}: plural/string mismatch with {reference}")
                pa, pb = value_placeholders(a), value_placeholders(b)
                if pa != pb:
                    problems.append(
                        f"{lang}/{area}.json: {key}: placeholders {sorted(pb)} differ from {reference} {sorted(pa)}"
                    )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="catalog root (i18n/)")
    parser.add_argument("--reference", default="en", help="reference language (default en)")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print(f"i18n_check: no such directory: {args.root}", file=sys.stderr)
        return 2
    problems = check(args.root, args.reference)
    for p in problems:
        print(p)
    langs = sorted(p.name for p in args.root.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
    print(f"i18n_check: {len(problems)} problem(s) in {', '.join(langs)}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
