# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""``linux.env`` parse/write: the env file shared with ``scripts/run-linux.sh``.

run-linux.sh ``source``\\s ``$XDG_CONFIG_HOME/vodka-linux-amd/linux.env`` and
then ``<engine root>/linux.env``, so the file is bash, not a dotenv file. This
module understands the subset of bash that env files use:

* ``KEY=value``, ``export KEY=value``, several assignments on one line,
  ``export KEY`` and ``unset KEY``;
* single quotes, double quotes, backslash escapes, ``~`` at the start of a
  value and ``$VAR`` / ``${VAR}`` / ``${VAR:-word}`` / ``${VAR-word}`` /
  ``${VAR:=word}`` / ``${VAR:+word}`` expansions;
* trailing ``# comments``.

Anything else (``if``, functions, ``$(...)``, commands) is kept verbatim and
marked as "logic", which makes the effective view approximate.

Launcher-owned keys live only inside the managed block::

    # >>> radeonvi-launcher managed >>>
    ...
    # <<< radeonvi-launcher managed <<<
    # >>> radeonvi-launcher overrides >>>
    ...
    # <<< radeonvi-launcher overrides <<<

The overrides block (the Settings > Advanced "Environment overrides" editor)
always comes right after the managed block, so its values win. Every other
line of the file is preserved byte for byte. Before the first write in a
process the original file is copied once to ``linux.env.bak``.

Privacy: the file can hold paths and tokens. Nothing in this module prints or
logs values; ``repr()`` of the document shows counts only, and errors name
line numbers and keys, never values.

No Qt imports.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from radeonvi_launcher.hostenv import is_valid_key

MANAGED_BEGIN = "# >>> radeonvi-launcher managed >>>"
MANAGED_END = "# <<< radeonvi-launcher managed <<<"
OVERRIDES_BEGIN = "# >>> radeonvi-launcher overrides >>>"
OVERRIDES_END = "# <<< radeonvi-launcher overrides <<<"
MANAGED_NOTE = (
    "# Written by RadeonVI Launcher (Settings). Edits inside this block are replaced on the next save."
)
OVERRIDES_NOTE = (
    "# Your overrides from RadeonVI Launcher (Settings > Advanced). They come after the block above and win."
)

BLOCK_USER = "user"
BLOCK_MANAGED = "managed"
BLOCK_OVERRIDES = "overrides"

#: Keys run-linux.sh reads as plain shell variables. They are written without
#: ``export`` so they stay out of the game's environment: every exported
#: ``LARP_*``/``VKD3D_*`` variable that is not a runtime-only knob is part of
#: the engine's warm pipeline manifest identity (``pipeline/manifest.rs``), and
#: exporting a script-only switch would make the next start re-warm shaders
#: for nothing.
SCRIPT_ONLY_KEYS: frozenset[str] = frozenset(
    {
        "GAME_DIR",
        "GAME_EXE",
        "PROTON_DIR",
        "VKD3D_DLL_DIR",
        "VODKA_RUNTIME_DIR",
        "VODKA_EXE",
        "VODKA_HUD",
        "MESA_ICD",
        "LARP_GAMEMODE",
        "LARP_GPU_PERF",
        "LARP_IONICE",
        "LARP_CARD_BUDGET_MB",
        "LARP_FED_REBAR",
        "LARP_KEEP_DRAWN_PIPELINES",
        "LARP_VKD3D_HEAP_ROBUSTNESS",
        "VKD3D_CONFIG_EXTRA",
        "LSFG_PROCESS",
        "LSFGVK_PROFILE",
        "LARP_DATA_LINUX",
        "LARP_CACHE_LINUX",
        "LARP_FSR4",
        "LARP_FSR4_PROVIDER",
    }
)


class LinuxEnvError(ValueError):
    """Invalid key/value for linux.env, or a damaged managed block."""


def should_export(key: str) -> bool:
    """Whether a managed/override key is written with ``export``."""
    return key not in SCRIPT_ONLY_KEYS


