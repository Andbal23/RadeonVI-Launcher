# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# The path/e-mail/IPv4 rules and the version-string guard are adapted from the
# RadeonVI launcher scrubber (https://github.com/Andbal23/RadeonVI,
# launcher/vodka_launcher.py, scrub_log_text), GPL-3.0, same author.
"""Privacy scrubber for logs, reports and lab exports.

Everything the launcher puts in a diagnostic ZIP, a PortWatch export or a
copied Markdown report passes through :class:`Scrubber`. It removes:

* the user's home directory (shown as ``~``) and other ``/home/<name>`` paths;
* explicitly named private paths such as the game folder (``[GAME_DIR]``);
* removable-media and ``/mnt`` paths (game folders usually live there);
* the same paths in Wine form (``Z:\\home\\<name>\\...``);
* the user name and host name as whole words;
* e-mail addresses, IPv4 addresses (not version strings such as
  ``Mesa 26.0.1`` or ``1.0.2.1``), MAC addresses and access tokens;
* terminal escape sequences.

The identity (home, user, host) is injectable so tests never depend on the
machine they run on. No Qt imports.
"""

from __future__ import annotations

import copy
import getpass
import os
import re
import socket
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: ANSI CSI/OSC/single-character escapes.
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")

_PATH_CHARS = r"[^\s\"'<>|;,\]\)]"
_HOME_UNIX_RE = re.compile(r"/home/([^\s/\"'<>|;,\]\)]+)")
_ROOT_HOME_RE = re.compile(r"/root(?=/|\b)")
_MOUNT_UNIX_RE = re.compile(rf"/(?:run/media|media|mnt)/{_PATH_CHARS}+")
_WIN_HOME_RE = re.compile(r"(?i)\b([A-Z]):\\{1,2}home\\{1,2}[^\s\\\"'<>|;,\]\)]+")
_WIN_MOUNT_RE = re.compile(r"(?i)\b([A-Z]):\\{1,2}(?:run\\{1,2}media|media|mnt)\\{1,2}[^\s\"'<>|;,\]\)]+")
_WIN_USERS_RE = re.compile(r"(?i)\b([A-Z]):\\{1,2}users\\{1,2}(?!steamuser\b|public\b|default\b)[^\s\\\"'<>|;,\]\)]+")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
#: Dotted quads whose first octet is 10-255, so 4-part versions such as
#: 1.0.2.1 or 3.1.6.0 are never mistaken for addresses.
_IPV4_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-/])"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]\d)\."
    r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){2}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
    r"(?![A-Za-z0-9_.])"
)
#: A word just before a dotted quad that makes it a version, not an address.
_VERSION_PREFIX_RE = re.compile(
    r"(?:mesa|radv|vkd3d|vkd3d-proton|dxvk|proton|wine|kernel|linux|version|ver|build|driver|"
    r"api|fsr|xess|sdl|vulkan|firmware|bios|vbios|v)\s*[:=]?\s*$",
    re.IGNORECASE,
)
_MAC_RE = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
_TOKEN_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"(?i)(authorization:\s*(?:bearer|token)\s+)[^\s]+"),
    re.compile(r"(?i)\b((?:access_)?token=|api_key=|apikey=|secret=|password=)[^\s&\"']+"),
    re.compile(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@"),  # user:pass@host
)

#: Names too generic to scrub as words (they would mangle ordinary text).
_GENERIC_NAMES = frozenset(
    {
        "root", "user", "admin", "linux", "steam", "steamuser", "deck", "gamer", "games",
        "localhost", "archlinux", "fedora", "ubuntu", "debian", "cachyos", "home", "test",
    }
)

USER_TOKEN = "[USER]"
_END = r"(?=/|$|[^A-Za-z0-9._-])"
_WIN_END = r"(?=\\|$|[^A-Za-z0-9._-])"
HOST_TOKEN = "[HOST]"


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def _default_user() -> str:
    try:
        return os.environ.get("USER") or getpass.getuser()
    except Exception:  # noqa: BLE001 - getpass raises various errors without a pw entry
        return ""


def _default_host() -> str:
    try:
        return socket.gethostname().split(".", 1)[0]
    except OSError:
        return ""


def _token_sub(match: re.Match[str]) -> str:
    """Keep a token pattern's leading context group (``Authorization: Bearer``...)."""
    prefix = match.group(1) if match.re.groups else ""
    suffix = "@" if match.group(0).endswith("@") else ""
    return f"{prefix or ''}[TOKEN]{suffix}"


def _word_re(word: str) -> re.Pattern[str] | None:
    word = word.strip()
    if len(word) < 3 or word.lower() in _GENERIC_NAMES:
        return None
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", re.IGNORECASE)


