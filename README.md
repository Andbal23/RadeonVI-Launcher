# RadeonVI Launcher

Desktop launcher for the [RadeonVI](https://github.com/Andbal23/RadeonVI)
engine on Linux with AMD GPUs (RADV). It checks readiness, keeps the engine,
Proton and vkd3d-proton set up, edits settings in plain English, runs
PortWatch benchmarks, and starts and stops the game. It ships as a single
AppImage.

Status: **pre-release (0.1.0 in development).** Install steps, screenshots
and the Hungarian section come with the first release.

License: GPL-3.0-or-later. Credits: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Not affiliated with AMD or Rockstar Games.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install pytest PySide6-Essentials
.venv/bin/python -m pytest                              # all tests
python3 -m unittest discover -s tests/unit -t .         # unit tests, stdlib only
.venv/bin/python -m radeonvi_launcher --version         # run from source (PYTHONPATH=src)
```

- Python 3.10 or newer. `core/`, `paths.py`, `hostenv.py`, `i18n.py` and the
  headless CLI use the standard library only and never import PySide6.
- GUI tests run offscreen (`tests/conftest.py` sets `QT_QPA_PLATFORM=offscreen`).
- The AppImage is built in a podman `ubuntu:22.04` container
  (`packaging/build-appimage.sh`). There are no GitHub Actions workflows.

## Contributing and file ownership

The launcher is built by several agents working in parallel on one tree. Each
file has exactly one owner. Create and edit only the files you own; send
change requests for any other file to the lead.

### Shared files (frozen after Phase 0, owned by the lead)

| File | Contract |
|---|---|
| `VERSION`, `pyproject.toml`, `requirements-build.txt`, `.gitignore`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `README.md` | Project metadata. Owners send credit lines for `THIRD_PARTY_NOTICES.md` to the lead. |
| `src/radeonvi_launcher/__init__.py` | `APP_NAME`, `APP_SLUG`, `APP_ID`, repo names, `PORTWATCH_LAB_URL`, `__version__`. |
| `src/radeonvi_launcher/paths.py` | `Paths.from_env(env, home)`: every XDG, launcher and engine location; `assert_writable()` guards the save directory. |
| `src/radeonvi_launcher/hostenv.py` | `child_env(overlay, overrides)`: the only way to build a child process env. |
| `src/radeonvi_launcher/i18n.py` | `tr(key, **fmt)`, `set_language()`, `on_language_changed()`, `qt_language_signal()`. |
| `src/radeonvi_launcher/core/types.py` | Frozen dataclasses: `Check`/`CheckResult`/`CheckContext`, `Fix`/`FixPlan`, `TaskEvent`, `LaunchSpec`, `ReleaseInfo`, `HardwareInfo`, `ProtonInstall`, ... |
| `src/radeonvi_launcher/core/services.py` | Service protocols, the `Services` container and the `Fake*` test doubles. Each owner exposes `create_service(services)` in the module listed in `SERVICE_FACTORIES` / `EXTRA_FACTORIES`. |
| `src/radeonvi_launcher/ui/theme.py` | The only place colour literals live: tokens, type scale, sizes, motion, QSS. |
| `src/radeonvi_launcher/ui/pages/__init__.py` | Page registry. Each page module exports `create_page(services, parent=None)`. |
| `tests/conftest.py`, `tests/unit/__init__.py`, `tests/unit/fixtures/__init__.py` | Test bootstrap and fixture helpers. |

### Owned areas

| Owner | Files | i18n areas |
|---|---|---|
| A: System & Readiness | `core/hardware.py`, `proton.py`, `vkd3d.py`, `runtimes.py`, `readiness.py`, `recommendations.py`, `doctor.py`; `ui/pages/setup.py`, `wizard.py` | `setup` |
| B: Distribution & Updates | `core/github.py`, `certs.py`, `download.py`, `engine.py`, `updater.py`, `integrate.py`; `packaging/**` (except `packaging/icon/`); `ui/pages/engine.py` | `engine`, `updater` |
| C: Config & Settings | `core/config.py`, `linuxenv.py`, `settings_ini.py`, `catalog.py`, `gamescope.py`; `ui/pages/settings.py`, `launch_options.py` | `settings`, `launch` |
| D: Shell & Design System | `ui/app.py`, `icons.py`, `mainwindow.py`, `workers.py`, `updater_dialog.py`, `ui/widgets/**`, `assets/**`, `packaging/icon/*`, `ui/pages/play.py`, `about.py`, `tests/gui/**`, `tools/contrast_check.py` | `common`, `shell`, `play` |
| E: Runtime, Logs & Labs | `cli.py`, `__main__.py`, `core/launch.py`, `process.py`, `logtail.py`, `labs.py`, `scrub.py`, `diagnostics.py`, `caches.py`, `saves.py`, `steam.py`, `pyrunner.py`; `ui/pages/console.py`, `labs.py`, `caches.py`; `tools/i18n_check.py` | `console`, `labs`, `caches` |

Every owner also owns the unit tests for their modules (`tests/unit/test_<module>.py`)
and their fixtures under `tests/unit/fixtures/<area>/`.

### Rules

- **No Qt in `core/`.** Functions that touch the filesystem take `root=`/`sysfs=`
  parameters (or a `CheckContext`) so tests run against fixture trees.
- **No colour literals outside `ui/theme.py`.** Pages are built from D's widgets.
- **Every child process** uses `hostenv.child_env()`.
- **The game's save directory is read-only.** Back up *from* it only; call
  `Paths.assert_writable()` before any write or delete.
- **Never print, log or commit the contents of the engine's `linux.env`**, and
  never commit personal paths, user names, e-mails or game folder names. Fixtures
  use `/home/user`, `tester` and `example.org`.
- **Translations:** keys live in `i18n/{en,hu}/<area>.json` as flat objects with
  keys relative to the area (`tr("play.dock.ready")` reads `"dock.ready"` from
  `play.json`). EN and HU must have the same keys and placeholders.
- **Root actions** go through `pkexec` only, after a confirmation dialog that
  shows the exact command.
- **Commits:** agents do not commit; the lead commits after each phase.
