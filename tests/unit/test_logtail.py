"""core.logtail: LogFilter, Tail, classify, perf lines, log sources and pruning."""

import logging
import os
import unittest
from pathlib import Path

from radeonvi_launcher.core import logtail
from radeonvi_launcher.core.logtail import LogFilter, LogService, LogSource, Tail, classify, perf_summary
from radeonvi_launcher.paths import Paths
from tests.unit.fixtures import fixture, temp_home

FRAME = "60.1 fps, 16.6 ms/frame (2.1 ms preparing: x), {draws} draws/frame; dropped per frame: 0 without a host pipeline (0 being made)"


class LogFilterTest(unittest.TestCase):
    def test_utf8_split_across_chunks_and_ansi_and_cr(self) -> None:
        f = LogFilter()
        data = "héllo \x1b[31mred\x1b[0m\nprogress 10%\rprogress 100%\r\npart".encode()
        cut = data.index(b"\xc3") + 1  # split inside the two-byte 'é'
        lines = f.feed(data[:cut]) + f.feed(data[cut:])
        self.assertEqual(lines, ["héllo red", "progress 100%"])
        self.assertEqual(f.flush(), ["part"])
        self.assertEqual(f.flush(), [])

    def test_invalid_bytes_replaced(self) -> None:
        self.assertEqual(LogFilter().feed(b"a\xffb\n"), ["a�b"])


class TailTest(unittest.TestCase):
    def test_append_truncate_and_replace(self) -> None:
        with temp_home() as home:
            p = home / "play.log"
            t = Tail(p)
            self.assertEqual(t.read_new(), [])  # missing file
            p.write_text("one\ntwo\npar")
            self.assertEqual(t.read_new(), ["one", "two"])
            with p.open("a") as fh:
                fh.write("tial\nthree\n")
            self.assertEqual(t.read_new(), ["partial", "three"])
            p.write_text("new\n")  # truncated by run-linux.sh at start
            self.assertEqual(t.read_new(), ["new"])
            self.assertEqual(t.reset_count, 1)
            p2 = home / "other.log"
            p2.write_text("replaced file with more content\n")
            os.replace(p2, p)
            self.assertEqual(t.read_new(), ["replaced file with more content"])
            self.assertEqual(t.reset_count, 2)

    def test_from_end_skips_partial_first_line(self) -> None:
        with temp_home() as home:
            p = home / "big.log"
            p.write_text("".join(f"line {i}\n" for i in range(1000)))
            t = Tail(p, from_end_bytes=30)
            lines = t.read_new()
            self.assertEqual(lines[-1], "line 999")
            self.assertTrue(all(line.startswith("line ") for line in lines))
            self.assertLess(len(lines), 5)

    def test_tail_lines(self) -> None:
        with temp_home() as home:
            p = home / "x.log"
            p.write_text("".join(f"{i}\n" for i in range(50)))
            self.assertEqual(logtail.tail_lines(p, 3), ["47", "48", "49"])
            self.assertEqual(logtail.tail_lines(home / "missing", 3), [])


class ClassifyTest(unittest.TestCase):
    def test_roles(self) -> None:
        self.assertEqual(classify("==> Launching VODKA Linux+AMD (3840x2160)"), "launcher")
        self.assertEqual(classify("    Exe:         ~/vodka.exe"), "launcher")
        self.assertEqual(classify("host device: no D3D12 device 0x80004002"), "err")
        self.assertEqual(classify("VK_ERROR_DEVICE_LOST"), "err")
        self.assertEqual(classify("warning: --hud requested but MangoHud is not installed"), "warn")
        self.assertEqual(classify(FRAME.format(draws=4000)), "perf")
        self.assertEqual(classify("plain text"), "default")

    def test_fixture_log_has_every_role(self) -> None:
        lines = fixture("logs", "play-sample.log").read_text(encoding="utf-8").splitlines()
        roles = {classify(line) for line in lines}
        self.assertTrue({"launcher", "err", "warn", "perf", "default"} <= roles)


