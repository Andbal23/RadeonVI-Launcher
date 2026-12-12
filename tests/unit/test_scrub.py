"""core.scrub: privacy scrubber for logs, reports and lab exports."""

import unittest

from radeonvi_launcher.core.scrub import Scrubber, redact_env_value, strip_ansi

SC = Scrubber(home="/home/tester1", user="tester1", host="rig-77", private_paths={"/data/Games/MyGame": "[GAME_DIR]"})


class ScrubTest(unittest.TestCase):
    def test_home_becomes_tilde(self) -> None:
        self.assertEqual(SC.text("log at /home/tester1/.cache/x.log"), "log at ~/.cache/x.log")
        self.assertEqual(SC.text("/home/tester1"), "~")
        # a different user's home that merely starts with the same name
        self.assertEqual(SC.text("/home/tester12/x"), "/home/[USER]/x")

    def test_other_homes_mounts_and_wine_paths(self) -> None:
        text = SC.text(r"/home/alice/a /mnt/games/Some Folder Z:\home\tester1\x Z:\mnt\disk\g.exe C:\users\bob\AppData")
        self.assertNotIn("alice", text)
        self.assertNotIn("games", text)
        self.assertNotIn("bob", text)
        self.assertIn(r"Z:\~\x", text)
        self.assertIn(r"Z:\[MOUNT]", text)
        self.assertIn(r"C:\users\[USER]", text)
        # Wine's generic profile is not personal
        self.assertIn(r"C:\users\steamuser", SC.text(r"C:\users\steamuser\Documents"))

    def test_private_paths_unix_and_wine(self) -> None:
        text = SC.text(r"GAME_DIR=/data/Games/MyGame exe Z:\data\Games\MyGame\game.exe")
        self.assertNotIn("MyGame", text)
        self.assertIn("[GAME_DIR]", text)

    def test_identity_email_ip_mac_tokens(self) -> None:
        text = SC.text(
            "user tester1 on rig-77 mail me@example.org ip 192.168.1.20 10.0.0.5 mac aa:bb:cc:dd:ee:ff "
            "ghp_abcdefghijklmnopqrstuvwxyz0123 Authorization: Bearer abc.def https://u:pw@example.org/x?token=zzz"
        )
        for secret in ("tester1", "rig-77", "me@example.org", "192.168.1.20", "10.0.0.5", "aa:bb:cc", "ghp_", "abc.def", "u:pw", "zzz"):
            self.assertNotIn(secret, text)
        for token in ("[USER]", "[HOST]", "[EMAIL]", "[IP]", "[MAC]", "[TOKEN]"):
            self.assertIn(token, text)

    def test_versions_survive(self) -> None:
        text = "Mesa 26.0.1 vkd3d-proton 2.14.1-12-gabcdef0 kernel 7.3.7-zen1-1-zen FSR 3.1.6.0 v1.0.2.1 build 1.2.3.4 127.0.0.1 10.0.19041.1"
        out = SC.text(text)
        for keep in ("26.0.1", "2.14.1-12-gabcdef0", "7.3.7-zen1-1-zen", "3.1.6.0", "1.0.2.1", "1.2.3.4", "127.0.0.1", "10.0.19041.1"):
            self.assertIn(keep, out)

    def test_generic_names_are_not_words_to_scrub(self) -> None:
        sc = Scrubber(home="/home/user", user="user", host="localhost")
        self.assertEqual(sc.text("the user ran it on localhost"), "the user ran it on localhost")

    def test_ansi_stripped_and_obj_scrub(self) -> None:
        self.assertEqual(strip_ansi("\x1b[31mred\x1b[0m"), "red")
        obj = SC.obj({"log": "/home/tester1/a", "n": 3, "list": ["rig-77", 1.5], "nested": {"k": "me@example.org"}})
        self.assertEqual(obj, {"log": "~/a", "n": 3, "list": ["[HOST]", 1.5], "nested": {"k": "[EMAIL]"}})

    def test_redact_env_value(self) -> None:
        self.assertEqual(redact_env_value("LABS_UPLOAD_URL", "https://x/y?k=1", SC), "[REDACTED]")
        self.assertEqual(redact_env_value("GITHUB_TOKEN", "abc", SC), "[REDACTED]")
        self.assertEqual(redact_env_value("GAME_DIR", "/home/tester1/g", SC), "~/g")

    def test_for_host_uses_env(self) -> None:
        sc = Scrubber.for_host(home="/home/someone", env={"USER": "someone"})
        self.assertEqual(sc.text("/home/someone/x someone"), "~/x [USER]")


if __name__ == "__main__":
    unittest.main()
