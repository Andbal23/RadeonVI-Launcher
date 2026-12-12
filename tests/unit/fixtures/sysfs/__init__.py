"""Builders for fake ``/sys`` and host-root trees (owner A).

Trees are generated under a temp dir instead of being committed, because a
realistic sysfs tree is hundreds of tiny files. Values mirror what amdgpu
exposes (vendor/device/uevent/mem_info_*/resource) and cpufreq.
"""

from __future__ import annotations

import os
from pathlib import Path

GIB = 1024**3
MIB = 1024**2


def _w(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def add_gpu(
    sysfs: Path,
    card: int,
    *,
    vendor: int = 0x1002,
    device: int = 0x73BF,
    slot: str = "0000:03:00.0",
    driver: str = "amdgpu",
    vram: int | None = 16 * GIB,
    visible: int | None = None,
    bar0: int | None = None,
    render: int | None = 128,
    connectors: tuple[str, ...] = ("DP-1",),
) -> Path:
    """One ``class/drm/cardN`` with its ``device`` folder (a plain dir, not a symlink)."""
    dev = sysfs / "class" / "drm" / f"card{card}" / "device"
    _w(dev / "vendor", f"0x{vendor:04x}\n")
    _w(dev / "device", f"0x{device:04x}\n")
    _w(
        dev / "uevent",
        f"DRIVER={driver}\nPCI_CLASS=30000\nPCI_ID={vendor:04X}:{device:04X}\nPCI_SLOT_NAME={slot}\n",
    )
    if vram is not None:
        _w(dev / "mem_info_vram_total", f"{vram}\n")
    if visible is not None:
        _w(dev / "mem_info_vis_vram_total", f"{visible}\n")
    if bar0 is not None:
        start = 0x7800000000
        lines = [f"0x{start:016x} 0x{start + bar0 - 1:016x} 0x000000000014220c"]
        lines += ["0x0000000000000000 0x0000000000000000 0x0000000000000000"] * 5
        _w(dev / "resource", "\n".join(lines) + "\n")
    if render is not None:
        (dev / "drm" / f"renderD{render}").mkdir(parents=True, exist_ok=True)
        (dev / "drm" / f"card{card}").mkdir(parents=True, exist_ok=True)
    for conn in connectors:
        (sysfs / "class" / "drm" / f"card{card}-{conn}").mkdir(parents=True, exist_ok=True)
    return dev


def add_cpufreq(
    sysfs: Path, *, governor: str = "schedutil", epp: str | None = None, driver: str = "acpi-cpufreq"
) -> None:
    base = sysfs / "devices" / "system" / "cpu" / "cpu0" / "cpufreq"
    _w(base / "scaling_governor", governor + "\n")
    _w(base / "scaling_driver", driver + "\n")
    if epp is not None:
        _w(base / "energy_performance_preference", epp + "\n")


def add_proc(
    root: Path,
    *,
    model: str = "AMD Ryzen 7 5700X 8-Core Processor",
    threads: int = 16,
    ram_kb: int = 32 * 1024 * 1024,
    kernel: str = "6.18.2-arch1-1",
) -> None:
    cpuinfo = "".join(f"processor\t: {i}\nmodel name\t: {model}\n\n" for i in range(threads))
    _w(root / "proc" / "cpuinfo", cpuinfo)
    _w(root / "proc" / "meminfo", f"MemTotal:       {ram_kb} kB\nMemFree:        1234 kB\n")
    _w(root / "proc" / "sys" / "kernel" / "osrelease", kernel + "\n")


def add_ntsync(root: Path, *, rw: bool = True) -> Path:
    """A regular file standing in for ``/dev/ntsync`` (os.access works the same)."""
    dev = root / "dev" / "ntsync"
    _w(dev, "")
    os.chmod(dev, 0o666 if rw else 0o000)
    return dev


def add_exe(root: Path, name: str, directory: str = "/usr/bin", body: str = "#!/bin/sh\nexit 0\n") -> Path:
    p = root / directory.lstrip("/") / name
    _w(p, body)
    os.chmod(p, 0o755)
    return p


def add_file(root: Path, path: str, text: str = "") -> Path:
    p = root / path.lstrip("/")
    _w(p, text)
    return p


def add_os_release(root: Path, ident: str = "arch", like: str = "") -> None:
    text = f'ID={ident}\nNAME="Test Linux"\n'
    if like:
        text += f'ID_LIKE="{like}"\n'
    _w(root / "etc" / "os-release", text)


def add_group(root: Path, name: str, gid: int, members: tuple[str, ...] = ()) -> None:
    p = root / "etc" / "group"
    old = p.read_text(encoding="utf-8") if p.exists() else "root:x:0:\n"
    _w(p, old + f"{name}:x:{gid}:{','.join(members)}\n")


def rdna2_world(sysfs: Path, root: Path, *, rebar: bool = True) -> None:
    """RX 6800 XT-like host: 16 GiB VRAM, ReBAR on/off, amd-pstate-epp powersave."""
    add_gpu(
        sysfs,
        1,
        device=0x73BF,
        vram=16 * GIB,
        visible=16 * GIB if rebar else 256 * MIB,
        bar0=16 * GIB if rebar else 256 * MIB,
    )
    add_cpufreq(sysfs, governor="powersave", epp="balance_performance", driver="amd-pstate-epp")
    add_proc(root)
