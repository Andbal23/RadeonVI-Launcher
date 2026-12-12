# Third-party notices

RadeonVI Launcher is licensed under the GNU General Public License v3.0 or
later (see `LICENSE`). This file credits code, assets and libraries that the
launcher reuses, adapts or redistributes. Every adapted source file also
carries a header comment naming its origin.

## Adapted code (GPL-3.0 compatible)

### freaky-larp launcher (larp-xmem)

- Project: https://gitlab.com/freaky-larp-group/freaky-larp
- Revision studied: `1d40a7e`
- License: GPL-3.0 (appdata declares GPL-3.0-or-later)
- Used in:
  - `src/radeonvi_launcher/hostenv.py`: the `LD_LIBRARY_PATH_ORIG` restore and
    the `PYTHON*`/`QT_*` stripping for child processes follow
    `_start_script()` in `linux/launcher/larp_launcher.py`.
  - Later phases (add an entry when the code lands): updater, system
    certificates, Steam shortcut, process tree, log filter, GPU arch table,
    backdrop and Play/Stop widgets, AppImage build patterns and their tests.
- The larp-xmem name, icon and wordmark are not reused.

### VIctory-xmem launcher (Xmemlauncher)

- Project: https://github.com/lobomfz/VIctory-xmem
- License: GPL-3.0-or-later
- Used as a design reference (readiness pills, per-row quick fixes,
  plain-English setting descriptions, sticky unsaved bar, headless `--play`
  path, diagnostics redaction approach). If any of its code is copied, it is
  listed here with the file it went into.

### RadeonVI

- Project: https://github.com/Andbal23/RadeonVI (same author)
- License: GPL-3.0
- `LICENSE` text is copied from this repository. Later phases port the
  launcher scrubber/labs helpers (`launcher/vodka_launcher.py`), the runtime
  DLL manifest (`scripts/get-runtimes.ps1`), the settings catalog reference
  (`crates/larp-game/src/settings.rs`) and the banner palette.

## Libraries (bundled in the AppImage)

| Component | License | Notes |
|---|---|---|
| Qt 6 / PySide6-Essentials / shiboken6 | LGPL-3.0 | Shipped as shared libraries in a PyInstaller onedir tree, so users can replace them. The LGPL text is shipped in `usr/share/doc/radeonvi-launcher/`. |
| CPython | PSF-2.0 | Interpreter embedded by PyInstaller. |
| PyInstaller bootloader | GPL-2.0-or-later with the bootloader exception | Build tool; only the bootloader is shipped. |

## Fonts and icons (added in Phase 1)

| Asset | License |
|---|---|
| Archivo (variable) | SIL Open Font License 1.1 |
| JetBrains Mono | SIL Open Font License 1.1 |
| Lucide icons (subset) | ISC |

## Style inspiration only (no code or assets)

The MiniXS launcher (https://github.com/Androtim/MiniXS) has no published
license and is treated as all rights reserved. The ideas of a left rail,
status bar, launch dock and staged updater card are reimplemented from
scratch with the original "RadeonVI Ember" palette. No MiniXS code, CSS,
extracted assets, monogram, ridge geometry or token values are used.

## Trademarks

RadeonVI Launcher is not affiliated with AMD or Rockstar Games. AMD and
Radeon are trademarks of Advanced Micro Devices, Inc. No AMD or Rockstar
marks are used in the launcher's icon or branding.
