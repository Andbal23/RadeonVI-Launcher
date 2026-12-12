"""Test helpers for owner E's modules (runtime, logs, labs).

Builds synthetic game/engine/Proton trees under a temp home and an all-fake
``Services`` container around them. Nothing here touches the real home.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from radeonvi_launcher.core.services import FakeConfig, FakeEngine, FakeProton, Services
from radeonvi_launcher.core.types import EngineInfo, EngineMode, ProtonInstall, ProtonKind
from radeonvi_launcher.paths import Paths


def make_exec(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@dataclass
class Tree:
    home: Path
    paths: Paths
    game_dir: Path
    engine_root: Path
    exe: Path
    proton: ProtonInstall
    env: dict[str, str]


def make_tree(home: Path, *, with_engine: bool = True) -> Tree:
    env = {"HOME": str(home), "USER": "tester", "PATH": "/usr/bin:/bin"}
    paths = Paths.from_env(env, home=home)
    game_dir = home / "Games" / "TestGame"
    game_dir.mkdir(parents=True)
    (game_dir / "game_scarlett_master.exe").write_bytes(b"MZ")
    engine = home / "src" / "engine"
    exe = engine / "vodka.exe"
    if with_engine:
        make_exec(engine / "scripts" / "run-linux.sh", "#!/usr/bin/env bash\necho run-linux \"$@\"\n")
        exe.write_bytes(b"MZ")
    proton_path = home / ".local/share/Steam/compatibilitytools.d/GE-Proton11-17"
    make_exec(proton_path / "files/bin/wine")
    make_exec(proton_path / "files/bin/wineserver")
    proton = ProtonInstall(
        name="GE-Proton11-17",
        path=proton_path,
        realpath=proton_path,
        kind=ProtonKind.GE,
        version=(11, 17),
    )
    return Tree(home, paths, game_dir, engine, exe, proton, env)


def fake_services(tree: Tree, *, config: dict[str, Any] | None = None, engine_env: dict[str, str] | None = None,
                  **overrides: Any) -> Services:
    data: dict[str, Any] = {
        "schema_version": 1,
        "paths": {"game_dir": str(tree.game_dir)},
        "active_preset": "4k-hdr",
        "gamescope": {"enabled": False},
        "mangohud": {"enabled": False},
    }
    if config:
        for key, value in config.items():
            node = data
            parts = key.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
    info = EngineInfo(mode=EngineMode.SOURCE, root=tree.engine_root, exe=tree.exe, commit="abc1234")
    services = Services.fake(
        tree.paths,
        config=FakeConfig(tree.paths.launcher_json, data, engine_env or {}),
        engine=FakeEngine(info),
        proton=FakeProton([tree.proton]),
        **overrides,
    )
    return services


def clean_env(tree: Tree, **extra: str) -> dict[str, str]:
    env = dict(tree.env)
    env.update(extra)
    return env


def tree_snapshot(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """path -> (size, mtime_ns, bytes) for every file below ``root``."""
    out: dict[str, tuple[int, int, bytes]] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            p = Path(dirpath) / name
            st = p.lstat()
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns, p.read_bytes() if p.is_file() else b"")
    return out
