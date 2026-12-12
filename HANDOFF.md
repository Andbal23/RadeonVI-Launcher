# Handoff (2026-12-12)

- Spec: `~/.local/state/vodka-linux-amd/handoff/launcher-spec-2026-12-12.md` (source of truth; section 16 = task split) and `~/.local/state/vodka-linux-amd/handoff/quality-fsr4-plan-2026-12-12.md`.
- Phase 0 (skeleton, frozen contracts), Phase 1 (core modules A-E, design system, FSR 4/hardware tiers/`--detect` parser, defaults `upscaler_sharpening=0.2` / `LARP_MIP_BIAS=off` / `LARP_HDR_PAPER_WHITE=150`, EN/HU i18n, unit tests), and Phase 2 (all 10 UI pages, offscreen GUI tests, `--selftest --gui`) are complete and verified on `main` (`297 passed, 14 subtests passed`, `i18n_check: 0 problem(s)`, `contrast_check: all 18 pairs passed`, `--selftest --gui` exit 0).
- Spec corrections applied:
  - PortWatch Lab URL is `https://portwatch-vi.xyz/lab/` (`playability.minixs.dev` is not used).
  - Engine forces vkd3d-proton and provides `scripts/run-linux.sh --check`, `--print-env`, and `--detect` (`parse_detect_line` aligned with real `key=value` output).
  - FSR 4 selector (`off` / `auto` / `int8` / `int8_lite` / `int8_rdna2` / `fp8` per GPU generation writing `LARP_FSR4` plus advanced `LARP_FSR4_PROVIDER` and FSR 4 driver DLL fetch).
  - MiniXS Launcher was visual style inspiration only (zero code or assets copied); GPLv3 sources (e.g., freaky-larp, VIctory-xmem) credited where adapted.
- Remaining:
  - Phase 3: AppImage build in `podman` `ubuntu:22.04` (`packaging/build-appimage.sh`) + review.
  - Optional: create a GitHub repo / release only when the owner explicitly asks. Never add GitHub Actions.
- Launch locally right now: `PYTHONPATH=src .venv/bin/python -m radeonvi_launcher` (headlessly verify with `PYTHONPATH=src QT_QPA_PLATFORM=offscreen .venv/bin/python -m radeonvi_launcher --selftest --gui`).
