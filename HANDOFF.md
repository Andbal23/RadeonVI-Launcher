# Handoff (2026-12-12)

- Spec: ~/.local/state/vodka-linux-amd/handoff/launcher-spec-2026-12-12.md (source of truth; section 16 = task split).
- Phase 0 (skeleton, frozen contracts) is committed on main (6541583).
- Phase 1 (core modules A-E + design system) was interrupted; partial files are committed on branch
  wip/phase1-core (98b8e9a). Run the unit tests first (`QT_QPA_PLATFORM=offscreen python -m pytest`), then finish
  the missing modules per spec section 16, then Phase 2 (pages), Phase 3 (AppImage in podman ubuntu:22.04), review.
- Corrections to the spec: PortWatch Lab is https://portwatch-vi.xyz/lab/ (playability.minixs.dev is MiniXS-only);
  the engine now forces vkd3d-proton and has `scripts/run-linux.sh --check` / `--print-env`; add an FSR 4 selector
  (off / auto / int8) per ~/.local/state/vodka-linux-amd/handoff/quality-fsr4-plan-2026-12-12.md.
- Do not create the GitHub repo or a release without asking the owner. No GitHub Actions.
