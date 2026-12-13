# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Command line (spec 7). Headless commands never import PySide6.

::

    radeonvi-launcher                      GUI
    radeonvi-launcher -p|--play [--dry-run] [--preset P] [--hdr|--sdr] [--hud|--no-hud]
                      [--gamescope|--no-gamescope] [--engine TAG|PATH] [KEY=VALUE ...] [-- ARGS]
    radeonvi-launcher --stop
    radeonvi-launcher --check [--json]     exit 0 ready, 1 action needed, 2 error
    radeonvi-launcher --fix ID[,ID]|safe
    radeonvi-launcher --bench PRESET [--no-record] [--evidence] [--screenshots] [--fps-cap N]
    radeonvi-launcher --diagnostics [--out DIR]
    radeonvi-launcher --engine-install [latest|TAG] | --engine-build [--repo PATH]
    radeonvi-launcher --add-to-steam | --remove-from-steam
    radeonvi-launcher --update [--check-only] [--channel stable|beta]
    radeonvi-launcher --integrate | --unintegrate
    radeonvi-launcher --lang en|hu  --version  --selftest [--gui]  --verbose

``--play`` returns the game's exit code. ``--pyrun SCRIPT [ARGS]`` (hidden) runs
a stdlib-only script with the bundled interpreter (see ``core.pyrunner``).
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import signal
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from radeonvi_launcher import APP_NAME, APP_SLUG, __version__

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services
    from radeonvi_launcher.core.types import TaskEvent

EXIT_OK = 0
EXIT_ACTION = 1
EXIT_ERROR = 2

#: Commands that run without the GUI (dest names on the parsed namespace).
HEADLESS = (
    "play",
    "stop",
    "check",
    "fix",
    "bench",
    "diagnostics",
    "engine_install",
    "engine_build",
    "add_to_steam",
    "remove_from_steam",
    "update",
    "integrate",
    "unintegrate",
    "selftest",
    "version",
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=APP_SLUG,
        description=f"{APP_NAME} {__version__}: launcher for the RadeonVI engine on Linux/AMD.",
        allow_abbrev=False,
        add_help=True,
    )
    cmd = p.add_argument_group("commands")
    cmd.add_argument("-p", "--play", action="store_true", help="launch the game headless with the saved config")
    cmd.add_argument("--stop", action="store_true", help="stop the running game (SIGTERM, wineserver -k, SIGKILL)")
    cmd.add_argument("--check", action="store_true", help="readiness report (exit 0 ready, 1 action needed, 2 error)")
    cmd.add_argument("--fix", metavar="ID[,ID]|safe", help="run non-root fixes headlessly")
    cmd.add_argument("--bench", metavar="PRESET", help="PortWatch benchmark run (portwatch-rt, ...)")
    cmd.add_argument("--diagnostics", action="store_true", help="write a sanitized diagnostic ZIP and print its path")
    cmd.add_argument("--engine-install", nargs="?", const="latest", metavar="latest|TAG", help="install an engine release")
    cmd.add_argument("--engine-build", action="store_true", help="build the engine from source")
    cmd.add_argument("--add-to-steam", action="store_true", help="add a non-Steam shortcut that runs --play")
    cmd.add_argument("--remove-from-steam", action="store_true", help="remove the Steam shortcut")
    cmd.add_argument("--update", action="store_true", help="update the launcher AppImage")
    cmd.add_argument("--integrate", action="store_true", help="add the app-menu entry and icon")
    cmd.add_argument("--unintegrate", action="store_true", help="remove the app-menu entry and icon")
    cmd.add_argument("--selftest", action="store_true", help="check that the launcher's components load")
    cmd.add_argument("--version", action="store_true", help="print the version")

    play = p.add_argument_group("--play options")
    play.add_argument("--dry-run", action="store_true", help="print argv, env diff and log path; do not launch")
    play.add_argument("--preset", metavar="4k-hdr|4k-sdr|1440p-hdr|custom|WxH")
    hdr = play.add_mutually_exclusive_group()
    hdr.add_argument("--hdr", dest="hdr", action="store_const", const=True, default=None)
    hdr.add_argument("--sdr", dest="hdr", action="store_const", const=False)
    hud = play.add_mutually_exclusive_group()
    hud.add_argument("--hud", dest="hud", action="store_const", const=True, default=None)
    hud.add_argument("--no-hud", dest="hud", action="store_const", const=False)
    gs = play.add_mutually_exclusive_group()
    gs.add_argument("--gamescope", dest="gamescope", action="store_const", const=True, default=None)
    gs.add_argument("--no-gamescope", dest="gamescope", action="store_const", const=False)
    play.add_argument("--engine", metavar="TAG|PATH", help="one-off engine override")

    other = p.add_argument_group("other options")
    other.add_argument("--json", action="store_true", help="--check: JSON output")
    other.add_argument("--no-record", action="store_true", help="--bench: keep the run out of lab history")
    other.add_argument("--evidence", action="store_true", help="--bench: PortWatch evidence (MangoHud, >= 60 s)")
    other.add_argument("--screenshots", action="store_true", help="--bench: capture 4K screenshots")
    other.add_argument("--fps-cap", type=int, default=None, metavar="N", help="--bench: frame-rate cap")
    other.add_argument("--out", metavar="DIR", help="--diagnostics: output folder")
    other.add_argument("--repo", metavar="PATH", help="--engine-build: source checkout")
    other.add_argument("--check-only", action="store_true", help="--update: only report a newer release")
    other.add_argument("--channel", choices=("stable", "beta"), help="--update: release channel")
    other.add_argument("--gui", action="store_true", help="--selftest: also render the GUI offscreen")
    other.add_argument("--lang", choices=("auto", "en", "hu"), help="language for messages")
    other.add_argument("--verbose", "-v", action="store_true", help="debug logging on stderr")
    p.add_argument("assignments", nargs="*", metavar="KEY=VALUE", help="--play: one-off env overrides")
    return p