def validate_key(key: str) -> None:
    if not isinstance(key, str) or not is_valid_key(key):
        raise LinuxEnvError(f"invalid environment variable name: {key!r}")


def validate_value(key: str, value: str) -> None:
    if not isinstance(value, str):
        raise LinuxEnvError(f"value of {key} must be a string")
    if "\x00" in value or "\n" in value or "\r" in value:
        raise LinuxEnvError(f"value of {key} contains a NUL byte or a line break")


def quote_value(value: str) -> str:
    """Shell-quote ``value`` so ``source`` gives it back unchanged."""
    if value == "":
        return "''"
    return shlex.quote(value)


def render_assignment(key: str, value: str, *, export: bool | None = None) -> str:
    validate_key(key)
    validate_value(key, value)
    if export is None:
        export = should_export(key)
    return f"{'export ' if export else ''}{key}={quote_value(value)}"


# ================================================================ word parser
class _Unsupported(Exception):
    """A construct the mini parser does not evaluate (command, $(...), ...)."""


_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SPECIAL_PARAMS = set("0123456789@*#?$!-")

Lookup = Callable[[str], "str | None"]


class _Word:
    """Parse one shell word starting at ``pos`` of ``text``."""

    def __init__(
        self, text: str, pos: int, lookup: Lookup, home: str | None, complete: bool = False
    ) -> None:
        self.text = text
        self.pos = pos
        self.lookup = lookup
        self.home = home
        #: True if ``lookup`` knows the whole environment, so an unknown
        #: variable really is unset (else the value is marked dynamic).
        self.complete = complete
        self.dynamic = False

    # Unquoted: stop at whitespace, ``;``, ``&``, ``|``, ``<``, ``>``, ``(`` ``)``.
    _STOP = set(" \t;&|<>()")

    def parse(self, *, assignment_value: bool = True, stop_at: str = "") -> str:
        out: list[str] = []
        text = self.text
        start = self.pos
        if assignment_value and text.startswith("~", self.pos):
            # Tilde expansion at the start of an assignment value.
            end = self.pos + 1
            while end < len(text) and (text[end].isalnum() or text[end] in "_-."):
                end += 1
            if end == self.pos + 1 and (end >= len(text) or text[end] in "/:" or text[end] in self._STOP):
                if self.home is None:
                    self.dynamic = True
                    out.append("~")
                else:
                    out.append(self.home)
                self.pos = end
            # ~user forms are left literal (rare in env files)
        while self.pos < len(text):
            ch = text[self.pos]
            if stop_at and ch in stop_at:
                break
            if not stop_at and ch in self._STOP:
                break
            if stop_at and ch in " \t":
                # inside ${...:-word}: spaces are literal
                out.append(ch)
                self.pos += 1
                continue
            if ch == "'":
                end = text.find("'", self.pos + 1)
                if end < 0:
                    raise _Unsupported("unterminated single quote")
                out.append(text[self.pos + 1 : end])
                self.pos = end + 1
            elif ch == '"':
                out.append(self._double())
            elif ch == "\\":
                if self.pos + 1 >= len(text):
                    raise _Unsupported("line continuation")
                out.append(text[self.pos + 1])
                self.pos += 2
            elif ch == "$":
                out.append(self._dollar())
            elif ch == "`":
                raise _Unsupported("command substitution")
            else:
                out.append(ch)
                self.pos += 1
        if self.pos == start and not stop_at:
            return ""
        return "".join(out)

    def _double(self) -> str:
        text = self.text
        self.pos += 1
        out: list[str] = []
        while True:
            if self.pos >= len(text):
                raise _Unsupported("unterminated double quote")
            ch = text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(out)
            if ch == "\\" and self.pos + 1 < len(text) and text[self.pos + 1] in '$`"\\':
                out.append(text[self.pos + 1])
                self.pos += 2
            elif ch == "$":
                out.append(self._dollar())
            elif ch == "`":
                raise _Unsupported("command substitution")
            else:
                out.append(ch)
                self.pos += 1

    def _value_of(self, name: str) -> str | None:
        value = self.lookup(name)
        if value is None and name == "HOME" and self.home is not None:
            return self.home
        if value is None and not self.complete:
            self.dynamic = True
        return value

    def _dollar(self) -> str:
        text = self.text
        nxt = text[self.pos + 1] if self.pos + 1 < len(text) else ""
        if nxt == "(":
            raise _Unsupported("command or arithmetic substitution")
        if nxt == "{":
            close = self._matching_brace(self.pos + 1)
            inner = text[self.pos + 2 : close]
            self.pos = close + 1
            return self._brace(inner)
        m = _NAME_RE.match(text, self.pos + 1)
        if m:
            self.pos = m.end()
            return self._value_of(m.group(0)) or ""
        if nxt and nxt in _SPECIAL_PARAMS:
            self.dynamic = True
            self.pos += 2
            return ""
        # A lone "$" is literal.
        self.pos += 1
        return "$"

    def _matching_brace(self, open_pos: int) -> int:
        depth = 0
        i = open_pos
        text = self.text
        quote = ""
        while i < len(text):
            ch = text[i]
            if quote:
                if ch == quote:
                    quote = ""
                elif ch == "\\" and quote == '"':
                    i += 1
            elif ch in "'\"":
                quote = ch
            elif ch == "\\":
                i += 1
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        raise _Unsupported("unterminated ${")

    def _brace(self, inner: str) -> str:
        m = _NAME_RE.match(inner)
        if not m:
            raise _Unsupported("unsupported parameter expansion")
        name = m.group(0)
        rest = inner[m.end() :]
        value = self._value_of(name)
        if rest == "":
            return value or ""
        for op in (":-", ":=", ":+", "-", "=", "+"):
            if rest.startswith(op):
                word_text = rest[len(op) :]
                sub = _Word(word_text, 0, self.lookup, self.home, self.complete)
                word = sub.parse(assignment_value=False, stop_at="\x00")
                self.dynamic = self.dynamic or sub.dynamic
                colon = op.startswith(":")
                unset = value is None or (colon and value == "")
                if op.endswith("-") or op.endswith("="):
                    return word if unset else (value or "")
                return "" if unset else word  # ":+" / "+"
        raise _Unsupported("unsupported parameter expansion")


