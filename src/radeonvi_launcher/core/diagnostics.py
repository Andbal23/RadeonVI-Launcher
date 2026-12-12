# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# The report layout (error highlights first, redacted home/user, prefilled
# GitHub issue URL) follows the diagnostics design of the VIctory-xmem
# launcher (https://github.com/lobomfz/VIctory-xmem), GPL-3.0-or-later; the
# code is original. See THIRD_PARTY_NOTICES.md.
"""Sanitized diagnostic report (spec 4.8): preview, ZIP and GitHub issue link.

:func:`collect` gathers everything into memory, already scrubbed, so the UI
can show a preview before anything is written. :func:`write_zip` then stores
``summary.md`` (error highlights at the top) plus every item under
``$XDG_STATE_HOME/radeonvi-launcher/diagnostics`` (or ``--out DIR``).

Contents: last play log, launcher log, readiness results, hardware, the
``vulkaninfo --summary`` output, the effective linux.env (values scrubbed,
secret-looking keys redacted), settings.ini (read-only), engine info and
manifest summary, the launch command, ``journalctl -k`` amdgpu lines and the
coredump list (both best effort), and ``last_session.json``.

No Qt imports.
"""

from __future__ import annotations

import json
import os
import platform
import re
import urllib.parse
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from radeonvi_launcher import ENGINE_REPO, __version__
from radeonvi_launcher.core import logtail
from radeonvi_launcher.core.scrub import Scrubber, redact_env_value
from radeonvi_launcher.core.types import CommandRunner, Emit, TaskEvent, null_emit, to_jsonable
from radeonvi_launcher.paths import Paths, utc_stamp

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

ISSUE_URL = f"https://github.com/{ENGINE_REPO}/issues/new"
ISSUE_TEMPLATE = "bug_report.yml"
PLAY_LOG_BYTES = 8 * 1024 * 1024
LAUNCHER_LOG_BYTES = 2 * 1024 * 1024
MAX_HIGHLIGHTS = 40
MAX_URL = 7000

HIGHLIGHT_RE = re.compile(
    r"(?i)(?:\berror\b|\bfatal\b|panic|unhandled exception|0x80004002|no d3d12 device|VK_ERROR_\w+|"
    r"device[ _](?:lost|removed|hung)|0x887a0005|ACO ERROR|GPUVM|segmentation fault|out of memory|"
    r"not found|failed to|\bcrash)"
)
_NOISE_RE = re.compile(r"(?i)(?:fixme:|err:ntdll:.*(?:debugger|unwind))")


@dataclass(frozen=True)
class ReportItem:
    name: str  # path inside the ZIP
    title_key: str  # i18n key for the preview list
    text: str


@dataclass(frozen=True)
class DiagnosticReport:
    created: datetime
    items: tuple[ReportItem, ...]
    highlights: tuple[str, ...]
    summary_md: str
    issue_url: str
    facts: Mapping[str, str] = field(default_factory=dict)

    def item(self, name: str) -> ReportItem | None:
        return next((i for i in self.items if i.name == name), None)


def highlights_from(lines: Sequence[str], limit: int = MAX_HIGHLIGHTS) -> list[str]:
    """Distinct error-like lines (newest last), noise filtered."""
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if not s or _NOISE_RE.search(s) or not HIGHLIGHT_RE.search(s):
            continue
        key = re.sub(r"\d+", "#", s)[:160]
        if key in seen:
            continue
        seen.add(key)
        out.append(s[:400])
    return out[-limit:]


def issue_url(facts: Mapping[str, str], *, title: str = "") -> str:
    """Prefilled issue-form URL (field ids of the engine's bug_report.yml)."""
    params: dict[str, str] = {"template": ISSUE_TEMPLATE}
    if title:
        params["title"] = title
    for field_id in ("commit", "gpu", "cpu-ram", "distro", "mesa", "proton", "settings"):
        value = (facts.get(field_id) or "").strip()
        if value:
            params[field_id] = value[:300]
    params["logs"] = "Diagnostic ZIP from RadeonVI Launcher attached (sanitized)."
    url = ISSUE_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    return url if len(url) <= MAX_URL else ISSUE_URL + "?" + urllib.parse.urlencode({"template": ISSUE_TEMPLATE})


def _safe(fn: Callable[[], Any], default: Any = None) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - every section is best effort
        return default