# =================================================================== helpers
class _Console:
    def __init__(self, out: IO[str], err: IO[str], verbose: bool = False) -> None:
        self.out = out
        self.err = err
        self.verbose = verbose
        self._last_pct = -1

    def print(self, text: str = "") -> None:
        print(text, file=self.out, flush=True)

    def error(self, text: str) -> None:
        print(text, file=self.err, flush=True)

    def event(self, ev: TaskEvent) -> None:
        from radeonvi_launcher.core.types import TaskKind
        from radeonvi_launcher.i18n import tr

        if ev.kind is TaskKind.LINE:
            self.print(ev.text)
        elif ev.kind is TaskKind.STAGE:
            self.print("==> " + (ev.text or tr(ev.stage)))
        elif ev.kind is TaskKind.PROGRESS:
            if ev.fraction is not None:
                pct = int(ev.fraction * 100)
                if pct // 10 != self._last_pct // 10 or (self.verbose and pct != self._last_pct):
                    self._last_pct = pct
                    self.print(f"    {pct}%")
        elif ev.kind is TaskKind.ERROR:
            msg = ev.text
            if msg and "." in msg and " " not in msg:
                msg = tr(msg, **dict(ev.data))
            self.error("error: " + msg)


def _tr(key: str, **fmt: Any) -> str:
    from radeonvi_launcher.i18n import tr

    return tr(key, **fmt)


def _make_services(injected: Services | None, console: _Console) -> Services | None:
    if injected is not None:
        return injected
    from radeonvi_launcher.core.services import ServiceUnavailable, Services

    try:
        return Services.create()
    except ServiceUnavailable as exc:
        console.error(_tr("console.cli.error.unavailable", reason=str(exc)))
        return None


def _extra(services: Services, name: str, module: str, cls: str) -> Any:
    svc = services.get(name)
    if svc is not None:
        return svc
    mod = importlib.import_module(module)
    return getattr(mod, cls)(services)