def _no_lookup(_name: str) -> str | None:
    return None


# ================================================================ line model
@dataclass(frozen=True)
class Assignment:
    """One effective operation found on a line.

    ``value`` is None for ``unset KEY``. ``dynamic`` means the value depends on
    something the parser could not resolve (command output, an unknown
    variable when no environment was given).
    """

    key: str
    value: str | None
    lineno: int  # 1-based
    block: str = BLOCK_USER
    exported: bool = False
    dynamic: bool = False

    def __repr__(self) -> str:  # never show values
        return f"Assignment(key={self.key!r}, lineno={self.lineno}, block={self.block!r})"


@dataclass(frozen=True)
class _LineOps:
    kind: str  # blank | comment | assign | export | unset | logic
    ops: tuple[tuple[str, str, bool], ...] = ()  # (op, key, exported) op in set|export|unset


_ASSIGN_HEAD = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(\+?)=")


def _classify(line: str) -> _LineOps:
    """Syntax-level classification of one line (values are evaluated later)."""
    s = line.strip()
    if not s:
        return _LineOps("blank")
    if s.startswith("#"):
        return _LineOps("comment")
    exported = False
    body = s
    if body.startswith("export") and (len(body) == 6 or body[6] in " \t"):
        exported = True
        body = body[6:].lstrip()
        if body.startswith("-"):
            return _LineOps("logic")
    elif body.startswith("unset") and (len(body) == 5 or body[5] in " \t"):
        names = body[5:].split("#", 1)[0].split()
        if names and names[0] in ("-v",):
            names = names[1:]
        if not names or not all(is_valid_key(n) for n in names):
            return _LineOps("logic")
        return _LineOps("unset", tuple(("unset", n, False) for n in names))
    ops: list[tuple[str, str, bool]] = []
    pos = 0
    while pos < len(body):
        while pos < len(body) and body[pos] in " \t":
            pos += 1
        if pos >= len(body) or body[pos] == "#":
            break
        if body[pos] == ";":
            pos += 1
            continue
        m = _ASSIGN_HEAD.match(body, pos)
        if m and not m.group(2):
            word = _Word(body, m.end(), _no_lookup, None)
            try:
                word.parse()
            except _Unsupported:
                return _LineOps("logic")
            ops.append(("set", m.group(1), exported))
            pos = word.pos
            if pos < len(body) and body[pos] not in " \t;#":
                return _LineOps("logic")
            continue
        if exported:
            nm = _NAME_RE.match(body, pos)
            if nm and (nm.end() == len(body) or body[nm.end()] in " \t;#"):
                ops.append(("export", nm.group(0), True))
                pos = nm.end()
                continue
        return _LineOps("logic")
    if not ops:
        return _LineOps("export" if exported else "logic")
    return _LineOps("assign", tuple(ops))