def _run_text(run: CommandRunner | None, argv: Sequence[str], timeout: float = 10.0) -> str:
    if run is None:
        return ""
    res = _safe(lambda: run(list(argv), timeout=timeout))
    if res is None:
        return ""
    if res.returncode == 127:
        return f"({argv[0]} not installed)\n"
    out = res.stdout or ""
    if res.timed_out:
        out += f"\n({argv[0]} timed out)\n"
    elif not res.ok and res.stderr:
        out += "\n" + res.stderr
    return out


def _json(data: Any) -> str:
    return json.dumps(to_jsonable(data), indent=2, ensure_ascii=False, default=str) + "\n"


def _read_tail(path: Path | None, max_bytes: int) -> str:
    if path is None:
        return ""
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _engine_env_text(env: Mapping[str, str], scrubber: Scrubber) -> str:
    lines = ["# Effective linux.env values (scrubbed; secrets redacted)"]
    for key in sorted(env):
        lines.append(f"{key}={redact_env_value(key, str(env[key]), scrubber)}")
    return "\n".join(lines) + "\n"


def _amdgpu_journal(run: CommandRunner | None) -> str:
    text = _run_text(run, ["journalctl", "-k", "-b", "--no-pager", "-o", "short-monotonic"], timeout=10.0)
    lines = [ln for ln in text.splitlines() if "amdgpu" in ln.lower() or "drm" in ln.lower() or "not installed" in ln]
    return "\n".join(lines[-300:]) + ("\n" if lines else "(no amdgpu kernel messages found)\n")


def _coredumps(run: CommandRunner | None) -> str:
    text = _run_text(run, ["coredumpctl", "list", "--no-pager", "--no-legend"], timeout=10.0)
    keep = [ln for ln in text.splitlines() if re.search(r"(?i)wine|vodka|preloader|\.exe|gamescope|not installed", ln)]
    return "\n".join(keep[-50:]) + ("\n" if keep else "(no matching coredumps)\n")


def build_scrubber(services: Services) -> Scrubber:
    private: dict[str, str] = {}
    game_dir = _safe(lambda: services.config.get("paths.game_dir", ""), "")
    if game_dir:
        private[str(game_dir)] = "[GAME_DIR]"
    return Scrubber.for_host(home=services.paths.home, private_paths=private)