class PerfTest(unittest.TestCase):
    def test_perf_summary_ignores_menus(self) -> None:
        lines = [FRAME.format(draws=4), FRAME.replace("60.1", "50.0").format(draws=3000), FRAME.format(draws=3000)]
        s = perf_summary(lines)
        assert s is not None
        self.assertEqual(s["samples"], 2)
        self.assertEqual(s["avg_fps"], 55.0)
        self.assertIsNone(perf_summary(["nothing"]))

    def test_fixture_perf(self) -> None:
        lines = fixture("logs", "play-sample.log").read_text(encoding="utf-8").splitlines()
        s = perf_summary(lines)
        assert s is not None
        self.assertGreater(s["avg_fps"], 0)


class SourcesTest(unittest.TestCase):
    def _paths(self, home: Path) -> Paths:
        return Paths.from_env({"HOME": str(home)}, home=home)

    def test_sources_latest_and_prune(self) -> None:
        with temp_home() as home:
            paths = self._paths(home)
            paths.logs_dir.mkdir(parents=True)
            files = []
            for i in range(25):
                p = paths.logs_dir / f"play-2026121{i // 10}T0000{i % 10:02d}Z.log"
                p.write_text(str(i))
                os.utime(p, (1000 + i, 1000 + i))
                files.append(p)
            self.assertEqual(logtail.source_path(paths, "game"), files[-1])
            logtail.point_latest(paths, files[3])
            self.assertTrue(paths.latest_play_log.is_symlink())
            self.assertEqual(logtail.source_path(paths, LogSource.GAME), files[3].resolve())
            removed = logtail.prune_logs(paths, "game", keep=20, protect=[files[3]])
            self.assertEqual(len(removed), 4)
            self.assertTrue(files[3].exists())
            self.assertFalse(files[0].exists())
            self.assertTrue(files[-1].exists())
            self.assertIsNone(logtail.source_path(paths, "bench"))
            svc = LogService(paths)
            self.assertEqual(svc.info("game").path, files[3].resolve())
            self.assertIsNotNone(svc.tail("game"))
            self.assertIsNone(svc.tail("build"))

    def test_launcher_logging_rotates_into_state_dir(self) -> None:
        with temp_home() as home:
            paths = self._paths(home)
            logger = logtail.setup_launcher_logging(paths)
            logger.info("hello %s", "world")
            for h in logger.handlers:
                h.flush()
            self.assertIn("hello world", paths.launcher_log.read_text())
            # idempotent: handlers are replaced, not stacked
            logtail.setup_launcher_logging(paths)
            self.assertEqual(sum(1 for h in logger.handlers if getattr(h, "_rvl", False)), 1)
            for h in list(logger.handlers):
                logger.removeHandler(h)
                h.close()
            self.assertEqual(logtail.source_path(paths, "launcher"), paths.launcher_log)
            logging.getLogger("radeonvi_launcher").propagate = True

    def test_parse_fsr_log(self) -> None:
        ok_lines = [
            "run-linux: fsr4=fp8 provider=driver gen=rdna4 gc=12.0.0",
            'ffx: FSR requested=4.1.2 runs="4.1.2"',
        ]
        st = logtail.parse_fsr_log(ok_lines)
        assert st is not None
        self.assertEqual(st.requested_mode, "fp8")
        self.assertEqual(st.provider, "driver")
        self.assertEqual(st.running_version, "4.1.2")
        self.assertFalse(st.mismatch)

        bad_lines = [
            "run-linux: fsr4=int8 provider=sdk gen=rdna3 gc=11.0.0",
            'ffx: runs="3.1.6"',
            "CRITICAL: FSR 4 requested (int8) but 3.1.6 runs",
        ]
        st2 = logtail.parse_fsr_log(bad_lines)
        assert st2 is not None
        self.assertTrue(st2.mismatch)
        self.assertEqual(st2.running_version, "3.1.6")


if __name__ == "__main__":
    unittest.main()