def _eval_line(
    line: str, lookup: Lookup, home: str | None, complete: bool = False
) -> list[tuple[str, str, str | None, bool, bool]]:
    """Evaluate assignments of an ``assign`` line: (op, key, value, exported, dynamic)."""
    s = line.strip()
    exported = False
    body = s
    if body.startswith("export") and (len(body) == 6 or body[6] in " \t"):
        exported = True
        body = body[6:].lstrip()
    results: list[tuple[str, str, str | None, bool, bool]] = []
    pending: dict[str, str] = {}

    def chained(name: str) -> str | None:
        # bash evaluates "A=1 B=$A" left to right
        if name in pending:
            return pending[name]
        return lookup(name)

    pos = 0
    while pos < len(body):
        while pos < len(body) and body[pos] in " \t;":
            pos += 1
        if pos >= len(body) or body[pos] == "#":
            break
        m = _ASSIGN_HEAD.match(body, pos)
        if m:
            word = _Word(body, m.end(), chained, home, complete)
            try:
                value = word.parse()
                dynamic = word.dynamic
            except _Unsupported:
                value, dynamic = body[m.end() :], True
                pos = len(body)
            else:
                pos = word.pos
            pending[m.group(1)] = value
            results.append(("set", m.group(1), value, exported, dynamic))
            continue
        nm = _NAME_RE.match(body, pos)
        if nm:
            results.append(("export", nm.group(0), None, True, False))
            pos = nm.end()
            continue
        break
    return results


_OPENERS = {"if", "for", "while", "until", "case", "{", "select"}
_CLOSERS = {"fi", "done", "esac", "}"}


def _nesting_delta(line: str) -> int:
    """Rough compound-command depth change of a logic line."""
    try:
        words = shlex.split(line, comments=True, posix=True)
    except ValueError:
        words = line.split()
    delta = 0
    for raw in words:
        for word in raw.split(";"):
            if word in _OPENERS:
                delta += 1
            elif word in _CLOSERS:
                delta -= 1
    if re.match(r"^\s*(function\s+)?[A-Za-z_][A-Za-z0-9_]*\s*\(\)", line) and "{" not in words:
        delta += 1 if line.rstrip().endswith("{") else 0
    return delta


# ================================================================ document
@dataclass(frozen=True)
class Conflict:
    """A key set both in the managed/overrides blocks and elsewhere in the file."""

    key: str
    block: str  # block of the launcher-owned assignment
    other_line: int  # 1-based line outside the blocks
    wins: bool  # True if the launcher-owned value is the effective one