def collect(
    services: Services,
    *,
    scrubber: Scrubber | None = None,
    when: datetime | None = None,
    include_system: bool = True,
    run_readiness: bool = True,
    emit: Emit = null_emit,
) -> DiagnosticReport:
    """Gather a scrubbed report in memory (nothing is written)."""
    paths = services.paths
    sc = scrubber or build_scrubber(services)
    created = (when or datetime.now(timezone.utc)).astimezone(timezone.utc)
    run = services.run
    items: list[ReportItem] = []

    def add(name: str, title_key: str, text: str) -> None:
        items.append(ReportItem(name, title_key, sc.text(text)))

    emit(TaskEvent.of_stage("console.diag.stage.collecting", task="diagnostics"))
    session = _safe(lambda: json.loads(paths.last_session_json.read_text(encoding="utf-8")), None)
    play_log = None
    if isinstance(session, dict) and session.get("log_path"):
        cand = Path(str(session["log_path"]))
        play_log = cand if cand.is_file() else None
    if play_log is None:
        play_log = logtail.source_path(paths, logtail.LogSource.GAME)
    play_text = _read_tail(play_log, PLAY_LOG_BYTES)
    add("play.log", "console.diag.item.play_log", play_text or "(no play log yet)\n")
    add("launcher.log", "console.diag.item.launcher_log", _read_tail(paths.launcher_log, LAUNCHER_LOG_BYTES) or "(empty)\n")
    if isinstance(session, dict):
        add("last_session.json", "console.diag.item.session", _json(session))

    hw = _safe(lambda: services.hardware.probe())
    add("hardware.json", "console.diag.item.hardware", _json(hw) if hw is not None else "{}\n")

    results: Mapping[str, Any] = {}
    if run_readiness:
        emit(TaskEvent.of_stage("console.diag.stage.readiness", task="diagnostics"))
        results = _safe(lambda: services.readiness.run(ctx=services.check_context()), {}) or {}
    if not results:
        results = _safe(lambda: services.readiness.results(), {}) or {}
    add("readiness.json", "console.diag.item.readiness", _json(dict(results)))

    engine = _safe(lambda: services.engine.info())
    engine_doc: dict[str, Any] = {"info": to_jsonable(engine) if engine is not None else None}
    if engine is not None and engine.root is not None:
        manifest = _safe(lambda: json.loads((engine.root / "ENGINE_MANIFEST.json").read_text(encoding="utf-8")))
        if isinstance(manifest, dict):
            engine_doc["manifest"] = {k: manifest.get(k) for k in ("tag", "commit", "built_at", "requires")}
            engine_doc["manifest"]["files"] = len(manifest.get("files") or {})
        commit = _run_text(run, ["git", "-C", str(engine.root), "log", "-1", "--format=%h %cI %s"], timeout=5.0)
        if commit and "not installed" not in commit:
            engine_doc["git"] = commit.strip()
    add("engine.json", "console.diag.item.engine", _json(engine_doc))

    env = _safe(lambda: dict(services.config.engine_env()), {}) or {}
    add("linux-env.txt", "console.diag.item.linux_env", _engine_env_text(env, sc))

    ini_text = ""
    if paths.settings_ini.is_file():
        ini_text = _read_tail(paths.settings_ini, 256 * 1024)
    add("settings.ini", "console.diag.item.settings_ini", ini_text or "(no settings.ini)\n")

    from radeonvi_launcher.core.launch import LaunchError, build_spec, dry_run_text

    spec = None
    try:
        spec = build_spec(services)
        launch_text = dry_run_text(spec, engine_env=env)
    except LaunchError as exc:
        launch_text = f"launch not possible: {exc.key}\n"
    except Exception as exc:  # noqa: BLE001
        launch_text = f"launch not possible: {type(exc).__name__}\n"
    add("launch.txt", "console.diag.item.launch", launch_text)
    if spec is not None and include_system and run is not None:
        # The engine's own readiness report (run-linux.sh --check never launches).
        script = spec.cwd / "scripts" / "run-linux.sh"
        res = _safe(lambda: run(["bash", str(script), "--check"], timeout=30.0, env=dict(spec.env_overlay)))
        if res is not None:
            add("engine-check.txt", "console.diag.item.engine_check", (res.stdout or "") + (res.stderr or ""))

    if include_system:
        emit(TaskEvent.of_stage("console.diag.stage.system", task="diagnostics"))
        add("vulkaninfo.txt", "console.diag.item.vulkaninfo", _run_text(run, ["vulkaninfo", "--summary"], timeout=10.0))
        add("journal-amdgpu.txt", "console.diag.item.journal", _amdgpu_journal(run))
        add("coredumps.txt", "console.diag.item.coredumps", _coredumps(run))

    highlights = tuple(sc.lines(highlights_from(play_text.splitlines())))
    findings = tuple(sc.lines(_doctor_lines(play_text, session)))
    facts = _facts(services, hw, engine, session)
    facts = {k: sc.text(v) for k, v in facts.items()}
    url = issue_url(facts, title="[Linux/AMD] ")
    summary = _summary_md(created, facts, highlights, items, session, findings)
    return DiagnosticReport(created, tuple(items), highlights, summary, url, facts)


def _doctor_lines(play_text: str, session: Any) -> list[str]:
    """Findings of owner A's log doctor (best effort; empty when unavailable)."""
    try:
        from radeonvi_launcher.core import doctor
        from radeonvi_launcher.i18n import tr
    except ImportError:
        return []
    found = list(_safe(lambda: doctor.diagnose(play_text.splitlines()), ()) or ())
    if isinstance(session, dict) and isinstance(session.get("exit_code"), int):
        extra = _safe(lambda: doctor.diagnose_exit(session["exit_code"]))
        if extra is not None and all(d.rule_id != extra.rule_id for d in found):
            found.append(extra)
    out = []
    for d in found:
        line = f"{tr(d.title_key)} ({d.severity})"
        if d.fix_id:
            line += f" -> fix: {d.fix_id}"
        if d.sample:
            line += f"\n  line {d.first_line}: {d.sample}"
        out.append(line)
    return out