def _split_passthrough(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    argv = list(argv)
    if "--" in argv:
        i = argv.index("--")
        return argv[:i], argv[i + 1 :]
    return argv, []


def _wait_idle(launcher: Any, poll_every: float = 0.5) -> int | None:
    wait = getattr(launcher, "wait", None)
    if callable(wait):
        return wait()
    from radeonvi_launcher.core.types import ProcessState

    while launcher.poll() is not ProcessState.IDLE:
        time.sleep(poll_every)
    return launcher.exit_code()


def _exit_from_code(code: int | None) -> int:
    if code is None:
        return EXIT_OK
    if code < 0:
        return 128 + (-code)
    return code


# ================================================================== commands
def cmd_play(args: argparse.Namespace, extra: list[str], services: Services, console: _Console) -> int:
    from radeonvi_launcher.core.launch import LaunchError, LaunchOptions, build_spec, dry_run_text, parse_overrides
    from radeonvi_launcher.core.types import ProcessState

    try:
        overrides = parse_overrides(args.assignments)
        opts = LaunchOptions(
            preset=args.preset,
            hdr=args.hdr,
            hud=args.hud,
            gamescope=args.gamescope,
            engine=args.engine,
            overrides=overrides,
            extra_args=tuple(extra),
        )
        spec = build_spec(services, opts)
    except LaunchError as exc:
        console.error("error: " + exc.message())
        if exc.fix_id:
            console.error(_tr("console.cli.hint.fix", fix=exc.fix_id))
        return EXIT_ERROR

    engine_env = {}
    try:
        engine_env = dict(services.config.engine_env())
    except Exception:  # noqa: BLE001
        engine_env = {}
    if args.dry_run:
        console.out.write(dry_run_text(spec, engine_env=engine_env))
        console.out.flush()
        return EXIT_OK

    launcher = services.launcher
    if launcher.poll() is not ProcessState.IDLE:
        console.error(_tr("console.cli.play.already_running"))
        return EXIT_ERROR
    if hasattr(launcher, "capture_output"):
        launcher.capture_output = False  # inherit the terminal / Steam's log
    try:
        launcher.start(spec, emit=console.event)
    except (OSError, RuntimeError) as exc:
        console.error(_tr("console.cli.play.start_failed", reason=str(exc)))
        return EXIT_ERROR

    stopping = threading.Event()

    def _on_signal(signum: int, _frame: Any) -> None:
        if not stopping.is_set():
            stopping.set()
            threading.Thread(target=launcher.stop, name="rvl-stop", daemon=True).start()

    old = {}
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            old[sig] = signal.signal(sig, _on_signal)
        except (ValueError, OSError):  # not the main thread (tests)
            pass
    try:
        code = _wait_idle(launcher)
    finally:
        for sig, handler in old.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
    return _exit_from_code(code)


def cmd_stop(services: Services, console: _Console) -> int:
    from radeonvi_launcher.core.types import ProcessState

    launcher = services.launcher
    if launcher.poll() is ProcessState.IDLE:
        console.print(_tr("console.cli.stop.not_running"))
        return EXIT_ACTION
    launcher.stop(emit=console.event)
    console.print(_tr("console.cli.stop.done"))
    return EXIT_OK


def _check_rows(services: Services) -> tuple[list[dict[str, Any]], int]:
    from radeonvi_launcher.core.types import CheckGroup, CheckStatus

    readiness = services.readiness
    ctx = services.check_context()
    results = readiness.run(ctx=ctx)
    checks = {c.id: c for c in readiness.checks()}
    order = [c.id for c in readiness.checks()] + [k for k in results if k not in checks]
    rows: list[dict[str, Any]] = []
    code = EXIT_OK
    for cid in order:
        res = results.get(cid)
        if res is None:
            continue
        check = checks.get(cid)
        group = check.group if check is not None else CheckGroup.REQUIRED
        if res.status is CheckStatus.ERROR:
            code = EXIT_ERROR
        elif group is CheckGroup.REQUIRED and not res.ok and res.status is not CheckStatus.UNSUPPORTED:
            code = max(code, EXIT_ACTION)
        elif group is CheckGroup.REQUIRED and res.status is CheckStatus.UNSUPPORTED:
            code = max(code, EXIT_ACTION)
        rows.append(
            {
                "id": cid,
                "group": group.value,
                "title": _tr(check.title_key) if check is not None else cid,
                "status": res.status.value,
                "detail": res.render_detail(),
                "value": res.value,
                "fix_ids": list(res.fix_ids),
            }
        )
    return rows, code


def cmd_check(args: argparse.Namespace, services: Services, console: _Console) -> int:
    try:
        rows, code = _check_rows(services)
    except Exception as exc:  # noqa: BLE001
        console.error(_tr("console.cli.check.failed", reason=str(exc)))
        return EXIT_ERROR
    if args.json:
        console.print(json.dumps({"ready": code == EXIT_OK, "exit_code": code, "checks": rows}, indent=2, ensure_ascii=False))
        return code
    marks = {"ready": "ok", "optional": "--", "needs_action": "!!", "checking": "..", "unsupported": "xx", "error": "ER"}
    for row in rows:
        line = f"[{marks.get(row['status'], '??')}] {row['group'][:3]} {row['id']:<16} {row['title']}"
        if row["value"]:
            line += f"  ({row['value']})"
        console.print(line)
        if row["status"] not in ("ready", "optional") and row["detail"]:
            console.print(f"       {row['detail']}")
            if row["fix_ids"]:
                console.print("       " + _tr("console.cli.check.fixes", fixes=", ".join(row["fix_ids"])))
    console.print(_tr({EXIT_OK: "console.cli.check.ready", EXIT_ACTION: "console.cli.check.action"}.get(code, "console.cli.check.error")))
    return code


def cmd_fix(args: argparse.Namespace, services: Services, console: _Console) -> int:
    readiness = services.readiness
    ctx = services.check_context()  # no confirm callback: root fixes refuse
    if args.fix.strip() == "safe":
        results = readiness.run(ctx=ctx)
        wanted: list[str] = []
        for res in results.values():
            if res.ok:
                continue
            for fid in res.fix_ids:
                if fid in wanted:
                    continue
                try:
                    if not readiness.fix(fid).safe:
                        continue
                except KeyError:
                    continue
                wanted.append(fid)
    else:
        wanted = [f.strip() for f in args.fix.split(",") if f.strip()]
    if not wanted:
        console.print(_tr("console.cli.fix.nothing"))
        return EXIT_OK
    failed = False
    for fid in wanted:
        try:
            plan = readiness.plan(fid, ctx=ctx)
        except KeyError:
            console.error(_tr("console.cli.fix.unknown", fix=fid))
            failed = True
            continue
        if plan.needs_root:
            console.error(_tr("console.cli.fix.root", fix=fid))
            if plan.command_preview:
                console.error("    " + plan.command_preview)
            failed = True
            continue
        console.print("==> " + _tr("console.cli.fix.applying", fix=fid))
        try:
            readiness.apply_fix(fid, ctx=ctx, emit=console.event)
        except Exception as exc:  # noqa: BLE001
            console.error(_tr("console.cli.fix.failed", fix=fid, reason=str(exc)))
            failed = True
    return EXIT_ACTION if failed else EXIT_OK


def cmd_bench(args: argparse.Namespace, services: Services, console: _Console) -> int:
    from radeonvi_launcher.core.labs import DEFAULT_FPS_CAP, LabsError
    from radeonvi_launcher.core.launch import LaunchError
    from radeonvi_launcher.core.types import CancelToken

    labs = _extra(services, "labs", "radeonvi_launcher.core.labs", "LabsService")
    try:
        spec = labs.build_bench(
            args.bench,
            record=not args.no_record,
            capture_screenshots=args.screenshots,
            portwatch_evidence=args.evidence,
            fps_cap=args.fps_cap or DEFAULT_FPS_CAP,
        )
    except (LabsError, LaunchError) as exc:
        console.error("error: " + exc.message())
        return EXIT_ERROR
    cancel = CancelToken()

    def _on_signal(signum: int, _frame: Any) -> None:
        cancel.cancel()

    old = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            old[sig] = signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass
    try:
        code = labs.run_bench(spec, emit=console.event, cancel=cancel)
    except LabsError as exc:
        console.error("error: " + exc.message())
        return EXIT_ERROR
    finally:
        for sig, handler in old.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
    console.print(_tr("console.cli.bench.log", path=str(spec.log_path)))
    return _exit_from_code(code)


def cmd_diagnostics(args: argparse.Namespace, services: Services, console: _Console) -> int:
    diag = _extra(services, "diagnostics", "radeonvi_launcher.core.diagnostics", "DiagnosticsService")
    report = diag.collect(emit=console.event)
    path = diag.write(report, Path(args.out).expanduser() if args.out else None)
    console.print(str(path))
    console.print(_tr("console.cli.diag.issue", url=report.issue_url))
    return EXIT_OK


def cmd_engine_install(args: argparse.Namespace, services: Services, console: _Console) -> int:
    engine = services.engine
    tag = args.engine_install
    if tag == "latest":
        releases = [r for r in engine.releases(refresh=True) if not r.draft and not r.prerelease]
        if not releases:
            console.error(_tr("console.cli.engine.no_release"))
            return EXIT_ERROR
        tag = releases[0].tag
    info = engine.install(tag, emit=console.event)
    console.print(_tr("console.cli.engine.installed", tag=info.tag or tag))
    return EXIT_OK


def cmd_engine_build(args: argparse.Namespace, services: Services, console: _Console) -> int:
    repo = Path(args.repo).expanduser() if args.repo else None
    info = services.engine.build(repo, emit=console.event)
    console.print(_tr("console.cli.engine.built", root=str(info.root or "")))
    return EXIT_OK


def cmd_steam(add: bool, services: Services, console: _Console) -> int:
    steam = _extra(services, "steam", "radeonvi_launcher.core.steam", "SteamService")
    try:
        result = steam.add() if add else steam.remove()
    except FileNotFoundError as exc:
        console.error(_tr(str(exc)))
        return EXIT_ERROR
    if add:
        console.print(_tr("console.cli.steam.added", appid=result.appid, users=len(result.configs)))
    else:
        console.print(_tr("console.cli.steam.removed", users=len(result.configs)))
    if result.steam_running:
        console.print(_tr("console.cli.steam.restart"))
    return EXIT_OK


def cmd_update(args: argparse.Namespace, services: Services, console: _Console) -> int:
    from radeonvi_launcher.core.types import ProcessState, UpdateChannel

    updater = services.updater
    channel = UpdateChannel(args.channel) if args.channel else None
    release = updater.check(channel=channel, force=True)
    if release is None:
        console.print(_tr("console.cli.update.none", version=__version__))
        return EXIT_OK
    console.print(_tr("console.cli.update.available", version=release.version))
    if args.check_only:
        return EXIT_ACTION
    ok, reason = updater.can_self_update()
    if not ok:
        console.error(_tr(reason) if reason else _tr("console.cli.update.blocked"))
        return EXIT_ERROR
    if services.launcher.poll() is not ProcessState.IDLE:
        console.error(_tr("console.cli.update.game_running"))
        return EXIT_ERROR
    path = updater.apply(release, emit=console.event)
    console.print(_tr("console.cli.update.done", path=str(path)))
    return EXIT_OK


def cmd_integrate(install: bool, services: Services, console: _Console) -> int:
    integ = services.get("integrate")
    if integ is None:
        console.error(_tr("console.cli.error.unavailable", reason="integrate"))
        return EXIT_ERROR
    names = ("install", "integrate") if install else ("uninstall", "unintegrate", "remove")
    for name in names:
        fn = getattr(integ, name, None)
        if callable(fn):
            fn()
            console.print(_tr("console.cli.integrate.done" if install else "console.cli.integrate.removed"))
            return EXIT_OK
    console.error(_tr("console.cli.error.unavailable", reason="integrate"))
    return EXIT_ERROR


# ================================================================== selftest
def selftest(console: _Console, *, modules: Sequence[str] | None = None) -> int:
    """Headless self check used by packaging (``--selftest``)."""
    from radeonvi_launcher import hostenv, i18n
    from radeonvi_launcher.core.services import EXTRA_FACTORIES, SERVICE_FACTORIES
    from radeonvi_launcher.paths import Paths

    failures: list[str] = []
    names = list(modules) if modules is not None else sorted(
        {spec.partition(":")[0] for spec in (*SERVICE_FACTORIES.values(), *EXTRA_FACTORIES.values())}
        | {
            "radeonvi_launcher.core.launch",
            "radeonvi_launcher.core.scrub",
            "radeonvi_launcher.core.pyrunner",
        }
    )
    for name in names:
        try:
            importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"import {name}: {type(exc).__name__}: {exc}")
    for lang in i18n.LANGUAGES:
        t = i18n.Translator(language=lang)
        if lang != i18n.FALLBACK:
            missing = t.keys(i18n.FALLBACK) - t.keys(lang)
            if missing:
                failures.append(f"i18n {lang}: {len(missing)} missing keys")
    try:
        p = Paths.from_env({"HOME": "/nonexistent-selftest"})
        assert p.launcher_json.is_absolute()
        env = hostenv.child_env({"RVL_SELFTEST": "1"}, base={"PATH": "/usr/bin", "QT_X": "1"})
        assert "QT_X" not in env and env["RVL_SELFTEST"] == "1"
    except AssertionError:
        failures.append("paths/hostenv sanity")
    if "PySide6" in sys.modules:
        failures.append("PySide6 was imported by a headless command")
    for f in failures:
        console.error("selftest: " + f)
    console.print(f"selftest: {'FAIL' if failures else 'ok'} ({len(names)} modules)")
    return EXIT_ERROR if failures else EXIT_OK