class LinuxEnvDocument:
    """A parsed linux.env that can be edited and rendered back.

    Lines outside the managed and overrides blocks are never modified.
    """

    def __init__(self, lines: Iterable[str] = (), *, trailing_newline: bool = True) -> None:
        self._lines: list[str] = list(lines)
        self.trailing_newline = trailing_newline
        self._check_blocks()

    # ---------------------------------------------------------------- parse
    @classmethod
    def parse(cls, text: str) -> LinuxEnvDocument:
        if text.startswith("﻿"):
            text = text[1:]
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        trailing = text.endswith("\n") or text == ""
        lines = text.split("\n")
        if trailing and lines and lines[-1] == "":
            lines.pop()
        return cls(lines, trailing_newline=True if text == "" else trailing)

    @classmethod
    def load(cls, path: os.PathLike[str] | str) -> LinuxEnvDocument:
        """Read ``path``; a missing file is an empty document."""
        try:
            data = Path(path).read_bytes()
        except FileNotFoundError:
            return cls()
        return cls.parse(data.decode("utf-8", errors="surrogateescape"))

    def __repr__(self) -> str:
        return (
            f"LinuxEnvDocument(lines={len(self._lines)}, managed={len(self.managed())}, "
            f"overrides={len(self.overrides())})"
        )

    # ---------------------------------------------------------------- blocks
    def _find(self, begin: str, end: str) -> tuple[int, int] | None:
        starts = [i for i, ln in enumerate(self._lines) if ln.strip() == begin]
        ends = [i for i, ln in enumerate(self._lines) if ln.strip() == end]
        if not starts and not ends:
            return None
        if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
            raise LinuxEnvError(f"damaged launcher block markers ({begin.strip('# >')})")
        return starts[0], ends[0]

    def _check_blocks(self) -> None:
        m = self._find(MANAGED_BEGIN, MANAGED_END)
        o = self._find(OVERRIDES_BEGIN, OVERRIDES_END)
        if m and o and not (m[1] < o[0] or o[1] < m[0]):
            raise LinuxEnvError("launcher blocks overlap")

    def _block_of(self, index: int) -> str:
        m = self._find(MANAGED_BEGIN, MANAGED_END)
        if m and m[0] <= index <= m[1]:
            return BLOCK_MANAGED
        o = self._find(OVERRIDES_BEGIN, OVERRIDES_END)
        if o and o[0] <= index <= o[1]:
            return BLOCK_OVERRIDES
        return BLOCK_USER

    def _block_values(self, begin: str, end: str) -> dict[str, str]:
        span = self._find(begin, end)
        if span is None:
            return {}
        out: dict[str, str] = {}
        for line in self._lines[span[0] + 1 : span[1]]:
            if _classify(line).kind != "assign":
                continue
            for op, key, value, _exp, _dyn in _eval_line(line, _no_lookup, None):
                if op == "set" and value is not None:
                    out.pop(key, None)
                    out[key] = value
        return out

    def managed(self) -> dict[str, str]:
        """Values in the managed block (literal; no expansion against the env)."""
        return self._block_values(MANAGED_BEGIN, MANAGED_END)

    def overrides(self) -> dict[str, str]:
        return self._block_values(OVERRIDES_BEGIN, OVERRIDES_END)

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(self._lines)

    # ---------------------------------------------------------------- edit
    def _render_block(self, begin: str, end: str, note: str, values: Mapping[str, str]) -> list[str]:
        body = [render_assignment(k, v) for k, v in values.items()]
        return [begin, note, *body, end]

    def _replace_blocks(self, managed: Mapping[str, str], overrides: Mapping[str, str]) -> None:
        m = self._find(MANAGED_BEGIN, MANAGED_END)
        o = self._find(OVERRIDES_BEGIN, OVERRIDES_END)
        # Insertion point: where the managed block was, else where the
        # overrides block was, else the end of the file.
        anchor: int | None = None
        if m:
            anchor = m[0]
        elif o:
            anchor = o[0]
        keep: list[str] = []
        removed_before_anchor = 0
        for i, line in enumerate(self._lines):
            inside = (m and m[0] <= i <= m[1]) or (o and o[0] <= i <= o[1])
            if inside:
                if anchor is not None and i < anchor:
                    removed_before_anchor += 1
                continue
            keep.append(line)
        new_block: list[str] = []
        if managed:
            new_block += self._render_block(MANAGED_BEGIN, MANAGED_END, MANAGED_NOTE, managed)
        if overrides:
            new_block += self._render_block(OVERRIDES_BEGIN, OVERRIDES_END, OVERRIDES_NOTE, overrides)
        if anchor is None:
            if new_block and keep and keep[-1].strip():
                keep.append("")
            keep.extend(new_block)
        else:
            at = anchor - removed_before_anchor
            keep[at:at] = new_block
        self._lines = keep

    def set_managed(self, values: Mapping[str, str]) -> None:
        """Replace the managed block's content with ``values`` (in this order)."""
        values = dict(values)
        for k, v in values.items():
            validate_key(k)
            validate_value(k, v)
        self._replace_blocks(values, self.overrides())

    def update_managed(self, changes: Mapping[str, str | None]) -> None:
        """Set (str) or remove (None) managed keys; other managed keys stay."""
        current = self.managed()
        for k, v in changes.items():
            validate_key(k)
            if v is None:
                current.pop(k, None)
            else:
                validate_value(k, v)
                current[k] = v
        # Older installs appended this seed after the managed block. Keep
        # the line as a fallback, but put explicit selections after it.
        m = self._find(MANAGED_BEGIN, MANAGED_END)
        if ("LARP_MIP_BIAS" in changes and m and
                self._lines[m[1] + 1:] == ["export LARP_MIP_BIAS=auto-soft"]):
            self._lines.insert(m[0], self._lines.pop())
        self._replace_blocks(current, self.overrides())

    def set_overrides(self, values: Mapping[str, str]) -> None:
        values = dict(values)
        for k, v in values.items():
            validate_key(k)
            validate_value(k, v)
        self._replace_blocks(self.managed(), values)

    def update_overrides(self, changes: Mapping[str, str | None]) -> None:
        current = self.overrides()
        for k, v in changes.items():
            validate_key(k)
            if v is None:
                current.pop(k, None)
            else:
                validate_value(k, v)
                current[k] = v
        self._replace_blocks(self.managed(), current)

    def reset_managed(self) -> None:
        """Remove the managed block (launcher-managed keys back to defaults)."""
        self._replace_blocks({}, self.overrides())

    # ------------------------------------------------------------- evaluate
    def assignments(
        self,
        base_env: Mapping[str, str] | None = None,
        *,
        home: str | None = None,
        complete: bool | None = None,
    ) -> list[Assignment]:
        """Every set/unset in file order, values evaluated like ``source`` would.

        ``base_env`` is the environment the file is sourced in. Unless
        ``complete`` is True (the default when ``base_env`` is given), a value
        that reads a variable unknown to ``base_env`` is marked ``dynamic``.
        """
        env: dict[str, str] = dict(base_env or {})
        if complete is None:
            complete = base_env is not None
        if home is None:
            home = env.get("HOME")
        exported: set[str] = set()
        out: list[Assignment] = []
        depth = 0  # inside if/for/while/case/function bodies: conditional
        for idx, line in enumerate(self._lines):
            info = _classify(line)
            if info.kind == "logic":
                depth = max(0, depth + _nesting_delta(line))
                continue
            if info.kind == "unset":
                for _op, key, _e in info.ops:
                    env.pop(key, None)
                    out.append(Assignment(key, None, idx + 1, self._block_of(idx), dynamic=depth > 0))
                continue
            if info.kind != "assign":
                continue
            block = self._block_of(idx)
            for op, key, value, exp, dyn in _eval_line(line, env.get, home, complete):
                dyn = dyn or depth > 0
                if op == "export":
                    exported.add(key)
                    continue
                assert value is not None
                env[key] = value
                if exp:
                    exported.add(key)
                out.append(Assignment(key, value, idx + 1, block, key in exported, dyn))
        return out

    def effective(
        self,
        base_env: Mapping[str, str] | None = None,
        *,
        home: str | None = None,
        complete: bool | None = None,
    ) -> dict[str, str]:
        """Keys this file sets after sourcing, with their final values."""
        result: dict[str, str] = {}
        for a in self.assignments(base_env, home=home, complete=complete):
            if a.value is None:
                result.pop(a.key, None)
            else:
                result[a.key] = a.value
        return result

    def has_logic(self) -> bool:
        """True if the file has lines this parser cannot evaluate."""
        return any(_classify(ln).kind == "logic" for ln in self._lines)

    def logic_lines(self) -> tuple[int, ...]:
        return tuple(i + 1 for i, ln in enumerate(self._lines) if _classify(ln).kind == "logic")

    def conflicts(self) -> list[Conflict]:
        """Keys owned by the launcher blocks that are also set elsewhere."""
        ops = self.assignments()
        last_by_key: dict[str, Assignment] = {}
        for a in ops:
            last_by_key[a.key] = a
        out: list[Conflict] = []
        seen: set[tuple[str, int]] = set()
        owned = {a.key: a for a in ops if a.block != BLOCK_USER}
        for a in ops:
            if a.block != BLOCK_USER or a.key not in owned:
                continue
            if (a.key, a.lineno) in seen:
                continue
            seen.add((a.key, a.lineno))
            final = last_by_key[a.key]
            out.append(Conflict(a.key, owned[a.key].block, a.lineno, wins=final.block != BLOCK_USER))
        return out

    def shadowing(self, key: str) -> Assignment | None:
        """The assignment that would override a managed value of ``key``.

        That is the last set/unset of ``key`` after the managed block (or, with
        no managed block yet, at or after the point where :meth:`update_managed`
        would insert it: the overrides block, else the end of the file).
        """
        m = self._find(MANAGED_BEGIN, MANAGED_END)
        o = self._find(OVERRIDES_BEGIN, OVERRIDES_END)
        if m:
            after = m[1] + 1  # 1-based line of the end marker
        elif o:
            after = o[0]  # 1-based line just before the overrides begin marker
        else:
            return None
        last: Assignment | None = None
        for a in self.assignments():
            if a.key == key and a.lineno > after:
                last = a
        if last is None or last.block == BLOCK_MANAGED:
            return None
        return last

    # --------------------------------------------------------------- render
    def text(self) -> str:
        body = "\n".join(self._lines)
        if self._lines and self.trailing_newline:
            body += "\n"
        return body


