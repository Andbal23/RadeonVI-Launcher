# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Host hardware probe: GPU, VRAM, ReBAR, Mesa/Vulkan, CPU, RAM, kernel, session.

Everything reads from injectable roots so the unit tests run against fake
trees: ``sysfs`` (default ``/sys``) for DRM/PCI/cpufreq, ``root`` (default
``/``) for ``/proc``, ``/dev`` and ``/usr/share``, ``env`` for the session and
``run`` (a :class:`~radeonvi_launcher.core.types.CommandRunner`) for
``vulkaninfo``.

The GPU architecture table is adapted from freaky-larp ``detect_gpu_arch``
(https://gitlab.com/freaky-larp-group/freaky-larp@1d40a7e, GPL-3.0) and
extended with RDNA1, Navi 24 and more APU ids.

No Qt imports.
"""

from __future__ import annotations

import os
import platform
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from radeonvi_launcher.core.types import (
    AMD_VENDOR_ID,
    CommandRunner,
    GpuInfo,
    HardwareInfo,
)

GIB = 1024**3
MIB = 1024**2
#: A BAR (or CPU-visible VRAM window) this small means ReBAR is off.
SMALL_BAR_BYTES = 256 * MIB
#: Spec 4.2: BAR0 >= VRAM, or >= 2 GiB, counts as ReBAR on.
REBAR_MIN_BYTES = 2 * GIB
VULKANINFO_TIMEOUT = 5.0

INTEL_VENDOR_ID = 0x8086
NVIDIA_VENDOR_ID = 0x10DE

# ------------------------------------------------------------ arch table
_AMD_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x7310, 0x731F, "RDNA1"),  # Navi 10
    (0x7340, 0x734F, "RDNA1"),  # Navi 14
    (0x7360, 0x736F, "RDNA1"),  # Navi 12
    (0x73A0, 0x73FF, "RDNA2"),  # Navi 21/22/23
    (0x7420, 0x743F, "RDNA2"),  # Navi 24
    (0x7440, 0x74AF, "RDNA3"),  # Navi 31/32/33
    (0x7550, 0x759F, "RDNA4"),  # Navi 48/44
)
#: Integrated (APU) device ids with their architecture ("unknown" = GCN/Vega).
AMD_APUS: Mapping[int, str] = {
    0x163F: "RDNA2",  # Van Gogh (Steam Deck)
    0x1435: "RDNA2",  # Sephiroth (Steam Deck OLED)
    0x164D: "RDNA2",  # Rembrandt
    0x1681: "RDNA2",  # Rembrandt-R
    0x164E: "RDNA2",  # Raphael
    0x1506: "RDNA2",  # Mendocino
    0x15BF: "RDNA3",  # Phoenix
    0x15C8: "RDNA3",  # Phoenix 2
    0x1900: "RDNA3",  # Hawk Point
    0x1901: "RDNA3",  # Hawk Point 2
    0x150E: "RDNA3",  # Strix Point (RDNA 3.5)
    0x1586: "RDNA3",  # Strix Halo (RDNA 3.5)
    0x1114: "RDNA3",  # Krackan Point (RDNA 3.5)
    0x15D8: "unknown",  # Picasso (Vega)
    0x15DD: "unknown",  # Raven (Vega)
    0x1636: "unknown",  # Renoir (Vega)
    0x1638: "unknown",  # Cezanne (Vega)
    0x164C: "unknown",  # Lucienne (Vega)
}
SUPPORTED_ARCHES: frozenset[str] = frozenset({"RDNA2", "RDNA3", "RDNA4"})


def gpu_arch(vendor_id: int, device_id: int) -> str:
    """``RDNA1``..``RDNA4`` for AMD ids, else ``unknown``."""
    if vendor_id != AMD_VENDOR_ID:
        return "unknown"
    if device_id in AMD_APUS:
        return AMD_APUS[device_id]
    for lo, hi, arch in _AMD_RANGES:
        if lo <= device_id <= hi:
            return arch
    return "unknown"


def is_amd_apu(vendor_id: int, device_id: int) -> bool:
    return vendor_id == AMD_VENDOR_ID and device_id in AMD_APUS


# ------------------------------------------------------------ file helpers
def _read(path: Path, limit: int = 1 << 20) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return None


def _read_int(path: Path, base: int = 10) -> int | None:
    text = _read(path, 256)
    if text is None:
        return None
    text = text.strip()
    try:
        return int(text, 0 if text.lower().startswith("0x") else base)
    except ValueError:
        return None


def _host(root: Path, path: str) -> Path:
    p = Path(path)
    return p if root == Path("/") else root / p.relative_to("/")


# ------------------------------------------------------------ vulkaninfo
@dataclass(frozen=True)
class VulkanDevice:
    """One ``GPUn:`` block of ``vulkaninfo --summary``."""

    index: int
    api_version: str = ""
    driver_version: str = ""
    vendor_id: int = 0
    device_id: int = 0
    device_type: str = ""  # PHYSICAL_DEVICE_TYPE_DISCRETE_GPU, ...
    name: str = ""
    driver_id: str = ""  # DRIVER_ID_MESA_RADV
    driver_name: str = ""  # radv
    driver_info: str = ""  # "Mesa 26.0.1-arch1.1"

    @property
    def is_radv(self) -> bool:
        return self.driver_name.lower() == "radv" or self.driver_id == "DRIVER_ID_MESA_RADV"

    @property
    def is_cpu(self) -> bool:
        return self.device_type.endswith("_CPU")

    @property
    def mesa_version(self) -> str:
        return mesa_version_from(self.driver_info)


_MESA_RE = re.compile(r"Mesa\s+(\d+\.\d+(?:\.\d+)?)")


def mesa_version_from(text: str) -> str:
    """``"Mesa 26.0.1-arch1.1 (LLVM 20)"`` -> ``"26.0.1"``; ``""`` when absent."""
    m = _MESA_RE.search(text or "")
    return m.group(1) if m else ""


def _int_any(text: str) -> int:
    text = text.strip()
    try:
        return int(text, 16 if text.lower().startswith("0x") else 10)
    except ValueError:
        return 0


def parse_vulkaninfo_summary(text: str) -> tuple[VulkanDevice, ...]:
    """Parse the ``Devices:`` section of ``vulkaninfo --summary``."""
    devices: list[VulkanDevice] = []
    current: dict[str, str] | None = None
    index = -1

    def flush() -> None:
        if current is None:
            return
        devices.append(
            VulkanDevice(
                index=index,
                api_version=current.get("apiVersion", ""),
                driver_version=current.get("driverVersion", ""),
                vendor_id=_int_any(current.get("vendorID", "0")),
                device_id=_int_any(current.get("deviceID", "0")),
                device_type=current.get("deviceType", ""),
                name=current.get("deviceName", ""),
                driver_id=current.get("driverID", ""),
                driver_name=current.get("driverName", ""),
                driver_info=current.get("driverInfo", ""),
            )
        )

    for raw in (text or "").splitlines():
        line = raw.rstrip()
        m = re.match(r"^GPU(\d+):\s*$", line)
        if m:
            flush()
            index = int(m.group(1))
            current = {}
            continue
        if current is None:
            continue
        if line and not line[0].isspace():
            # a new top-level section ends the device block
            flush()
            current = None
            continue
        key, sep, value = line.strip().partition("=")
        if sep:
            current[key.strip()] = value.strip()
    flush()
    return tuple(devices)


def parse_vulkaninfo_rebar(text: str) -> Mapping[int, bool]:
    """ReBAR per GPU index from full ``vulkaninfo`` output (memory properties).

    ReBAR is on when a memory type that is both DEVICE_LOCAL and HOST_VISIBLE
    lives on a heap larger than 256 MiB (RADV exposes a separate 256 MiB heap
    for the CPU-visible window when ReBAR is off).
    """
    blocks: list[tuple[int, list[str]]] = [(0, [])]
    for line in (text or "").splitlines():
        m = re.match(r"^GPU(\d+):\s*$", line)
        if m:
            blocks.append((int(m.group(1)), []))
        else:
            blocks[-1][1].append(line)
    out: dict[int, bool] = {}
    for gpu, lines in blocks:
        heaps: dict[int, int] = {}
        types: list[dict[str, Any]] = []
        heap_idx: int | None = None
        for raw in lines:
            s = raw.strip()
            m = re.match(r"memoryHeaps\[(\d+)\]:", s)
            if m:
                heap_idx = int(m.group(1))
                continue
            m = re.match(r"size\s*=\s*(\d+)", s)
            if m and heap_idx is not None and heap_idx not in heaps:
                heaps[heap_idx] = int(m.group(1))
                continue
            if re.match(r"memoryTypes\[(\d+)\]:", s):
                heap_idx = None
                types.append({"heap": -1, "flags": set()})
                continue
            if not types:
                continue
            m = re.match(r"heapIndex\s*=\s*(\d+)", s)
            if m:
                types[-1]["heap"] = int(m.group(1))
            elif s.startswith("MEMORY_PROPERTY_"):
                types[-1]["flags"].add(s)
        if not heaps or not types:
            continue
        out[gpu] = any(
            "MEMORY_PROPERTY_DEVICE_LOCAL_BIT" in t["flags"]
            and "MEMORY_PROPERTY_HOST_VISIBLE_BIT" in t["flags"]
            and heaps.get(t["heap"], 0) > SMALL_BAR_BYTES
            for t in types
        )
    return out


def _clean_device_name(name: str) -> str:
    """``"AMD Radeon RX 6800 XT (RADV NAVI21)"`` -> ``"AMD Radeon RX 6800 XT"``."""
    return re.sub(r"\s*\((?:RADV|AMDVLK|LLVM)[^)]*\)\s*$", "", name).strip()


def run_vulkaninfo(
    run: CommandRunner | None, *, summary: bool = True, timeout: float = VULKANINFO_TIMEOUT
) -> tuple[str, int]:
    """(stdout, returncode). 127 = not installed; -1 = timeout or no runner."""
    if run is None:
        return "", -1
    argv = ["vulkaninfo", "--summary"] if summary else ["vulkaninfo"]
    res = run(argv, timeout=timeout)
    if res.timed_out:
        return res.stdout, -1
    return res.stdout, res.returncode


# ------------------------------------------------------------ PCI names
_PCI_IDS = ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids", "/usr/share/pci.ids")


def pci_name(vendor_id: int, device_id: int, root: Path = Path("/")) -> str:
    """Marketing name from pci.ids (bracketed part preferred), or ``""``."""
    want_vendor = f"{vendor_id:04x}"
    want_device = f"{device_id:04x}"
    for rel in _PCI_IDS:
        path = _host(root, rel)
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            in_vendor = False
            for line in fh:
                if not line or line.startswith("#"):
                    continue
                if not line.startswith("\t"):
                    if in_vendor:
                        break
                    in_vendor = line[:4].lower() == want_vendor
                    continue
                if in_vendor and not line.startswith("\t\t") and line[1:5].lower() == want_device:
                    name = line[5:].strip()
                    m = re.search(r"\[([^\]]+)\]", name)
                    return m.group(1).strip() if m else name
        return ""
    return ""


# ------------------------------------------------------------ GPUs
def _bar_size(resource_text: str | None, index: int = 0) -> int | None:
    if not resource_text:
        return None
    lines = resource_text.splitlines()
    if index >= len(lines):
        return None
    parts = lines[index].split()
    if len(parts) < 2:
        return None
    try:
        start, end = int(parts[0], 16), int(parts[1], 16)
    except ValueError:
        return None
    if start == 0 and end == 0:
        return None
    return end - start + 1


def _largest_bar(resource_text: str | None) -> int | None:
    """Largest 64-bit prefetchable BAR among BAR0..BAR5 (the VRAM aperture)."""
    best: int | None = None
    for i in range(6):
        size = _bar_size(resource_text, i)
        if size and (best is None or size > best):
            best = size
    return best


def rebar_state(vram: int | None, visible: int | None, bar: int | None) -> bool | None:
    """True/False/None (unknown) from VRAM size, CPU-visible VRAM and BAR size."""
    for window in (visible, bar):
        if not window:
            continue
        if vram and window >= vram:
            return True
        if window >= REBAR_MIN_BYTES:
            return True
        if window <= SMALL_BAR_BYTES:
            return False
    return None


def _uevent(dev: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (_read(dev / "uevent") or "").splitlines():
        k, sep, v = line.partition("=")
        if sep:
            out[k.strip()] = v.strip()
    return out


def probe_gpus(sysfs: Path = Path("/sys")) -> tuple[GpuInfo, ...]:
    """GPUs from ``<sysfs>/class/drm/card*/device`` (connectors skipped)."""
    drm = sysfs / "class" / "drm"
    try:
        cards = sorted(
            (p for p in drm.iterdir() if re.fullmatch(r"card\d+", p.name)),
            key=lambda p: int(p.name[4:]),
        )
    except OSError:
        return ()
    gpus: list[GpuInfo] = []
    seen: set[str] = set()
    for card in cards:
        dev = card / "device"
        vendor = _read_int(dev / "vendor", 16)
        device = _read_int(dev / "device", 16)
        if vendor is None or device is None:
            continue
        ev = _uevent(dev)
        slot = ev.get("PCI_SLOT_NAME") or os.path.basename(os.path.realpath(dev))
        if slot in seen:
            continue
        seen.add(slot)
        driver = ev.get("DRIVER", "")
        if not driver:
            try:
                driver = os.path.basename(os.readlink(dev / "driver"))
            except OSError:
                driver = ""
        vram = _read_int(dev / "mem_info_vram_total")
        visible = _read_int(dev / "mem_info_vis_vram_total")
        resource = _read(dev / "resource")
        bar0 = _bar_size(resource, 0)
        bar = _largest_bar(resource)
        render = ""
        try:
            nodes = sorted(p.name for p in (dev / "drm").iterdir() if p.name.startswith("renderD"))
            if nodes:
                render = "/dev/dri/" + nodes[0]
        except OSError:
            pass
        if vendor == AMD_VENDOR_ID:
            discrete = not is_amd_apu(vendor, device) and not (vram is not None and vram < 2 * GIB)
        elif vendor == NVIDIA_VENDOR_ID:
            discrete = True
        elif vendor == INTEL_VENDOR_ID:
            discrete = (device & 0xFF00) in (0x5600, 0xE200)  # Arc Alchemist/Battlemage
        else:
            discrete = False
        gpus.append(
            GpuInfo(
                pci_slot=slot,
                vendor_id=vendor,
                device_id=device,
                arch=gpu_arch(vendor, device),
                driver=driver,
                discrete=discrete,
                vram_bytes=vram,
                bar0_bytes=bar0,
                rebar=rebar_state(vram, visible, bar) if vendor == AMD_VENDOR_ID else None,
                render_node=render,
            )
        )
    return tuple(gpus)


def primary_gpu_index(gpus: Sequence[GpuInfo]) -> int | None:
    """The GPU the game will use: discrete AMD with the most VRAM, then any AMD."""
    if not gpus:
        return None

    def score(i: int) -> tuple[int, int, int, int]:
        g = gpus[i]
        return (
            1 if g.is_amd else 0,
            1 if g.discrete else 0,
            1 if g.arch in SUPPORTED_ARCHES else 0,
            g.vram_bytes or 0,
        )

    return max(range(len(gpus)), key=score)


# ------------------------------------------------------------ CPU / RAM
def read_cpu(sysfs: Path = Path("/sys"), root: Path = Path("/")) -> dict[str, Any]:
    cpuinfo = _read(_host(root, "/proc/cpuinfo"), 4 << 20) or ""
    model = ""
    threads = 0
    for line in cpuinfo.splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key = key.strip()
        if key == "model name" and not model:
            model = re.sub(r"\s+", " ", value.strip())
        elif key == "processor":
            threads += 1
    if not threads and root == Path("/"):
        threads = os.cpu_count() or 0
    cpufreq = sysfs / "devices" / "system" / "cpu" / "cpu0" / "cpufreq"
    return {
        "cpu_model": model,
        "cpu_threads": threads,
        "governor": (_read(cpufreq / "scaling_governor", 128) or "").strip(),
        "epp": (_read(cpufreq / "energy_performance_preference", 128) or "").strip(),
        "scaling_driver": (_read(cpufreq / "scaling_driver", 128) or "").strip(),
    }


def read_ram_bytes(root: Path = Path("/")) -> int:
    for line in (_read(_host(root, "/proc/meminfo")) or "").splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            try:
                return int(parts[1]) * 1024
            except (IndexError, ValueError):
                return 0
    return 0


def read_kernel(root: Path = Path("/")) -> str:
    text = _read(_host(root, "/proc/sys/kernel/osrelease"), 256)
    if text and text.strip():
        return text.strip()
    return platform.release() if root == Path("/") else ""


def ntsync_state(root: Path = Path("/")) -> tuple[bool, bool]:
    """(present, read+write for this user) for ``/dev/ntsync``."""
    dev = _host(root, "/dev/ntsync")
    present = os.path.exists(dev)
    rw = present and os.access(dev, os.R_OK | os.W_OK)
    return present, rw


# ------------------------------------------------------------ probe
def probe(
    *,
    sysfs: Path = Path("/sys"),
    root: Path = Path("/"),
    env: Mapping[str, str] | None = None,
    run: CommandRunner | None = None,
    vulkaninfo_text: str | None = None,
) -> HardwareInfo:
    """Full host snapshot. ``vulkaninfo_text`` skips running ``vulkaninfo``."""
    env = os.environ if env is None else env
    gpus = list(probe_gpus(sysfs))
    if vulkaninfo_text is None:
        vulkaninfo_text, _rc = run_vulkaninfo(run)
    vk = parse_vulkaninfo_summary(vulkaninfo_text)
    primary = primary_gpu_index(gpus)

    # Names and device types from vulkaninfo; pci.ids as the fallback.
    for i, g in enumerate(gpus):
        match = next(
            (d for d in vk if d.vendor_id == g.vendor_id and d.device_id == g.device_id and not d.is_cpu),
            None,
        )
        name = _clean_device_name(match.name) if match else ""
        if not name:
            name = pci_name(g.vendor_id, g.device_id, root)
        if not name:
            name = f"GPU {g.pci_id}"
        discrete = g.discrete
        if match and match.device_type.endswith("INTEGRATED_GPU"):
            discrete = False
        elif match and match.device_type.endswith("DISCRETE_GPU"):
            discrete = True
        gpus[i] = replace(g, name=name, discrete=discrete)
    if gpus:
        primary = primary_gpu_index(gpus)

    # Vulkan info of the primary GPU (or the first non-CPU device).
    vk_primary: VulkanDevice | None = None
    if primary is not None:
        g = gpus[primary]
        vk_primary = next(
            (d for d in vk if d.vendor_id == g.vendor_id and d.device_id == g.device_id), None
        )
    if vk_primary is None:
        vk_primary = next((d for d in vk if not d.is_cpu), None)

    cpu = read_cpu(sysfs, root)
    present, rw = ntsync_state(root)
    return HardwareInfo(
        gpus=tuple(gpus),
        primary_index=primary,
        cpu_model=cpu["cpu_model"],
        cpu_threads=cpu["cpu_threads"],
        governor=cpu["governor"],
        epp=cpu["epp"],
        scaling_driver=cpu["scaling_driver"],
        ram_bytes=read_ram_bytes(root),
        kernel=read_kernel(root),
        mesa_version=vk_primary.mesa_version if vk_primary else "",
        vulkan_driver=vk_primary.driver_name if vk_primary else "",
        vulkan_api=vk_primary.api_version if vk_primary else "",
        session_type=env.get("XDG_SESSION_TYPE", "").lower(),
        desktop=env.get("XDG_CURRENT_DESKTOP", ""),
        ntsync_present=present,
        ntsync_rw=rw,
    )


def hardware_signature(hw: HardwareInfo) -> str:
    """Stable id for recommendation declines: sha1(pci id, VRAM, kernel major)."""
    import hashlib

    gpu = hw.gpu
    pci = gpu.pci_id if gpu else "none"
    vram = str(gpu.vram_bytes or 0) if gpu else "0"
    major = str(hw.kernel_version[0]) if hw.kernel_version else "0"
    return hashlib.sha1(f"{pci}|{vram}|{major}".encode()).hexdigest()


def format_bytes(n: int | None) -> str:
    """``17163091968`` -> ``"16 GB"`` (binary units, rounded, for status lines)."""
    if not n:
        return "?"
    gib = n / GIB
    if gib >= 1:
        return f"{gib:.0f} GB" if gib >= 10 or abs(gib - round(gib)) < 0.05 else f"{gib:.1f} GB"
    return f"{n / MIB:.0f} MB"


def summary_line(hw: HardwareInfo) -> str:
    """Short status bar text, e.g. ``"AMD Radeon RX 6800 XT · 16 GB · ReBAR on · Mesa 26.0.1"``."""
    parts: list[str] = []
    gpu = hw.gpu
    if gpu:
        parts.append(gpu.name or gpu.pci_id)
        if gpu.vram_bytes:
            parts.append(format_bytes(gpu.vram_bytes))
        if gpu.rebar is not None:
            parts.append("ReBAR on" if gpu.rebar else "ReBAR off")
    if hw.mesa_version:
        parts.append(f"Mesa {hw.mesa_version}")
    return " · ".join(parts)


# ------------------------------------------------------------ --detect & tiers
@dataclass(frozen=True)
class DetectInfo:
    """Parsed ``scripts/run-linux.sh --detect`` one-line summary (plan §4)."""

    tier: str = ""  # t1 | t2 | t3
    arch: str = ""  # rdna2 | rdna3 | rdna3.5 | rdna4
    gc: str = ""  # e.g. 10.3.0
    discrete: bool | None = None
    vram_mib: int | None = None
    rebar: bool | None = None
    ram_mib: int | None = None
    mesa: str = ""
    os_id: str = ""
    pci: str = ""
    did: str = ""
    flatpak: bool | None = None
    gamescope: bool | None = None
    fsr4: str = ""
    provider: str = ""
    card_budget_mib: int | None = None
    res: str = ""
    raw_line: str = ""


_DETECT_LINE_RE = re.compile(r"^Tier:\s+(t[123])\s+(\S+)(.*)$", re.IGNORECASE)
_DETECT_KV_RE = re.compile(r"^tier=(t[123])\b(.*)$", re.IGNORECASE)


def _flag01(val: str | None) -> bool | None:
    if val == "1":
        return True
    if val == "0":
        return False
    return None


def _opt_int(val: str | None) -> int | None:
    return int(val) if val and val.isdigit() else None


def parse_detect_line(text: str) -> DetectInfo | None:
    """Parse ``scripts/run-linux.sh --detect`` key=value output or legacy ``Tier: ...``."""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        kv: dict[str, str] = {}
        flags: set[str] = set()
        tier = ""
        arch = ""

        m_kv = _DETECT_KV_RE.match(line)
        if m_kv:
            tier = m_kv.group(1).lower()
            tokens = line.split()
        else:
            m_leg = _DETECT_LINE_RE.match(line)
            if not m_leg:
                continue
            tier = m_leg.group(1).lower()
            arch = m_leg.group(2).lower()
            tokens = m_leg.group(3).split()

        for tok in tokens:
            if "=" in tok:
                k, v = tok.split("=", 1)
                kv[k.lower()] = v
            else:
                flags.add(tok.lower())

        if not arch:
            arch = kv.get("gen", "").lower()

        discrete: bool | None = None
        if kv.get("apu") in ("0", "1"):
            discrete = kv["apu"] == "0"
        elif "dgpu" in flags:
            discrete = True
        elif "apu" in flags or "igpu" in flags:
            discrete = False

        return DetectInfo(
            tier=tier,
            arch=arch,
            gc=kv.get("gc", ""),
            discrete=discrete,
            vram_mib=_opt_int(kv.get("vram_mb") or kv.get("vram")),
            rebar=_flag01(kv.get("rebar")),
            ram_mib=_opt_int(kv.get("ram_mb") or kv.get("ram")),
            mesa=kv.get("mesa", ""),
            os_id=kv.get("os", ""),
            pci=kv.get("pci", ""),
            did=kv.get("did", ""),
            flatpak=_flag01(kv.get("flatpak")),
            gamescope=_flag01(kv.get("gamescope")),
            fsr4=kv.get("fsr4", ""),
            provider=kv.get("provider", ""),
            card_budget_mib=_opt_int(kv.get("card_budget_mb")),
            res=kv.get("res", ""),
            raw_line=line,
        )
    return None


def run_detect(
    run: CommandRunner | None,
    script: Path | str,
    *,
    env: Mapping[str, str] | None = None,
    timeout: float = 5.0,
) -> DetectInfo | None:
    """Run ``bash <script> --detect`` and parse its one-line tier summary."""
    if run is None:
        return None
    res = run(["bash", str(script), "--detect"], timeout=timeout, env=env)
    if not res.ok:
        return None
    return parse_detect_line(res.stdout)


def detect_os(root: Path = Path("/")) -> tuple[str, bool, bool]:
    """Return ``(os_id, is_steamos, is_bazzite)`` from ``/etc/os-release``."""
    text = ""
    for rel in ("/etc/os-release", "/usr/lib/os-release"):
        p = _host(root, rel)
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            break
        except OSError:
            continue
    fields: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            fields[k.strip()] = v.strip().strip('"').strip("'").lower()
    os_id = fields.get("ID", "")
    variant = fields.get("VARIANT_ID", "")
    like = fields.get("ID_LIKE", "").split()
    tokens = {os_id, variant, *like}
    is_steamos = bool(tokens & {"steamos", "holo"})
    is_bazzite = "bazzite" in tokens or "bazzite" in fields.get("NAME", "").lower()
    return os_id, is_steamos, is_bazzite


def hardware_tier(hw: HardwareInfo, *, detect: DetectInfo | None = None) -> str:
    """Hardware tier ``t1`` / ``t2`` / ``t3`` matching ``quality-fsr4-plan`` §4."""
    if detect is not None and detect.tier in ("t1", "t2", "t3"):
        return detect.tier
    gpu = hw.gpu
    if gpu is not None and not gpu.discrete:
        return "t3"
    vram = gpu.vram_bytes if gpu else None
    if vram is not None and vram >= 15360 * MIB and hw.ram_bytes >= 24 * GIB:
        return "t1"
    return "t2"


# ------------------------------------------------------------ service
class HardwareProbe:
    """:class:`~radeonvi_launcher.core.services.HardwareService` implementation.

    ``probe()`` caches the snapshot; ``refresh=True`` re-reads everything.
    Thread-safe; ``vulkaninfo`` runs at most once per refresh.
    """

    def __init__(
        self,
        *,
        run: CommandRunner | None = None,
        sysfs: Path = Path("/sys"),
        root: Path = Path("/"),
        env: Mapping[str, str] | Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        self._run = run
        self._sysfs = Path(sysfs)
        self._root = Path(root)
        self._env = env
        self._lock = threading.Lock()
        self._info: HardwareInfo | None = None
        self._vk_full: str | None = None

    def _environ(self) -> Mapping[str, str]:
        if self._env is None:
            return os.environ
        if callable(self._env):
            return self._env()
        return self._env

    def probe(self, refresh: bool = False) -> HardwareInfo:
        with self._lock:
            if self._info is None or refresh:
                self._info = probe(
                    sysfs=self._sysfs, root=self._root, env=self._environ(), run=self._run
                )
                self._vk_full = None
            return self._info

    def vulkan_rebar(self) -> bool | None:
        """Fallback ReBAR answer from full ``vulkaninfo`` (slow; cached)."""
        info = self.probe()
        with self._lock:
            if self._vk_full is None:
                text, rc = run_vulkaninfo(self._run, summary=False)
                self._vk_full = text if rc == 0 else ""
            per_gpu = parse_vulkaninfo_rebar(self._vk_full)
        if not per_gpu:
            return None
        if info.primary_index is not None and info.primary_index in per_gpu:
            return per_gpu[info.primary_index]
        return next(iter(per_gpu.values()))


def create_service(services: Any) -> HardwareProbe:
    return HardwareProbe(run=getattr(services, "run", None))


__all__ = [
    "AMD_APUS",
    "SUPPORTED_ARCHES",
    "DetectInfo",
    "HardwareProbe",
    "VulkanDevice",
    "create_service",
    "detect_os",
    "format_bytes",
    "gpu_arch",
    "hardware_signature",
    "hardware_tier",
    "is_amd_apu",
    "mesa_version_from",
    "ntsync_state",
    "parse_detect_line",
    "parse_vulkaninfo_rebar",
    "parse_vulkaninfo_summary",
    "pci_name",
    "primary_gpu_index",
    "probe",
    "probe_gpus",
    "read_cpu",
    "read_kernel",
    "read_ram_bytes",
    "rebar_state",
    "run_detect",
    "run_vulkaninfo",
    "summary_line",
]
