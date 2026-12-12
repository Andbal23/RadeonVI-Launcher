# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Adapted from freaky-larp (https://gitlab.com/freaky-larp-group/freaky-larp
# @ 1d40a7e, linux/launcher/system_certificates.py), GPL-3.0.
# See THIRD_PARTY_NOTICES.md.
"""Host CA bundle discovery for HTTPS (spec section 9).

The frozen build carries its own OpenSSL from the build container. Its
compiled-in trust store path may not exist on the user's distro, so every
HTTPS request uses an :class:`ssl.SSLContext` built from the host's
distro-managed bundle. An explicit ``SSL_CERT_FILE``/``SSL_CERT_DIR`` set by
the user always wins.

When :func:`configure_system_certificates` exports ``SSL_CERT_*`` into the
launcher's own environment it registers the keys with
:func:`hostenv.note_launcher_env`, so child processes see the host values.

No Qt imports.
"""

from __future__ import annotations

import os
import re
import ssl
import threading
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path

from radeonvi_launcher import hostenv

#: Distro-managed bundles, best first.
CA_BUNDLES: tuple[str, ...] = (
    "/etc/ssl/certs/ca-certificates.crt",  # Debian/Ubuntu, Arch, Gentoo, NixOS
    "/etc/pki/tls/certs/ca-bundle.crt",  # Fedora/RHEL
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",  # Fedora/RHEL (extracted)
    "/etc/ssl/ca-bundle.pem",  # openSUSE
    "/etc/ssl/cert.pem",  # Arch, Alpine, macOS-style
    "/etc/pki/tls/cert.pem",  # RHEL
)
#: OpenSSL hashed certificate directories (``c_rehash`` layout).
CA_DIRECTORIES: tuple[str, ...] = ("/etc/ssl/certs", "/etc/pki/tls/certs")
_HASHED_CERT = re.compile(r"^[0-9a-fA-F]{8}\.[0-9]+$")
_USER_KEYS = ("SSL_CERT_FILE", "SSL_CERT_DIR")

_lock = threading.Lock()
_cached: ssl.SSLContext | None = None


def _user_configured(env: Mapping[str, str]) -> bool:
    return any(env.get(k) for k in _USER_KEYS)


def system_ca_bundle(
    env: Mapping[str, str] | None = None, candidates: Sequence[str] | None = None
) -> str | None:
    """First existing distro bundle, or None when the user configured OpenSSL."""
    env = os.environ if env is None else env
    if _user_configured(env):
        return None
    for name in CA_BUNDLES if candidates is None else candidates:
        try:
            if Path(name).is_file() and os.access(name, os.R_OK):
                return name
        except OSError:
            continue
    return None


def system_ca_directory(
    env: Mapping[str, str] | None = None, candidates: Sequence[str] | None = None
) -> str | None:
    """First hashed certificate directory, or None."""
    env = os.environ if env is None else env
    if _user_configured(env):
        return None
    for name in CA_DIRECTORIES if candidates is None else candidates:
        try:
            if any(_HASHED_CERT.fullmatch(entry.name) for entry in Path(name).iterdir()):
                return name
        except OSError:
            continue
    return None


def create_ssl_context(env: Mapping[str, str] | None = None) -> ssl.SSLContext:
    """New verifying context (CERT_REQUIRED + hostname check) for the host trust store."""
    bundle = system_ca_bundle(env)
    if bundle:
        return ssl.create_default_context(cafile=bundle)
    directory = system_ca_directory(env)
    if directory:
        return ssl.create_default_context(capath=directory)
    # User-configured SSL_CERT_* or nothing found: OpenSSL defaults.
    return ssl.create_default_context()


def ssl_context(refresh: bool = False) -> ssl.SSLContext:
    """Process-wide cached context used by :mod:`core.download` and :mod:`core.github`."""
    global _cached
    with _lock:
        if _cached is None or refresh:
            _cached = create_ssl_context()
        return _cached


def configure_system_certificates(env: MutableMapping[str, str] | None = None) -> str | None:
    """Export the host bundle as ``SSL_CERT_FILE``/``SSL_CERT_DIR`` for in-process users.

    Only needed for libraries that do not take an explicit context. Returns
    the exported key, or None when nothing was set. The key is registered
    with :func:`hostenv.note_launcher_env` so children do not inherit it.
    """
    target = os.environ if env is None else env
    bundle = system_ca_bundle(target)
    if bundle:
        target["SSL_CERT_FILE"] = bundle
        hostenv.note_launcher_env("SSL_CERT_FILE")
        return "SSL_CERT_FILE"
    directory = system_ca_directory(target)
    if directory:
        target["SSL_CERT_DIR"] = directory
        hostenv.note_launcher_env("SSL_CERT_DIR")
        return "SSL_CERT_DIR"
    return None


__all__ = [
    "CA_BUNDLES",
    "CA_DIRECTORIES",
    "configure_system_certificates",
    "create_ssl_context",
    "ssl_context",
    "system_ca_bundle",
    "system_ca_directory",
]