# ================================================================ file I/O
_backup_lock = threading.Lock()
_backed_up: set[str] = set()


def reset_session_backups() -> None:
    """Forget which files were backed up this session (tests)."""
    with _backup_lock:
        _backed_up.clear()


def backup_once(path: os.PathLike[str] | str, backup: os.PathLike[str] | str) -> bool:
    """Copy ``path`` to ``backup`` the first time it is called for ``path`` in
    this process. Returns True if a copy was made."""
    real = os.path.realpath(os.fspath(path))
    with _backup_lock:
        if real in _backed_up:
            return False
        if not os.path.exists(real):
            _backed_up.add(real)
            return False
        shutil.copy2(real, os.fspath(backup))
        _backed_up.add(real)
        return True


def atomic_write_text(
    path: os.PathLike[str] | str,
    text: str,
    *,
    mode: int | None = None,
    encoding: str = "utf-8",
    newline: str = "",
    errors: str = "strict",
) -> Path:
    """Write ``text`` through a temp file + fsync + ``os.replace``.

    Symlinks are followed (the link target is replaced, the link is kept).
    The existing file mode is preserved; new files get ``mode`` (default 0o644).
    Shared by core.config, core.linuxenv and core.settings_ini.
    """
    target = Path(os.path.realpath(os.fspath(path)))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        current_mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        current_mode = None
    final_mode = current_mode if current_mode is not None else (mode if mode is not None else 0o644)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline, errors=errors) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, final_mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    try:
        dfd = os.open(target.parent, os.O_RDONLY)
    except OSError:
        return target
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)
    return target


