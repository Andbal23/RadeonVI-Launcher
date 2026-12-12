# SPDX-License-Identifier: GPL-3.0-or-later
"""core.process: /proc tree scan, PID-reuse guard, live tree kill, external detection."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from radeonvi_launcher.core import process


class ProcTreeTest(unittest.TestCase):
    def test_synthetic_proc_tree_and_external_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = Path(td)
            # pid 100 (session 100), child 101, grandchild 102, unrelated 200
            for pid, ppid, sid, start in (
                (100, 1, 100, 1111),
                (101, 100, 100, 2222),
                (102, 101, 100, 3333),
                (200, 1, 200, 4444),
            ):
                d = proc / str(pid)
                d.mkdir()
                (d / "stat").write_text(f"{pid} (proc) S {ppid} {pid} {sid} 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {start} 0 0\n")
                (d / "cmdline").write_bytes(b"sleep\x0010\x00")
                (d / "environ").write_bytes(b"")
            (proc / "101" / "cmdline").write_bytes(b"wine64\x00C:\\vodka.exe\x00")
            (proc / "101" / "environ").write_bytes(b"WINEPREFIX=/home/u/pfx\x00")

            tree = process.process_tree(100, proc_root=proc)
            self.assertEqual([p for p, _ in tree], [100, 101, 102])
            self.assertTrue(process.is_game_cmdline(["wine64", "Z:\\home\\u\\vodka.exe"]))
            self.assertFalse(process.is_game_cmdline(["bash", "run-linux.sh"]))

            # PID-reuse guard refuses mismatched start time
            self.assertEqual(process.signal_process_tree([(101, 9999)], signal.SIGTERM, proc_root=proc), 0)

    def test_real_nested_process_tree_kill(self) -> None:
        # Spawn a parent python process that spawns a child sleep, then stop it via process_tree
        child_script = "import subprocess, time, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); print(p.pid, flush=True); time.sleep(30)"
        proc = subprocess.Popen([sys.executable, "-c", child_script], stdout=subprocess.PIPE, start_new_session=True)
        try:
            assert proc.stdout is not None
            child_pid = int(proc.stdout.readline().decode().strip())
            tree = process.process_tree(proc.pid)
            pids = {p for p, _ in tree}
            self.assertIn(proc.pid, pids)
            self.assertIn(child_pid, pids)
            sent = process.signal_process_tree(tree, signal.SIGKILL)
            self.assertGreaterEqual(sent, 2)
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
