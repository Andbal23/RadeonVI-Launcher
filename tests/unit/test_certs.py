# SPDX-License-Identifier: GPL-3.0-or-later
# Adapted from freaky-larp's test_system_certificates.py
# (https://gitlab.com/freaky-larp-group/freaky-larp @ 1d40a7e), GPL-3.0.
import os
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from radeonvi_launcher import hostenv
from radeonvi_launcher.core import certs


class CertificateDiscoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.addCleanup(hostenv.forget_launcher_env)

    def test_context_verifies(self) -> None:
        ctx = certs.create_ssl_context({})
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertIs(certs.ssl_context(), certs.ssl_context())

    def test_spec_bundle_list(self) -> None:
        for path in (
            "/etc/ssl/certs/ca-certificates.crt",
            "/etc/pki/tls/certs/ca-bundle.crt",
            "/etc/ssl/ca-bundle.pem",
            "/etc/ssl/cert.pem",
        ):
            self.assertIn(path, certs.CA_BUNDLES)

    def test_first_existing_bundle_wins(self) -> None:
        a, b = self.dir / "a.pem", self.dir / "b.pem"
        b.write_text("x")
        self.assertEqual(certs.system_ca_bundle({}, [str(a), str(b)]), str(b))
        a.write_text("x")
        self.assertEqual(certs.system_ca_bundle({}, [str(a), str(b)]), str(a))
        self.assertIsNone(certs.system_ca_bundle({}, [str(self.dir / "none")]))

    def test_user_configuration_wins(self) -> None:
        b = self.dir / "b.pem"
        b.write_text("x")
        for key in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
            env = {key: "/custom"}
            self.assertIsNone(certs.system_ca_bundle(env, [str(b)]))
            self.assertIsNone(certs.system_ca_directory(env, [str(self.dir)]))
            self.assertIsNone(certs.configure_system_certificates(env))
            self.assertEqual(env, {key: "/custom"})

    def test_create_context_uses_bundle(self) -> None:
        b = self.dir / "b.pem"
        b.write_text("x")
        with patch.object(certs, "CA_BUNDLES", (str(b),)), patch.object(certs.ssl, "create_default_context") as create:
            certs.create_ssl_context({})
            create.assert_called_once_with(cafile=str(b))

    def test_hashed_directory_fallback(self) -> None:
        (self.dir / "a1b2c3d4.0").write_text("x")
        with patch.object(certs, "CA_BUNDLES", ()), patch.object(certs, "CA_DIRECTORIES", (str(self.dir),)):
            with patch.object(certs.ssl, "create_default_context") as create:
                certs.create_ssl_context({})
                create.assert_called_once_with(capath=str(self.dir))
            env: dict[str, str] = {}
            self.assertEqual(certs.configure_system_certificates(env), "SSL_CERT_DIR")
            self.assertEqual(env["SSL_CERT_DIR"], str(self.dir))

    def test_nothing_found_uses_defaults(self) -> None:
        with patch.object(certs, "CA_BUNDLES", ()), patch.object(certs, "CA_DIRECTORIES", ()):
            with patch.object(certs.ssl, "create_default_context") as create:
                certs.create_ssl_context({})
                create.assert_called_once_with()
            env: dict[str, str] = {}
            self.assertIsNone(certs.configure_system_certificates(env))
            self.assertEqual(env, {})

    def test_exported_key_is_hidden_from_children(self) -> None:
        b = self.dir / "b.pem"
        b.write_text("x")
        env: dict[str, str] = {}
        with patch.object(certs, "CA_BUNDLES", (str(b),)):
            self.assertEqual(certs.configure_system_certificates(env), "SSL_CERT_FILE")
        self.assertEqual(env["SSL_CERT_FILE"], str(b))
        child = hostenv.child_env(base={**env, "PATH": "/usr/bin"}, frozen=False)
        self.assertNotIn("SSL_CERT_FILE", child)
        self.assertEqual(child["PATH"], "/usr/bin")

    def test_real_host(self) -> None:
        # On any Linux test host one of the known bundles should exist.
        if not any(os.path.isfile(p) for p in certs.CA_BUNDLES):
            self.skipTest("no distro CA bundle on this host")
        self.assertIsNotNone(certs.system_ca_bundle({}))


if __name__ == "__main__":
    unittest.main()
