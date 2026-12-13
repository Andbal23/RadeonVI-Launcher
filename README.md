# RadeonVI Launcher

RadeonVI Launcher is a Linux desktop app for the [RadeonVI](https://github.com/Andbal23/RadeonVI)
compatibility layer on AMD Radeon GPUs. It checks system requirements, manages
engine and Proton versions, configures graphics and runs PortWatch benchmarks.
The launcher ships as a single x86-64 AppImage.

## Install

Download the [x86-64 AppImage](https://github.com/Andbal23/RadeonVI-Launcher/releases/latest/download/RadeonVI-Launcher-x86_64.AppImage)
and [SHA256SUMS](https://github.com/Andbal23/RadeonVI-Launcher/releases/latest/download/SHA256SUMS) into the same folder.

```sh
sha256sum --check --ignore-missing SHA256SUMS
chmod +x RadeonVI-Launcher-x86_64.AppImage
./RadeonVI-Launcher-x86_64.AppImage
```

Open Setup to choose the game folder, install a matching RadeonVI engine and check Proton and runtime requirements.
The AppImage does not include game files. For a FUSE-free launch, use the AppImage option `--appimage-extract-and-run`.

Licensed under GPL-3.0-or-later. See [third-party notices](THIRD_PARTY_NOTICES.md).
Independent project, unaffiliated with AMD or Rockstar Games.

## Display and performance

The first launch uses English. You can change the language in Settings.
Play offers six ultrawide profiles from 2560×1080 through 5120×2160.
Each passes `--resolution WxH` to a matching RadeonVI engine and keeps the
configured HDR preference. Saving a display edit switches Play to Custom.
Older engines without this flag need to be updated before using these profiles.

With RadeonVI 0.7.3 or later, **Settings → Performance → Anisotropic filtering**
sets the minimum filtering level for eligible textures. Try 8× and compare the
frame times in the same scene. Off keeps the original values.

Quality selects FSR Quality, 0.4 sharpening and a soft texture mip bias.
Use Performance to reduce render scale, draw distance and traffic density.
Direct buffer writes are experimental and require Resizable BAR.
Save a custom graphics configuration before switching profiles. Custom restores the last saved values for the settings controlled by the presets. Play lists display and graphics separately.

With RadeonVI 0.7.4 or newer, open F10 → Picture → Upscaler mode while playing, press Enter, choose a mode with Left/Right and confirm. A render reset may briefly interrupt the image. A saved launcher scale sets the starting mode again on the next launch. Explicit external overrides remain locked.

The engine packaging patch includes the Linux runtime scripts and resolution list.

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