def save(
    doc: LinuxEnvDocument,
    path: os.PathLike[str] | str,
    *,
    backup_path: os.PathLike[str] | str | None = None,
    assert_writable: Callable[[os.PathLike[str] | str], None] | None = None,
) -> bool:
    """Write ``doc`` to ``path`` if its text changed. Returns True if written.

    The first write in this process copies the old file to ``backup_path``
    (default ``<path>.bak``). New files are created with mode 0600 because
    linux.env can hold private paths.
    """
    p = Path(path)
    if assert_writable is not None:
        assert_writable(p)
    new_text = doc.text()
    try:
        old = p.read_bytes().decode("utf-8", errors="surrogateescape")
    except FileNotFoundError:
        old = None
    if old is not None and old == new_text:
        return False
    if old is None and new_text == "":
        return False
    bak = Path(backup_path) if backup_path is not None else p.with_name(p.name + ".bak")
    if assert_writable is not None:
        assert_writable(bak)
    if old is not None:
        backup_once(p, bak)
    atomic_write_text(p, new_text, mode=0o600, errors="surrogateescape")
    return True


def read_effective(
    paths: Iterable[os.PathLike[str] | str],
    base_env: Mapping[str, str] | None = None,
    *,
    home: str | None = None,
) -> dict[str, str]:
    """Keys set by sourcing ``paths`` in order (like run-linux.sh), final values.

    Later files see the values of earlier ones. Missing files are skipped.
    """
    complete = base_env is not None
    env = dict(base_env or {})
    result: dict[str, str] = {}
    for path in paths:
        doc = LinuxEnvDocument.load(path)
        for a in doc.assignments(env, home=home, complete=complete):
            if a.value is None:
                env.pop(a.key, None)
                result.pop(a.key, None)
            else:
                env[a.key] = a.value
                result[a.key] = a.value
    return result