def _facts(services: Services, hw: Any, engine: Any, session: Any) -> dict[str, str]:
    facts: dict[str, str] = {"launcher": __version__, "python": platform.python_version()}
    gpu = getattr(hw, "gpu", None) if hw is not None else None
    if gpu is not None:
        vram = f"{gpu.vram_bytes / 2**30:.0f} GB" if gpu.vram_bytes else "? GB"
        facts["gpu"] = f"{gpu.name or gpu.pci_id} ({gpu.arch}), {vram} VRAM, ReBAR {'on' if gpu.rebar else 'off' if gpu.rebar is False else '?'}"
    if hw is not None:
        ram = f"{hw.ram_bytes / 2**30:.0f} GB" if hw.ram_bytes else "?"
        facts["cpu-ram"] = f"{hw.cpu_model or '?'} ({hw.cpu_threads} threads), {ram} RAM, governor {hw.governor or '?'}"
        facts["distro"] = f"{_distro()}, kernel {hw.kernel or platform.release()}, {hw.desktop or '?'} / {hw.session_type or '?'}"
        facts["mesa"] = f"Mesa {hw.mesa_version or '?'} ({hw.vulkan_driver or '?'})"
    proton = _safe(lambda: services.proton.selected())
    if proton is not None:
        facts["proton"] = proton.name
    if engine is not None:
        facts["commit"] = engine.commit or engine.tag or ""
    if isinstance(session, dict):
        facts["settings"] = f"RadeonVI Launcher {__version__}, preset {session.get('preset') or '?'}" + (
            ", gamescope" if session.get("gamescope") else ""
        )
        facts["exit"] = str(session.get("exit_code"))
    return {k: v for k, v in facts.items() if v}


def _distro() -> str:
    try:
        data = platform.freedesktop_os_release()  # 3.10+
        return data.get("PRETTY_NAME") or data.get("NAME") or "Linux"
    except (OSError, AttributeError):
        return "Linux"


def _summary_md(
    created: datetime,
    facts: Mapping[str, str],
    highlights: Sequence[str],
    items: Sequence[ReportItem],
    session: Any,
    findings: Sequence[str] = (),
) -> str:
    lines = [
        "# RadeonVI diagnostic report",
        "",
        f"Created {created.strftime('%Y-%m-%d %H:%M UTC')} by RadeonVI Launcher {__version__}.",
        "Home folder, user name, host name, game folder, e-mail and IP addresses are removed.",
        "",
        "## Error highlights",
        "",
    ]
    if highlights:
        lines += ["```", *highlights, "```"]
    else:
        lines.append("No error-like lines in the last play log.")
    if findings:
        lines += ["", "## Doctor", ""]
        lines += [f"- {f}" for f in findings]
    lines += ["", "## System", ""]
    for key in ("gpu", "cpu-ram", "distro", "mesa", "proton", "commit", "settings", "exit"):
        if facts.get(key):
            lines.append(f"- **{key}:** {facts[key]}")
    if isinstance(session, dict) and session.get("crashed"):
        lines.append("- **last session:** crashed")
    lines += ["", "## Files", ""]
    lines += [f"- `{i.name}`" for i in items]
    return "\n".join(lines) + "\n"


def write_zip(report: DiagnosticReport, out_dir: os.PathLike[str] | str, paths: Paths) -> Path:
    """Store the report as ``radeonvi-diagnostics-<UTC>.zip``; returns its path."""
    dest = Path(out_dir)
    paths.assert_writable(dest)
    dest.mkdir(parents=True, exist_ok=True)
    zip_path = dest / f"radeonvi-diagnostics-{utc_stamp(report.created)}.zip"
    paths.assert_writable(zip_path)
    tmp = zip_path.with_name(zip_path.name + ".part")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("summary.md", report.summary_md)
        for item in report.items:
            zf.writestr(item.name, item.text)
        zf.writestr("issue-url.txt", report.issue_url + "\n")
    os.replace(tmp, zip_path)
    return zip_path


class DiagnosticsService:
    """``Services.get("diagnostics")``."""

    def __init__(self, services: Services) -> None:
        self._services = services

    @property
    def folder(self) -> Path:
        return self._services.paths.diagnostics_dir

    def collect(self, *, emit: Emit = null_emit, include_system: bool = True) -> DiagnosticReport:
        return collect(self._services, emit=emit, include_system=include_system)

    def write(self, report: DiagnosticReport, out_dir: Path | None = None) -> Path:
        return write_zip(report, out_dir or self.folder, self._services.paths)

    def create(self, out_dir: Path | None = None, *, emit: Emit = null_emit) -> Path:
        report = self.collect(emit=emit)
        path = self.write(report, out_dir)
        emit(TaskEvent.of_done(task="diagnostics", data={"path": str(path), "issue_url": report.issue_url}))
        return path


def create_service(services: Services) -> DiagnosticsService:
    return DiagnosticsService(services)


__all__ = [
    "DiagnosticReport",
    "DiagnosticsService",
    "ReportItem",
    "build_scrubber",
    "collect",
    "create_service",
    "highlights_from",
    "issue_url",
    "write_zip",
]
