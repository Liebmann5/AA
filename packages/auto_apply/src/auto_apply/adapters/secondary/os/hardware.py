"""Inspects host hardware resources for runtime optimization.

Measures free disk space on the resolved AutoApply data directory (falling back
to its nearest existing parent rather than assuming ``~``), caps detected RAM
by Linux cgroup v2/v1 container limits when present, and provides stdlib
fallbacks on Linux (``/proc/meminfo``) and Windows (``GlobalMemoryStatusEx``)
when ``psutil`` is absent.
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import auto_apply.domain.config as _domain_config

logger = logging.getLogger(__name__)

_LOW_RESOURCE_MIN_RAM_MB: int = 2048
_LOW_RESOURCE_MIN_CPU_CORES: int = 2
_LOW_RESOURCE_MIN_DISK_MB: int = 512

_DEFAULT_CGROUP_MEMORY_PATHS: tuple[Path, ...] = (
    Path("/sys/fs/cgroup/memory.max"),
    Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
)


@dataclass
class HardwareSnapshot:
    """Point-in-time snapshot of host hardware resources."""

    cpu_cores: int = 1
    ram_mb: int = 0
    disk_free_mb: int = 0

    @property
    def ram_total_gb(self) -> float:
        """Total effective RAM in GiB."""
        return round(self.ram_mb / 1024.0, 3)

    @property
    def is_low_resource(self) -> bool:
        """True when CPU, RAM, or free data-directory disk falls below AA's floor."""
        return (
            self.ram_mb < _LOW_RESOURCE_MIN_RAM_MB
            or self.cpu_cores < _LOW_RESOURCE_MIN_CPU_CORES
            or self.disk_free_mb < _LOW_RESOURCE_MIN_DISK_MB
        )


class HardwareInspector:
    """Queries host hardware capabilities for CapabilitiesRegistry."""

    @classmethod
    def inspect(
        cls,
        *,
        data_dir: Path | None = None,
        cgroup_memory_max_paths: Sequence[Path] | None = None,
    ) -> HardwareSnapshot:
        """Perform a hardware inspection against the active data directory."""
        target_dir = data_dir
        if target_dir is None:
            try:
                target_dir = _domain_config.USER_DATA_DIR
            except Exception:
                target_dir = Path.home()

        snapshot = HardwareSnapshot(
            cpu_cores=cls._detect_cpu_cores(),
            ram_mb=cls._detect_ram_mb(cgroup_paths=cgroup_memory_max_paths),
            disk_free_mb=cls._detect_disk_free_mb(target_dir),
        )
        logger.info(
            "Hardware inspection | cpu_cores=%d ram_mb=%d disk_free_mb=%d",
            snapshot.cpu_cores,
            snapshot.ram_mb,
            snapshot.disk_free_mb,
        )
        return snapshot

    @classmethod
    def _detect_cpu_cores(cls) -> int:
        return os.cpu_count() or 1

    @classmethod
    def _detect_host_ram_mb(cls) -> int:
        try:
            import psutil  # noqa: PLC0415

            mem = psutil.virtual_memory()
            return int(mem.total / (1024 * 1024))
        except ImportError:
            pass
        except Exception as exc:
            logger.warning("psutil RAM detection failed: %s", exc)

        # Stdlib Windows fallback: GlobalMemoryStatusEx
        if sys.platform == "win32":
            try:

                class _MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_uint32),
                        ("dwMemoryLoad", ctypes.c_uint32),
                        ("ullTotalPhys", ctypes.c_uint64),
                        ("ullAvailPhys", ctypes.c_uint64),
                        ("ullTotalPageFile", ctypes.c_uint64),
                        ("ullAvailPageFile", ctypes.c_uint64),
                        ("ullTotalVirtual", ctypes.c_uint64),
                        ("ullAvailVirtual", ctypes.c_uint64),
                        ("ullAvailExtendedVirtual", ctypes.c_uint64),
                    ]

                stat = _MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    return int(stat.ullTotalPhys // (1024 * 1024))
            except Exception:
                pass

        # Stdlib Linux fallback: /proc/meminfo
        meminfo = Path("/proc/meminfo")
        try:
            if meminfo.is_file():
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            return int(parts[1]) // 1024
        except Exception:
            pass

        return 0

    @classmethod
    def _detect_cgroup_ram_cap_mb(cls, cgroup_paths: Sequence[Path] | None = None) -> int | None:
        paths = tuple(cgroup_paths) if cgroup_paths is not None else _DEFAULT_CGROUP_MEMORY_PATHS
        caps_mb: list[int] = []
        for p in paths:
            try:
                if not p.is_file():
                    continue
                raw = p.read_text(encoding="utf-8", errors="ignore").strip()
                if not raw or raw == "max":
                    continue
                val_bytes = int(raw)
                # Ignore unbounded 64-bit kernel sentinel values (>= 1 PiB)
                if 0 < val_bytes < (1 << 50):
                    caps_mb.append(max(1, val_bytes // (1024 * 1024)))
            except Exception:
                continue
        return min(caps_mb) if caps_mb else None

    @classmethod
    def _detect_ram_mb(cls, *, cgroup_paths: Sequence[Path] | None = None) -> int:
        host_mb = cls._detect_host_ram_mb()
        cgroup_mb = cls._detect_cgroup_ram_cap_mb(cgroup_paths)
        if cgroup_mb is not None:
            return min(host_mb, cgroup_mb) if host_mb > 0 else cgroup_mb
        return host_mb

    @classmethod
    def _detect_disk_free_mb(cls, data_dir: Path | None = None) -> int:
        probe_path = data_dir if data_dir is not None else Path.home()
        try:
            cur = probe_path
            while not cur.exists() and cur.parent != cur:
                cur = cur.parent
            usage = shutil.disk_usage(cur)
            return int(usage.free / (1024 * 1024))
        except Exception as exc:
            logger.warning("Disk space detection failed for %s: %s", probe_path, exc)
            return 0