def parse_override_lines(text: str) -> tuple[dict[str, str], list[tuple[int, str]]]:
    """Parse the overrides editor (``KEY=VALUE`` per line, ``#`` comments).

    Returns ``(values, errors)`` where errors are ``(lineno, i18n_key)``.
    ``export`` prefixes and shell quotes are accepted.
    """
    values: dict[str, str] = {}
    errors: list[tuple[int, str]] = []
    for n, raw in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        info = _classify(line)
        if info.kind != "assign" or len(info.ops) != 1 or info.ops[0][0] != "set":
            errors.append((n, "settings.overrides.error.syntax"))
            continue
        _op, key, value, _exp, dynamic = _eval_line(line, _no_lookup, None)[0]
        if dynamic:
            errors.append((n, "settings.overrides.error.dynamic"))
            continue
        try:
            validate_key(key)
            validate_value(key, value or "")
        except LinuxEnvError:
            errors.append((n, "settings.overrides.error.value"))
            continue
        if key in values:
            errors.append((n, "settings.overrides.error.duplicate"))
        values[key] = value or ""
    return values, errors


def format_override_lines(values: Mapping[str, str]) -> str:
    """Inverse of :func:`parse_override_lines` for the editor."""
    return "\n".join(f"{k}={quote_value(v)}" for k, v in values.items())


__all__ = [
    "BLOCK_MANAGED",
    "BLOCK_OVERRIDES",
    "BLOCK_USER",
    "MANAGED_BEGIN",
    "MANAGED_END",
    "OVERRIDES_BEGIN",
    "OVERRIDES_END",
    "SCRIPT_ONLY_KEYS",
    "Assignment",
    "Conflict",
    "LinuxEnvDocument",
    "LinuxEnvError",
    "atomic_write_text",
    "backup_once",
    "format_override_lines",
    "parse_override_lines",
    "quote_value",
    "read_effective",
    "render_assignment",
    "reset_session_backups",
    "save",
    "should_export",
    "validate_key",
    "validate_value",
]
