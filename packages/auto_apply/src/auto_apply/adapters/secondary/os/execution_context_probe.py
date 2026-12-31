"""Stdlib-only execution-context probe reporting host, container, VM, display,
storage-medium, sync-folder, isolation, and code-protection facts with evidence.

Never guesses: indeterminate probes return ``value="unknown"`` and
``confidence="unknown"``. User-settable ``CONTAINER`` environment variables are
never treated as container evidence.
"""

from __future__ import annotations

import ctypes
import os
import platform
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

import auto_apply.domain.config as _domain_config
from auto_apply.adapters.secondary.os.file_lock_adapter import (
    windows_onedrive_registry_roots,
)
from auto_apply.adapters.secondary.security.os_policy_sources import (
    check_path_admin_only_modifiable,
)
from auto_apply.domain.models.execution_context import (
    DetectionFact,
    ExecutionContextSnapshot,
    classify_install_trust_tier,
)
from auto_apply.domain.ports.execution_context_port import ExecutionContextProbePort
from auto_apply.domain.services.sync_roots import find_sync_root

_CONTAINER_TOKENS: tuple[str, ...] = (
    "docker",
    "containerd",
    "kubepods",
    "libpod",
    "lxc",
)
_VM_TOKENS: tuple[str, ...] = (
    "kvm",
    "qemu",
    "vmware",
    "virtualbox",
    "vbox",
    "hyper-v",
    "microsoft corporation virtual",
    "xen",
    "parallels",
    "bhyve",
)