@dataclass(frozen=True)
class Scrubber:
    """Configured scrubber. Build with :meth:`for_host` or directly in tests.

    ``private_paths`` maps absolute paths to replacement tokens (e.g. the game
    folder to ``[GAME_DIR]``); longer paths are replaced first.
    """

    home: str = ""
    user: str = ""
    host: str = ""
    private_paths: Mapping[str, str] = field(default_factory=dict)
    extra_words: tuple[str, ...] = ()
    strip_escapes: bool = True

    @classmethod
    def for_host(
        cls,
        *,
        home: str | os.PathLike[str] | None = None,
        private_paths: Mapping[str, str] | None = None,
        extra_words: Iterable[str] = (),
        env: Mapping[str, str] | None = None,
    ) -> Scrubber:
        """Scrubber for the current user/host (``env`` defaults to ``os.environ``)."""
        env = os.environ if env is None else env
        home_s = os.fspath(home) if home is not None else env.get("HOME", "") or os.path.expanduser("~")
        user = env.get("USER", "") or env.get("LOGNAME", "") or _default_user()
        return cls(
            home=home_s.rstrip("/"),
            user=user,
            host=_default_host(),
            private_paths=dict(private_paths or {}),
            extra_words=tuple(w for w in extra_words if w),
        )

    # ------------------------------------------------------------- text
    def text(self, text: str) -> str:
        """Return ``text`` with private details replaced by tokens."""
        if not text:
            return text
        if self.strip_escapes:
            text = strip_ansi(text)
        for token_re in _TOKEN_RES:
            text = token_re.sub(_token_sub, text)

        # Explicit private paths (game folder, custom data roots), longest first,
        # in both unix and Wine (Z:\...) spelling.
        for raw, token in sorted(self.private_paths.items(), key=lambda kv: -len(kv[0])):
            p = raw.rstrip("/")
            if len(p) < 2:
                continue
            text = text.replace(p, token)
            text = text.replace("Z:" + p.replace("/", "\\"), "Z:" + token)
            text = text.replace("Z:" + p.replace("/", "\\\\"), "Z:" + token)

        home = self.home.rstrip("/")
        if home and home != "/":
            text = re.sub(re.escape(home) + _END, "~", text)
            win_home = home.replace("/", "\\")
            text = re.sub(r"(?i)\b([A-Z]):" + re.escape(win_home) + _WIN_END, r"\1:\\~", text)
            text = re.sub(
                r"(?i)\b([A-Z]):" + re.escape(home.replace("/", "\\\\")) + _WIN_END,
                r"\1:\\\\~",
                text,
            )
        text = _HOME_UNIX_RE.sub("/home/" + USER_TOKEN, text)
        text = _MOUNT_UNIX_RE.sub("/mnt/[MOUNT]", text)
        text = _WIN_HOME_RE.sub(lambda m: f"{m.group(1)}:\\home\\{USER_TOKEN}", text)
        text = _WIN_MOUNT_RE.sub(lambda m: f"{m.group(1)}:\\[MOUNT]", text)
        text = _WIN_USERS_RE.sub(lambda m: f"{m.group(1)}:\\users\\{USER_TOKEN}", text)
        text = _EMAIL_RE.sub("[EMAIL]", text)
        text = _MAC_RE.sub("[MAC]", text)

        def _replace_ip(match: re.Match[str], src: str) -> str:
            value = match.group(0)
            if value in ("127.0.0.1", "0.0.0.0"):
                return value
            prefix = src[max(0, match.start() - 24) : match.start()]
            if _VERSION_PREFIX_RE.search(prefix):
                return value
            return "[IP]"

        src = text
        text = _IPV4_RE.sub(lambda m: _replace_ip(m, src), text)

        for word, token in (
            (self.host, HOST_TOKEN),
            (self.user, USER_TOKEN),
            *((w, "[REDACTED]") for w in self.extra_words),
        ):
            rx = _word_re(word) if word else None
            if rx is not None:
                text = rx.sub(token, text)
        return text

    __call__ = text

    # ------------------------------------------------------------ objects
    def obj(self, value: Any) -> Any:
        """Deep-scrub strings inside JSON-like data (dict keys are kept)."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            return {k: self.obj(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.obj(v) for v in value]
        return copy.deepcopy(value)

    def lines(self, lines: Iterable[str]) -> list[str]:
        return [self.text(line) for line in lines]


#: Env keys whose values are always hidden in reports (they may carry secrets).
SECRET_KEY_RE = re.compile(r"(?i)(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|AUTH|COOKIE|CREDENTIAL|UPLOAD_URL)")


def redact_env_value(key: str, value: str, scrubber: Scrubber) -> str:
    """Value of an env assignment as it may appear in a report."""
    if SECRET_KEY_RE.search(key):
        return "[REDACTED]" if value else ""
    return scrubber.text(value)


__all__ = [
    "ANSI_RE",
    "HOST_TOKEN",
    "SECRET_KEY_RE",
    "USER_TOKEN",
    "Scrubber",
    "redact_env_value",
    "strip_ansi",
]
