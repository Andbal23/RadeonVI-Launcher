# SPDX-License-Identifier: GPL-3.0-or-later
"""core.linuxenv: bash-subset parsing, managed/overrides blocks, safe writes."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import unittest
from pathlib import Path

from radeonvi_launcher.core import linuxenv
from radeonvi_launcher.core.linuxenv import (
    BLOCK_MANAGED,
    BLOCK_OVERRIDES,
    BLOCK_USER,
    MANAGED_BEGIN,
    MANAGED_END,
    OVERRIDES_BEGIN,
    LinuxEnvDocument,
    LinuxEnvError,
)
from radeonvi_launcher.paths import Paths, ProtectedPathError
from tests.unit.fixtures import fixture, home_env, temp_home

BASH = shutil.which("bash")


def bash_source(path: Path, keys: list[str], env: dict[str, str] | None = None) -> dict[str, str]:
    """What bash itself gets after ``source path`` (golden reference)."""
    script = "source \"$1\" >/dev/null 2>&1; shift; for k in \"$@\"; do printf '%s=%s\\0' \"$k\" \"${!k-<unset>}\"; done"
    out = subprocess.run(
        [BASH, "-c", script, "bash", str(path), *keys],
        env=env or {"HOME": "/home/user", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        check=True,
    ).stdout.decode()
    pairs = [p for p in out.split("\0") if p]
    return dict(p.split("=", 1) for p in pairs)


class ParseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.doc = LinuxEnvDocument.load(fixture("env", "user.env"))

    def test_values_like_bash(self) -> None:
        env = {"HOME": "/home/user"}
        eff = self.doc.effective(env)
        self.assertEqual(eff["GAME_DIR"], "/home/user/Games/Example Game")
        self.assertEqual(eff["LARP_MIP_BIAS"], "off")
        self.assertEqual(eff["VKD3D_DLL_DIR"], "/home/user/vkd3d/build/libs")
        self.assertEqual(eff["LARP_DATA_LINUX"], "/home/user/.local/share/vodka-data")
        self.assertEqual(eff["B"], "1 two")
        self.assertNotIn("C", eff)  # unset at the end

    @unittest.skipUnless(BASH, "bash not installed")
    def test_matches_real_bash(self) -> None:
        keys = ["GAME_DIR", "PROTON_DIR", "LARP_MIP_BIAS", "LARP_CARD_BUDGET_MB", "VKD3D_DLL_DIR",
                "LARP_DATA_LINUX", "A", "B"]
        want = bash_source(fixture("env", "user.env"), keys)
        got = self.doc.effective({"HOME": "/home/user", "PATH": "/usr/bin:/bin"})
        for k in keys:
            self.assertEqual(got[k], want[k], k)

    def test_export_flags_and_blocks(self) -> None:
        by_key = {a.key: a for a in self.doc.assignments({"HOME": "/home/user"}) if a.value is not None}
        self.assertTrue(by_key["PROTON_DIR"].exported)
        self.assertFalse(by_key["GAME_DIR"].exported)
        self.assertEqual(by_key["GAME_DIR"].block, BLOCK_USER)

    def test_conditional_lines_are_dynamic(self) -> None:
        hdr = [a for a in self.doc.assignments({}) if a.key == "LARP_HDR"]
        self.assertEqual(len(hdr), 1)
        self.assertTrue(hdr[0].dynamic)
        self.assertTrue(self.doc.has_logic())
        self.assertIn(10, self.doc.logic_lines())

    def test_unknown_variables_are_dynamic_without_env(self) -> None:
        by_key = {a.key: a for a in self.doc.assignments() if a.value is not None}
        self.assertTrue(by_key["LARP_DATA_LINUX"].dynamic)
        self.assertFalse(by_key["GAME_DIR"].dynamic)

    def test_duplicate_keys_last_wins(self) -> None:
        doc = LinuxEnvDocument.parse("X=1\nexport X=2\nX=3 # c\n")
        self.assertEqual(doc.effective({})["X"], "3")

    def test_quotes_and_escapes(self) -> None:
        doc = LinuxEnvDocument.parse(
            "A='a b'\nB=\"x \\\"q\\\" \\$HOME\"\nC=a\\ b\nD=\nE=''\nF=a#b\nG=${UNSET-dflt}\nH=${A:+set}\n"
        )
        eff = doc.effective({})
        self.assertEqual(eff["A"], "a b")
        self.assertEqual(eff["B"], 'x "q" $HOME')
        self.assertEqual(eff["C"], "a b")
        self.assertEqual(eff["D"], "")
        self.assertEqual(eff["E"], "")
        self.assertEqual(eff["F"], "a#b")
        self.assertEqual(eff["G"], "dflt")
        self.assertEqual(eff["H"], "set")

    def test_commands_are_logic_not_assignments(self) -> None:
        doc = LinuxEnvDocument.parse("X=$(whoami)\nY=1 some_command\nZ+=x\necho hi\n")
        self.assertEqual(doc.effective({}), {})
        self.assertEqual(doc.logic_lines(), (1, 2, 3, 4))

    def test_bom_and_crlf_are_normalized(self) -> None:
        doc = LinuxEnvDocument.parse("\ufeffA=1\r\nB=2\r\n")
        self.assertEqual(doc.effective({}), {"A": "1", "B": "2"})
        self.assertEqual(doc.text(), "A=1\nB=2\n")

    def test_repr_hides_values(self) -> None:
        doc = LinuxEnvDocument.parse("SECRET_TOKEN=hunter2\n")
        self.assertNotIn("hunter2", repr(doc))
        self.assertNotIn("hunter2", repr(doc.assignments()))


class BlocksTest(unittest.TestCase):
    def test_new_block_is_appended_and_user_lines_kept(self) -> None:
        original = fixture("env", "user.env").read_text(encoding="utf-8")
        doc = LinuxEnvDocument.parse(original)
        doc.update_managed({"LARP_PERF_OVERLAY": "full", "LARP_GAMEMODE": "0"})
        text = doc.text()
        self.assertTrue(text.startswith(original))
        tail = text[len(original):].splitlines()
        self.assertEqual(tail[0], "")
        self.assertEqual(tail[1], MANAGED_BEGIN)
        self.assertIn("export LARP_PERF_OVERLAY=full", tail)
        self.assertIn("LARP_GAMEMODE=0", tail)  # script-only: not exported
        self.assertEqual(tail[-1], MANAGED_END)

    def test_update_is_idempotent(self) -> None:
        doc = LinuxEnvDocument.load(fixture("env", "blocks.env"))
        before = doc.text()
        doc.update_managed({"LARP_PERF_OVERLAY": "simple"})
        self.assertEqual(doc.text(), before)
        doc2 = LinuxEnvDocument.parse(doc.text())
        doc2.update_managed(doc2.managed())
        doc2.update_overrides(doc2.overrides())
        self.assertEqual(doc2.text(), before)

    def test_update_and_remove_keep_position(self) -> None:
        doc = LinuxEnvDocument.load(fixture("env", "blocks.env"))
        doc.update_managed({"LARP_GAMEMODE": None, "LARP_MIP_BIAS": "auto"})
        self.assertEqual(
            doc.managed(), {"LARP_PERF_OVERLAY": "simple", "LARP_UPSCALER_SCALE": "0.6667", "LARP_MIP_BIAS": "auto"}
        )
        lines = doc.lines
        self.assertEqual(lines[0], "# user line before")
        self.assertEqual(lines[-1], "export LARP_PERF_OVERLAY=0")
        self.assertLess(lines.index(MANAGED_BEGIN), lines.index(OVERRIDES_BEGIN))

    def test_overrides_follow_managed_and_win(self) -> None:
        doc = LinuxEnvDocument.parse("")
        doc.update_overrides({"LARP_MIP_BIAS": "off"})
        doc.update_managed({"LARP_MIP_BIAS": "auto"})
        self.assertLess(doc.lines.index(MANAGED_BEGIN), doc.lines.index(OVERRIDES_BEGIN))
        self.assertEqual(doc.effective({})["LARP_MIP_BIAS"], "off")
        shadow = doc.shadowing("LARP_MIP_BIAS")
        assert shadow is not None
        self.assertEqual(shadow.block, BLOCK_OVERRIDES)

    def test_empty_blocks_are_removed(self) -> None:
        doc = LinuxEnvDocument.parse("A=1\n")
        doc.update_managed({"B": "2"})
        doc.update_managed({"B": None})
        self.assertEqual(doc.text(), "A=1\n\n")  # the separating blank line stays
        doc.reset_managed()
        self.assertNotIn(MANAGED_BEGIN, doc.text())

    def test_reset_managed_keeps_overrides(self) -> None:
        doc = LinuxEnvDocument.load(fixture("env", "blocks.env"))
        doc.reset_managed()
        self.assertEqual(doc.managed(), {})
        self.assertEqual(doc.overrides(), {"RADV_PERFTEST": "gpl"})

    def test_conflicts_and_shadowing(self) -> None:
        doc = LinuxEnvDocument.load(fixture("env", "blocks.env"))
        conflicts = {c.key: c for c in doc.conflicts()}
        self.assertFalse(conflicts["LARP_PERF_OVERLAY"].wins)
        self.assertEqual(conflicts["LARP_PERF_OVERLAY"].other_line, 16)
        shadow = doc.shadowing("LARP_PERF_OVERLAY")
        assert shadow is not None
        self.assertEqual(shadow.lineno, 16)
        self.assertIsNone(doc.shadowing("LARP_SKIP_INTRO"))  # before the block: managed would win
        self.assertEqual(doc.effective({})["LARP_PERF_OVERLAY"], "0")
        blocks = {a.key: a.block for a in doc.assignments() if a.key in ("LARP_GAMEMODE", "RADV_PERFTEST")}
        self.assertEqual(blocks, {"LARP_GAMEMODE": BLOCK_MANAGED, "RADV_PERFTEST": BLOCK_OVERRIDES})

    def test_no_shadow_without_blocks(self) -> None:
        doc = LinuxEnvDocument.parse("export LARP_MIP_BIAS=off\n")
        self.assertIsNone(doc.shadowing("LARP_MIP_BIAS"))  # a new block goes after it

    def test_damaged_markers_raise(self) -> None:
        with self.assertRaises(LinuxEnvError):
            LinuxEnvDocument.parse(f"{MANAGED_BEGIN}\nA=1\n")
        with self.assertRaises(LinuxEnvError):
            LinuxEnvDocument.parse(f"{MANAGED_END}\n{MANAGED_BEGIN}\n")

    def test_validation(self) -> None:
        doc = LinuxEnvDocument.parse("")
        for bad in ({"1BAD": "x"}, {"A-B": "x"}, {"A": "x\ny"}, {"A": "nul\x00"}):
            with self.assertRaises(LinuxEnvError):
                doc.update_managed(bad)
        try:
            doc.update_managed({"TOKEN": "secret\nvalue"})
        except LinuxEnvError as exc:
            self.assertNotIn("secret", str(exc))

    @unittest.skipUnless(BASH, "bash not installed")
    def test_rendered_values_round_trip_through_bash(self) -> None:
        values = {
            "V_SPACE": "a b  c",
            "V_QUOTE": "it's \"quoted\"",
            "V_DOLLAR": "$HOME and ${X} and `cmd`",
            "V_EMPTY": "",
            "V_SEMI": "d3d12=n;d3d12core=n;dxgi=n,b",
            "V_HASH": "#notacomment",
            "V_UNICODE": "árvíztűrő",
        }
        doc = LinuxEnvDocument.parse("")
        doc.update_managed(values)
        with temp_home() as home:
            path = home / "linux.env"
            path.write_text(doc.text(), encoding="utf-8")
            got = bash_source(path, list(values))
        self.assertEqual(got, values)
        self.assertEqual(LinuxEnvDocument.parse(doc.text()).managed(), values)

    def test_should_export(self) -> None:
        self.assertFalse(linuxenv.should_export("LARP_CARD_BUDGET_MB"))
        self.assertFalse(linuxenv.should_export("LARP_GPU_PERF"))
        self.assertFalse(linuxenv.should_export("VKD3D_DLL_DIR"))
        self.assertTrue(linuxenv.should_export("LARP_MIP_BIAS"))
        self.assertTrue(linuxenv.should_export("WAYLANDDRV_PRIMARY_MONITOR"))


class FileTest(unittest.TestCase):
    def setUp(self) -> None:
        linuxenv.reset_session_backups()

    def test_save_creates_private_file_and_backs_up_once(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            target = paths.linux_env
            doc = LinuxEnvDocument.load(target)
            doc.update_managed({"LARP_PERF_OVERLAY": "full"})
            self.assertTrue(linuxenv.save(doc, target, backup_path=paths.linux_env_backup,
                                          assert_writable=paths.assert_writable))
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            self.assertFalse(paths.linux_env_backup.exists())  # nothing to back up
            first = target.read_text(encoding="utf-8")

            doc = LinuxEnvDocument.load(target)
            doc.update_managed({"LARP_PERF_OVERLAY": "simple"})
            linuxenv.reset_session_backups()
            self.assertTrue(linuxenv.save(doc, target, backup_path=paths.linux_env_backup))
            self.assertEqual(paths.linux_env_backup.read_text(encoding="utf-8"), first)

            doc.update_managed({"LARP_PERF_OVERLAY": "0"})
            self.assertTrue(linuxenv.save(doc, target, backup_path=paths.linux_env_backup))
            # second write in the same session: the backup still holds the original
            self.assertEqual(paths.linux_env_backup.read_text(encoding="utf-8"), first)

    def test_unchanged_text_is_not_written(self) -> None:
        with temp_home() as home:
            target = home / "linux.env"
            target.write_text("A=1\n", encoding="utf-8")
            os.utime(target, (1, 1))
            doc = LinuxEnvDocument.load(target)
            self.assertFalse(linuxenv.save(doc, target))
            self.assertEqual(target.stat().st_mtime, 1)
            self.assertFalse((home / "linux.env.bak").exists())

    def test_symlink_target_is_replaced_and_mode_kept(self) -> None:
        with temp_home() as home:
            real = home / "dotfiles" / "linux.env"
            real.parent.mkdir()
            real.write_text("A=1\n", encoding="utf-8")
            os.chmod(real, 0o640)
            link = home / "linux.env"
            link.symlink_to(real)
            doc = LinuxEnvDocument.load(link)
            doc.update_managed({"B": "2"})
            linuxenv.save(doc, link)
            self.assertTrue(link.is_symlink())
            self.assertIn("B=2", real.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o640)

    def test_assert_writable_is_honoured(self) -> None:
        with temp_home() as home:
            paths = Paths.from_env(home_env(home), home=home)
            inside = paths.saves_dir / "linux.env"
            doc = LinuxEnvDocument.parse("A=1\n")
            with self.assertRaises(ProtectedPathError):
                linuxenv.save(doc, inside, assert_writable=paths.assert_writable)
            self.assertFalse(paths.saves_dir.exists())

    def test_read_effective_chains_files_in_order(self) -> None:
        with temp_home() as home:
            first = home / "a.env"
            second = home / "b.env"
            first.write_text("X=1\nY=${X}0\n", encoding="utf-8")
            second.write_text("X=2\nZ=$Y-$X\nunset Y\n", encoding="utf-8")
            eff = linuxenv.read_effective([first, home / "missing.env", second], {"HOME": str(home)})
            self.assertEqual(eff, {"X": "2", "Z": "10-2"})


class OverridesEditorTest(unittest.TestCase):
    def test_parse_and_format(self) -> None:
        values, errors = linuxenv.parse_override_lines(
            "# comment\nexport A=1\nB='x y'\nC=$HOME\nnot an assignment\nA=2\n\n1X=3\n"
        )
        self.assertEqual(values, {"A": "2", "B": "x y"})
        self.assertEqual(
            errors,
            [
                (4, "settings.overrides.error.dynamic"),
                (5, "settings.overrides.error.syntax"),
                (6, "settings.overrides.error.duplicate"),
                (8, "settings.overrides.error.syntax"),
            ],
        )
        text = linuxenv.format_override_lines({"A": "1", "B": "x y", "C": "$lit"})
        self.assertEqual(linuxenv.parse_override_lines(text), ({"A": "1", "B": "x y", "C": "$lit"}, []))


if __name__ == "__main__":
    unittest.main()