# ====================================================================== main
def _gui(argv: list[str], console: _Console) -> int:
    if importlib.util.find_spec("radeonvi_launcher.ui.app") is None:
        console.error(_tr("console.cli.gui.missing"))
        return EXIT_ERROR
    try:
        mod = importlib.import_module("radeonvi_launcher.ui.app")
    except ImportError as exc:
        console.error(_tr("console.cli.gui.no_qt", reason=str(exc)))
        return EXIT_ERROR
    return int(mod.main(argv) or 0)


def _gui_selftest(console: _Console) -> int:
    if importlib.util.find_spec("radeonvi_launcher.ui.app") is None:
        console.error(_tr("console.cli.gui.missing"))
        return EXIT_ERROR
    mod = importlib.import_module("radeonvi_launcher.ui.app")
    fn: Callable[..., Any] | None = getattr(mod, "selftest", None)
    if not callable(fn):
        console.error(_tr("console.cli.gui.missing"))
        return EXIT_ERROR
    return int(fn() or 0)


def main(
    argv: Sequence[str] | None = None,
    *,
    services: Services | None = None,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    out = out or sys.stdout
    err = err or sys.stderr

    if raw[:1] == ["--pyrun"]:
        from radeonvi_launcher.core.pyrunner import run_script

        return run_script(raw[1:])

    before, passthrough = _split_passthrough(raw)
    parser = build_parser()
    args, unknown = parser.parse_known_args(before)
    console = _Console(out, err, verbose=args.verbose)

    if args.version:
        console.print(f"{APP_NAME} {__version__}")
        return EXIT_OK

    from radeonvi_launcher import i18n

    if args.lang:
        i18n.set_language(args.lang)
    else:
        i18n.set_language("auto")

    selected = [name for name in HEADLESS if getattr(args, name, None) not in (None, False)]
    if not selected:
        # No headless command: the GUI owns every remaining argument.
        return _gui(raw, console)
    if len(selected) > 1:
        console.error(_tr("console.cli.error.one_command", commands=", ".join("--" + s.replace("_", "-") for s in selected)))
        return EXIT_ERROR
    command = selected[0]
    if unknown or (args.assignments and command != "play") or (passthrough and command != "play"):
        bad = unknown or args.assignments or ["--"]
        console.error(_tr("console.cli.error.unknown_args", args=" ".join(bad)))
        return EXIT_ERROR

    if command == "selftest":
        code = selftest(console)
        if code == EXIT_OK and args.gui:
            code = _gui_selftest(console)
        return code

    svc = _make_services(services, console)
    if svc is None:
        return EXIT_ERROR
    try:
        from radeonvi_launcher.core.logtail import setup_launcher_logging

        setup_launcher_logging(svc.paths, verbose=args.verbose)
    except Exception:  # noqa: BLE001 - logging must never block a command
        pass

    try:
        if command == "play":
            return cmd_play(args, passthrough, svc, console)
        if command == "stop":
            return cmd_stop(svc, console)
        if command == "check":
            return cmd_check(args, svc, console)
        if command == "fix":
            return cmd_fix(args, svc, console)
        if command == "bench":
            return cmd_bench(args, svc, console)
        if command == "diagnostics":
            return cmd_diagnostics(args, svc, console)
        if command == "engine_install":
            return cmd_engine_install(args, svc, console)
        if command == "engine_build":
            return cmd_engine_build(args, svc, console)
        if command in ("add_to_steam", "remove_from_steam"):
            return cmd_steam(command == "add_to_steam", svc, console)
        if command == "update":
            return cmd_update(args, svc, console)
        if command in ("integrate", "unintegrate"):
            return cmd_integrate(command == "integrate", svc, console)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - last-resort message instead of a traceback
        if args.verbose:
            raise
        key = getattr(exc, "key", None)
        if isinstance(key, str) and "." in key and " " not in key:
            fmt = getattr(exc, "args_map", None) or {}
            reason = _tr(key, **dict(fmt))
        else:
            reason = f"{type(exc).__name__}: {exc}"
        console.error(_tr("console.cli.error.failed", reason=reason))
        return EXIT_ERROR
    return EXIT_ERROR


__all__ = ["EXIT_ACTION", "EXIT_ERROR", "EXIT_OK", "build_parser", "main", "selftest"]