class ExecutionContextProbe(ExecutionContextProbePort):
    """Cross-platform zero-subprocess probe for execution context and trust tier."""

    def __init__(
        self,
        *,
        os_name: str | None = None,
        os_version: str | None = None,
        os_arch: str | None = None,
        environ: Mapping[str, str] | None = None,
        file_exists_fn: Callable[[Path], bool] | None = None,
        read_text_fn: Callable[[Path], str] | None = None,
        admin_only_checker: Callable[[Path], tuple[bool, str]] | None = None,
        code_root: Path | None = None,
        interpreter_path: Path | None = None,
        isolated_flag: bool | None = None,
    ) -> None:
        def _default_exists(p: Path) -> bool:
            try:
                return p.exists()
            except OSError:
                return False

        self._os_name = os_name or platform.system()
        self._os_version = os_version or platform.release()
        self._os_arch = os_arch or platform.machine()
        self._environ = environ
        self._exists = file_exists_fn or _default_exists
        self._read_text = read_text_fn or (
            lambda p: p.read_text(encoding="utf-8", errors="ignore")
        )
        self._admin_checker = admin_only_checker or check_path_admin_only_modifiable
        self._code_root = code_root or _domain_config.APP_ROOT
        self._interpreter = interpreter_path or Path(sys.executable)
        self._isolated_override = isolated_flag

    def _env(self) -> Mapping[str, str]:
        if self._environ is not None:
            return self._environ
        return os.environ

    def probe(
        self,
        *,
        data_dir: Path | None = None,
        is_portable_flag: bool = False,
    ) -> ExecutionContextSnapshot:
        os_low = self._os_name.lower()
        env = self._env()

        container_fact = self._detect_container(os_low)
        wsl_fact = self._detect_wsl(os_low)
        vm_fact = self._detect_vm(os_low)
        display_fact = self._detect_display(os_low, env)
        target_data = data_dir if data_dir is not None else (_domain_config.APP_ROOT.parent.parent / "dev_data")
        media_fact = self._detect_storage_medium(os_low, target_data)
        reg_roots = (
            windows_onedrive_registry_roots()
            if os_low.startswith("win") and self._environ is None
            else ()
        )
        sync_root = find_sync_root(
            target_data,
            env=env,
            registry_roots=reg_roots,
            exists_fn=self._exists,
            read_text_fn=self._read_text,
        )
        synced_fact = (
            DetectionFact("true", f"inside synced root {sync_root}", "high")
            if sync_root
            else DetectionFact("false", "outside known cloud-sync roots", "high")
        )
        admin_fact = self._detect_running_as_admin(os_low)
        is_isolated = (
            self._isolated_override
            if self._isolated_override is not None
            else bool(getattr(sys.flags, "isolated", 0))
        )
        isolated_fact = DetectionFact(
            "true" if is_isolated else "false",
            f"sys.flags.isolated={int(is_isolated)}",
            "high",
        )

        code_ok, code_ev = self._admin_checker(self._code_root)
        interp_ok, interp_ev = self._admin_checker(self._interpreter)
        code_fact = DetectionFact("true" if code_ok else "false", code_ev, "high")
        interp_fact = DetectionFact("true" if interp_ok else "false", interp_ev, "high")

        is_git = self._detect_git_checkout(self._code_root)
        is_portable = (
            _domain_config.IS_FROZEN
            or is_portable_flag
            or self._has_portable_marker(self._code_root)
            or media_fact.value == "removable"
        )
        running_unverified_root = (
            not os_low.startswith("win")
            and admin_fact.value == "true"
            and not is_isolated
        )
        trust = classify_install_trust_tier(
            code_root_admin_only=code_ok,
            interpreter_admin_only=interp_ok,
            isolated_python=is_isolated,
            is_git_checkout=is_git,
            is_portable_or_removable=is_portable,
            running_as_unverified_root=running_unverified_root,
        )

        return ExecutionContextSnapshot(
            os_name=DetectionFact(self._os_name, "platform.system()", "high"),
            os_version=DetectionFact(self._os_version, "platform.release()", "high"),
            os_arch=DetectionFact(self._os_arch, "platform.machine()", "high"),
            container=container_fact,
            wsl=wsl_fact,
            vm=vm_fact,
            display=display_fact,
            storage_medium=media_fact,
            synced_folder=synced_fact,
            running_as_admin_or_root=admin_fact,
            isolated_python=isolated_fact,
            code_root_protected=code_fact,
            interpreter_protected=interp_fact,
            trust_tier=trust,
        )

    def _detect_container(self, os_low: str) -> DetectionFact:
        if os_low.startswith("win"):
            if self._exists(Path(r"C:\ServiceProfiles\ContainerAdministrator")):
                return DetectionFact("true", "ContainerAdministrator profile present", "high")
            return DetectionFact("false", "no Windows container filesystem marker", "high")

        for marker in (Path("/.dockerenv"), Path("/run/.containerenv")):
            try:
                if self._exists(marker):
                    return DetectionFact("true", f"marker {marker} exists", "high")
            except OSError:
                pass

        for proc_path in (Path("/proc/1/cgroup"), Path("/proc/self/mountinfo")):
            try:
                text = self._read_text(proc_path).lower()
            except OSError:
                continue
            for tok in _CONTAINER_TOKENS:
                if tok in text:
                    return DetectionFact("true", f"{tok!r} in {proc_path}", "high")
            return DetectionFact("false", f"no container markers in {proc_path}", "high")

        return DetectionFact("false", "no kernel/filesystem container markers", "medium")

    def _detect_wsl(self, os_low: str) -> DetectionFact:
        if not os_low.startswith("linux"):
            return DetectionFact("false", f"host OS is {self._os_name}", "high")
        try:
            osrel = self._read_text(Path("/proc/sys/kernel/osrelease")).lower()
            if "microsoft" in osrel or "wsl" in osrel:
                return DetectionFact("true", "/proc/sys/kernel/osrelease contains microsoft/wsl", "high")
            return DetectionFact("false", "/proc/sys/kernel/osrelease is native Linux", "high")
        except OSError as exc:
            return DetectionFact("unknown", f"could not read osrelease ({exc})", "unknown")

    def _detect_vm(self, os_low: str) -> DetectionFact:
        if os_low.startswith("linux"):
            saw_readable = False
            for dmi_path in (
                Path("/sys/class/dmi/id/product_name"),
                Path("/sys/class/dmi/id/sys_vendor"),
                Path("/proc/cpuinfo"),
            ):
                try:
                    txt = self._read_text(dmi_path).lower()
                    saw_readable = True
                except OSError:
                    continue
                for tok in _VM_TOKENS:
                    if tok in txt:
                        return DetectionFact("true", f"{tok!r} in {dmi_path}", "high")
                if dmi_path.name == "cpuinfo" and "hypervisor" in txt:
                    return DetectionFact("true", "'hypervisor' flag in /proc/cpuinfo", "medium")
            if not saw_readable:
                return DetectionFact("unknown", "DMI and /proc/cpuinfo unreadable", "unknown")
            return DetectionFact("false", "no hypervisor/DMI VM signature", "medium")

        if os_low.startswith("win") and sys.platform == "win32":
            try:
                import winreg  # noqa: PLC0415

                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"HARDWARE\DESCRIPTION\System\BIOS",
                ) as bios_key:
                    combined = []
                    for vname in ("SystemManufacturer", "SystemProductName", "BIOSVendor"):
                        try:
                            val, _ = winreg.QueryValueEx(bios_key, vname)
                            combined.append(str(val).lower())
                        except OSError:
                            pass
                    joined = " ".join(combined)
                    for tok in _VM_TOKENS:
                        if tok in joined:
                            return DetectionFact("true", f"BIOS registry matched {tok!r}", "high")
                    if joined:
                        return DetectionFact("false", "BIOS registry shows physical vendor", "medium")
            except OSError as exc:
                return DetectionFact("unknown", f"BIOS registry unreadable ({exc})", "unknown")
        return DetectionFact("unknown", "no stdlib hypervisor probe for platform", "unknown")

    def _detect_display(self, os_low: str, env: Mapping[str, str]) -> DetectionFact:
        if os_low.startswith("linux"):
            disp = env.get("DISPLAY", "").strip()
            wayl = env.get("WAYLAND_DISPLAY", "").strip()
            if disp or wayl:
                which = f"DISPLAY={disp}" if disp else f"WAYLAND_DISPLAY={wayl}"
                return DetectionFact("true", which, "high")
            return DetectionFact("false", "neither DISPLAY nor WAYLAND_DISPLAY is set", "high")

        if os_low.startswith("win") and sys.platform == "win32":
            try:
                user32 = ctypes.windll.user32
                user32.GetProcessWindowStation.restype = ctypes.c_void_p
                winsta = user32.GetProcessWindowStation()
                if not winsta:
                    return DetectionFact("false", "no process window station", "high")

                class _USEROBJECTFLAGS(ctypes.Structure):
                    _fields_ = [
                        ("fInherit", ctypes.c_int),
                        ("fReserved", ctypes.c_int),
                        ("dwFlags", ctypes.c_uint32),
                    ]

                uof = _USEROBJECTFLAGS()
                needed = ctypes.c_uint32(0)
                # UOI_FLAGS = 1, WSF_VISIBLE = 0x0001
                ok = user32.GetUserObjectInformationW(
                    ctypes.c_void_p(winsta),
                    1,
                    ctypes.byref(uof),
                    ctypes.sizeof(uof),
                    ctypes.byref(needed),
                )
                if ok:
                    vis = bool(uof.dwFlags & 0x0001)
                    return DetectionFact(
                        "true" if vis else "false",
                        f"WSF_VISIBLE={int(vis)}",
                        "high",
                    )
            except Exception as exc:
                return DetectionFact("unknown", f"WinStation probe failed ({exc})", "unknown")
            return DetectionFact("unknown", "WinStation flags unavailable", "unknown")

        if os_low == "darwin":
            if env.get("SSH_CONNECTION") and not env.get("DISPLAY") and not env.get("TERM_PROGRAM"):
                return DetectionFact("false", "remote SSH session without GUI session env", "medium")
            return DetectionFact("true", "macOS session", "medium")

        return DetectionFact("unknown", f"unhandled OS {self._os_name}", "unknown")

    def _detect_storage_medium(self, os_low: str, data_dir: Path) -> DetectionFact:
        if os_low.startswith("win") and sys.platform == "win32":
            try:
                anchor = data_dir.resolve().anchor
                if anchor:
                    dtype = int(ctypes.windll.kernel32.GetDriveTypeW(anchor))
                    # 2=REMOVABLE, 3=FIXED, 4=REMOTE, 5=CDROM, 6=RAMDISK
                    mapping = {
                        2: "removable",
                        3: "fixed",
                        4: "network",
                        5: "readonly_optical",
                        6: "ramdisk",
                    }
                    if dtype in mapping:
                        return DetectionFact(
                            mapping[dtype],
                            f"GetDriveTypeW({anchor!r})={dtype}",
                            "high",
                        )
            except Exception as exc:
                return DetectionFact("unknown", f"GetDriveTypeW failed ({exc})", "unknown")
        return DetectionFact("unknown", "storage medium not determinable via stdlib", "unknown")

    def _detect_running_as_admin(self, os_low: str) -> DetectionFact:
        if os_low.startswith("win") and sys.platform == "win32":
            try:
                is_adm = bool(ctypes.windll.shell32.IsUserAnAdmin())
                return DetectionFact(
                    "true" if is_adm else "false",
                    f"IsUserAnAdmin()={int(is_adm)}",
                    "high",
                )
            except Exception as exc:
                return DetectionFact("unknown", f"IsUserAnAdmin failed ({exc})", "unknown")
        if hasattr(os, "geteuid"):
            euid = os.geteuid()  # type: ignore[attr-defined]
            return DetectionFact("true" if euid == 0 else "false", f"geteuid()={euid}", "high")
        return DetectionFact("unknown", "no privilege probe", "unknown")

    def _detect_git_checkout(self, code_root: Path) -> bool:
        cur = code_root
        for _ in range(7):
            try:
                if self._exists(cur / ".git"):
                    return True
            except OSError:
                pass
            if cur.parent == cur:
                break
            cur = cur.parent
        return False

    def _has_portable_marker(self, code_root: Path) -> bool:
        cur = code_root
        for _ in range(6):
            try:
                if self._exists(cur / "PORTABLE"):
                    return True
            except OSError:
                pass
            if cur.parent == cur:
                break
            cur = cur.parent
        return False


__all__ = ("ExecutionContextProbe",)
