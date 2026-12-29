"""Default memory cap of a run: a share of this machine's RAM, or TOPOP_MEMORY_CAP_GB."""

from __future__ import annotations

import ctypes
import os

FALLBACK_CAP = 6_000_000_000  # RAM unknown (problem.RunParams' default)
RAM_SHARE = 0.5  # the chat app, the browser and the OS need the rest
MIN_CAP = 2_000_000_000


def physical_ram() -> int | None:
    """Installed RAM in bytes, or None if it cannot be read."""
    if os.name == "nt":

        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MemoryStatusEx()
        stat.dwLength = ctypes.sizeof(stat)
        try:
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return int(stat.ullTotalPhys)
        except (AttributeError, OSError):
            return None
        return None
    try:
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return None
    return int(ram) if ram > 0 else None


def env_cap() -> int | None:
    """TOPOP_MEMORY_CAP_GB as bytes, if set to a positive number."""
    try:
        gb = float(os.environ.get("TOPOP_MEMORY_CAP_GB") or "nan")
    except ValueError:
        return None
    return int(gb * 1e9) if gb > 0 else None


def default_memory_cap() -> int:
    """TOPOP_MEMORY_CAP_GB, else half the RAM (at least 2 GB), else 6 GB."""
    cap = env_cap()
    if cap is not None:
        return cap
    ram = physical_ram()
    return FALLBACK_CAP if ram is None else max(MIN_CAP, int(RAM_SHARE * ram))


def describe_cap(cap: int) -> str:
    """Where a cap of `cap` bytes comes from, for refusal messages."""
    if env_cap() == cap:
        return "set by TOPOP_MEMORY_CAP_GB"
    ram = physical_ram()
    if ram is not None and cap == max(MIN_CAP, int(RAM_SHARE * ram)):
        return f"half of this machine's {ram / 1e9:.0f} GB RAM; TOPOP_MEMORY_CAP_GB overrides it"
    return "TOPOP_MEMORY_CAP_GB overrides it"
