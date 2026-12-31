"""OS-native mandatory and anti-planting recommended policy store loaders.

Implements PolicySourcePort across Windows, macOS, and Linux using only
Python's standard library:
- Windows mandatory: HKLM\\SOFTWARE\\Policies\\AutoApply (64-bit registry view,
  load-time owner + DACL allowlist restricting ownership and write rights to
  SYSTEM, Administrators, and TrustedInstaller on the root key and subkeys).
- macOS mandatory: /Library/Managed Preferences/org.autoapply.AutoApply.plist
  (MDM) and /Library/Application Support/AutoApply/policies/policies.json
  (lasting reboot-safe store for Macs without MDM), verified via lstat/stat.
- Linux mandatory: /etc/auto_apply/policies/policies.json, verified via
  lstat/stat (uid 0, non-022, zero non-root symlinks) plus system.posix_acl_access
  extended ACL verification.
- Application-folder <APP_ROOT>/aa_policy.json: mandatory only when the file,
  <APP_ROOT>, and AutoApply's code root are verified modifiable exclusively by
  OS administrators; otherwise demoted to recommended with a one-time notice.
- Recommended files: checked against cross-user planting (both file and parent
  directory must be modifiable only by OS administrators or the current user,
  supporting Linux User Private Groups) and validated atomically without
  bricking startup on corrupt files.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import logging
import os
import platform
import plistlib
import struct
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import auto_apply.domain.config as _domain_config
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.options.models import (
    ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
    LINUX_ETC_POLICY_SOURCE,
    MACOS_APP_SUPPORT_REC_POLICY_SOURCE,
    MACOS_LIBRARY_POLICY_SOURCE,
    MACOS_MANAGED_PREFS_POLICY_SOURCE,
    MANAGED_ROOT_REC_POLICY_SOURCE,
    PROGRAMDATA_POLICY_SOURCE,
    PolicyBootstrapError,
    PolicyPermissionError,
    PolicySchemaError,
    PolicySyntaxError,
    UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
    USER_CONFIG_POLICY_SOURCE,
    UnknownPolicyKeyRecord,
    WINDOWS_HKLM_POLICY_SOURCE,
    XDG_SYSTEM_REC_POLICY_SOURCE,
)
from auto_apply.domain.options.policy_validator import validate_policy_mapping
from auto_apply.domain.ports.policy_source_port import (
    PolicyBundle,
    PolicySourcePort,
    PolicySourceStatus,
)
from auto_apply.domain.presentation.policy_wording import (
    lasting_os_mandatory_store_hint,
)

logger = logging.getLogger(__name__)

_TRUSTED_WINDOWS_ADMIN_SIDS: frozenset[str] = frozenset(
    {
        "S-1-5-18",  # NT AUTHORITY\SYSTEM
        "S-1-5-32-544",  # BUILTIN\Administrators
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
    }
)
_OWNER_RIGHTS_SID: str = "S-1-3-4"

_ACCESS_ALLOWED_ACE_TYPE: int = 0x00
_ACCESS_DENIED_ACE_TYPE: int = 0x01
_INHERIT_ONLY_ACE: int = 0x08

# Registry read/execute rights that do NOT permit modifying values, subkeys, or DACLs:
# READ_CONTROL (0x00020000) | SYNCHRONIZE (0x00100000) | KEY_QUERY_VALUE (0x0001)
# | KEY_ENUMERATE_SUB_KEYS (0x0008) | KEY_NOTIFY (0x0010)
# | GENERIC_READ (0x80000000) | GENERIC_EXECUTE (0x20000000)
_SAFE_READONLY_REG_MASK: int = (
    0x00020000 | 0x00100000 | 0x0001 | 0x0008 | 0x0010 | 0x80000000 | 0x20000000
)

# Filesystem read/execute rights that do NOT permit writing, appending, deleting, or changing ACLs:
# FILE_READ_DATA (0x0001) | FILE_READ_EA (0x0008) | FILE_EXECUTE (0x0020)
# | FILE_READ_ATTRIBUTES (0x0080) | READ_CONTROL (0x00020000) | SYNCHRONIZE (0x00100000)
# | GENERIC_READ (0x80000000) | GENERIC_EXECUTE (0x20000000)
_SAFE_READONLY_FILE_MASK: int = (
    0x0001
    | 0x0008
    | 0x0020
    | 0x0080
    | 0x00020000
    | 0x00100000
    | 0x80000000
    | 0x20000000
)

_BOOL_REGISTRY_KEYS: frozenset[str] = frozenset(
    {
        "allow_audit_discovery",
        "allow_custom_browser_binaries",
        "allow_debug_unredacted_console",
        "allow_environment_overrides",
        "allow_plaintext_export",
        "allow_unknown_future_keys",
        "disable_research_collection",
        "force_headless",
        "force_humanization",
        "force_respect_robots_txt",
    }
)
_FLOAT_REGISTRY_KEYS: frozenset[str] = frozenset(
    {
        "max_external_spending_cap_usd",
        "min_action_delay_seconds",
    }
)


@dataclass(frozen=True)
class WindowsAceRecord:
    """Parsed Access Control Entry from a Windows DACL."""

    ace_type: int
    ace_flags: int
    mask: int
    sid: str
    account_name: str | None = None


@dataclass(frozen=True)
class WindowsKeySecurityFacts:
    """Measured owner SID and DACL facts for a Windows Registry key or NTFS object."""

    key_path: str
    owner_sid: str
    dacl_present: bool
    dacl_is_null: bool
    aces: tuple[WindowsAceRecord, ...]
    owner_name: str | None = None


@dataclass(frozen=True)
class PosixStatRecord:
    """Measured lstat/stat ownership and mode facts for one POSIX path component."""

    uid: int
    gid: int
    mode: int
    is_symlink: bool


def verify_windows_registry_key_security(
    facts: WindowsKeySecurityFacts,
    *,
    policy_source: str = WINDOWS_HKLM_POLICY_SOURCE,
    safe_readonly_mask: int = _SAFE_READONLY_REG_MASK,
) -> None:
    """Enforce strict allowlist: only SYSTEM, Administrators, or TrustedInstaller may own or modify."""
    if not facts.dacl_present or facts.dacl_is_null:
        raise PolicyPermissionError(
            f"Refusing mandatory policy at {facts.key_path}: missing or NULL DACL "
            "(unrestricted access). Restore an explicit DACL granting write access "
            "only to SYSTEM and Administrators.",
            policy_source=policy_source,
        )

    if facts.owner_sid not in _TRUSTED_WINDOWS_ADMIN_SIDS:
        owner_disp = (
            f"{facts.owner_name} ({facts.owner_sid})"
            if facts.owner_name
            else facts.owner_sid
        )
        raise PolicyPermissionError(
            f"Refusing mandatory policy at {facts.key_path}: unexpected non-administrator "
            f"owner {owner_disp}. Change key ownership to BUILTIN\\Administrators or "
            "NT AUTHORITY\\SYSTEM.",
            policy_source=policy_source,
        )

    allowed_writers = _TRUSTED_WINDOWS_ADMIN_SIDS | {_OWNER_RIGHTS_SID}
    for ace in facts.aces:
        if (ace.ace_flags & _INHERIT_ONLY_ACE) != 0:
            continue
        if ace.ace_type not in (_ACCESS_ALLOWED_ACE_TYPE, _ACCESS_DENIED_ACE_TYPE):
            raise PolicyPermissionError(
                f"Refusing mandatory policy at {facts.key_path}: unsupported or "
                f"conditional ACE type 0x{ace.ace_type:02x} for SID {ace.sid}. "
                "Use standard allow/deny ACEs restricted to SYSTEM and Administrators.",
                policy_source=policy_source,
            )
        if ace.ace_type == _ACCESS_ALLOWED_ACE_TYPE:
            write_bits = ace.mask & ~safe_readonly_mask
            if write_bits != 0 and ace.sid not in allowed_writers:
                who = (
                    f"{ace.account_name} ({ace.sid})"
                    if ace.account_name
                    else ace.sid
                )
                raise PolicyPermissionError(
                    f"Refusing mandatory policy at {facts.key_path}: non-administrator "
                    f"account {who} holds write/modify permission (mask=0x{ace.mask:08x}). "
                    f"Remove write permissions for {who} so only SYSTEM and Administrators "
                    "can modify the policy store.",
                    policy_source=policy_source,
                )


def _lookup_windows_sid_strings(sid_ptr: ctypes.c_void_p) -> tuple[str, str | None]:
    if sys.platform != "win32":  # pragma: no cover - Windows ctypes path
        return "", None
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32

    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.ConvertSidToStringSidW.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    str_ptr = ctypes.c_void_p()
    if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_ptr)):
        raise OSError("ConvertSidToStringSidW failed")
    try:
        sid_str = ctypes.wstring_at(str_ptr.value) if str_ptr.value else ""
    finally:
        if str_ptr.value:
            kernel32.LocalFree(str_ptr)

    advapi32.LookupAccountSidW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    advapi32.LookupAccountSidW.restype = ctypes.c_int
    name_len = ctypes.c_uint32(256)
    dom_len = ctypes.c_uint32(256)
    name_buf = ctypes.create_unicode_buffer(256)
    dom_buf = ctypes.create_unicode_buffer(256)
    sid_use = ctypes.c_uint32(0)
    acct: str | None = None
    if advapi32.LookupAccountSidW(
        None,
        sid_ptr,
        name_buf,
        ctypes.byref(name_len),
        dom_buf,
        ctypes.byref(dom_len),
        ctypes.byref(sid_use),
    ):
        dom = dom_buf.value
        nm = name_buf.value
        acct = f"{dom}\\{nm}" if dom else nm
    return sid_str, acct


class _ACL_SIZE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("AceCount", ctypes.c_uint32),
        ("AclBytesInUse", ctypes.c_uint32),
        ("AclBytesFree", ctypes.c_uint32),
    ]


class _ACE_HEADER(ctypes.Structure):
    _fields_ = [
        ("AceType", ctypes.c_ubyte),
        ("AceFlags", ctypes.c_ubyte),
        ("AceSize", ctypes.c_uint16),
    ]


def _query_windows_security_by_handle_or_name(
    *,
    handle: int | None = None,
    object_name: str | None = None,
    se_object_type: int,
    label: str,
) -> WindowsKeySecurityFacts:
    if sys.platform != "win32":  # pragma: no cover
        raise OSError("Windows security descriptor query requires win32")
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    # OWNER_SECURITY_INFORMATION (0x1) | DACL_SECURITY_INFORMATION (0x4) = 0x5
    sec_info = 0x00000005
    p_owner = ctypes.c_void_p()
    p_dacl = ctypes.c_void_p()
    p_sd = ctypes.c_void_p()

    if handle is not None:
        advapi32.GetSecurityInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.GetSecurityInfo.restype = ctypes.c_uint32
        rc = advapi32.GetSecurityInfo(
            ctypes.c_void_p(handle),
            se_object_type,
            sec_info,
            ctypes.byref(p_owner),
            None,
            ctypes.byref(p_dacl),
            None,
            ctypes.byref(p_sd),
        )
    else:
        advapi32.GetNamedSecurityInfoW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.GetNamedSecurityInfoW.restype = ctypes.c_uint32
        rc = advapi32.GetNamedSecurityInfoW(
            object_name,
            se_object_type,
            sec_info,
            ctypes.byref(p_owner),
            None,
            ctypes.byref(p_dacl),
            None,
            ctypes.byref(p_sd),
        )

    if rc != 0:
        raise OSError(f"GetSecurityInfo failed for {label} with Win32 error {rc}")

    try:
        owner_sid, owner_name = (
            _lookup_windows_sid_strings(p_owner) if p_owner.value else ("", None)
        )
        advapi32.GetSecurityDescriptorControl.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint16),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        advapi32.GetSecurityDescriptorControl.restype = ctypes.c_int
        ctrl = ctypes.c_uint16(0)
        rev = ctypes.c_uint32(0)
        if not advapi32.GetSecurityDescriptorControl(
            p_sd, ctypes.byref(ctrl), ctypes.byref(rev)
        ):
            raise OSError("GetSecurityDescriptorControl failed")
        dacl_present = bool(ctrl.value & 0x0004)  # SE_DACL_PRESENT
        dacl_is_null = not bool(p_dacl.value)

        aces: list[WindowsAceRecord] = []
        if dacl_present and not dacl_is_null:
            advapi32.GetAclInformation.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
            ]
            advapi32.GetAclInformation.restype = ctypes.c_int
            size_info = _ACL_SIZE_INFORMATION()
            # AclSizeInformation == 2
            if not advapi32.GetAclInformation(
                p_dacl,
                ctypes.byref(size_info),
                ctypes.sizeof(size_info),
                2,
            ):
                raise OSError("GetAclInformation failed")

            advapi32.GetAce.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            advapi32.GetAce.restype = ctypes.c_int
            for idx in range(size_info.AceCount):
                ace_ptr = ctypes.c_void_p()
                if not advapi32.GetAce(p_dacl, idx, ctypes.byref(ace_ptr)):
                    raise OSError(f"GetAce({idx}) failed")
                base_addr = ace_ptr.value
                assert base_addr is not None
                hdr = _ACE_HEADER.from_address(base_addr)
                if hdr.AceType in (_ACCESS_ALLOWED_ACE_TYPE, _ACCESS_DENIED_ACE_TYPE):
                    mask = ctypes.c_uint32.from_address(base_addr + 4).value
                    sid_addr = ctypes.c_void_p(base_addr + 8)
                    sid_str, acct_name = _lookup_windows_sid_strings(sid_addr)
                else:
                    mask = 0
                    sid_str = "UNKNOWN_CALLBACK_ACE"
                    acct_name = None
                aces.append(
                    WindowsAceRecord(
                        ace_type=int(hdr.AceType),
                        ace_flags=int(hdr.AceFlags),
                        mask=int(mask),
                        sid=sid_str,
                        account_name=acct_name,
                    )
                )

        return WindowsKeySecurityFacts(
            key_path=label,
            owner_sid=owner_sid,
            dacl_present=dacl_present,
            dacl_is_null=dacl_is_null,
            aces=tuple(aces),
            owner_name=owner_name,
        )
    finally:
        if p_sd.value:
            kernel32.LocalFree(p_sd)


def _current_windows_user_sid() -> str | None:
    if sys.platform != "win32":  # pragma: no cover
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        advapi32.OpenProcessToken.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.OpenProcessToken.restype = ctypes.c_int
        advapi32.GetTokenInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        advapi32.GetTokenInformation.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        tok = ctypes.c_void_p()
        # TOKEN_QUERY = 0x0008
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):
            return None
        try:
            needed = ctypes.c_uint32(0)
            # TokenUser = 1
            advapi32.GetTokenInformation(tok, 1, None, 0, ctypes.byref(needed))
            if needed.value == 0:
                return None
            buf = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(
                tok, 1, buf, needed.value, ctypes.byref(needed)
            ):
                return None
            sid_ptr = ctypes.c_void_p.from_address(ctypes.addressof(buf))
            sid_str, _ = _lookup_windows_sid_strings(sid_ptr)
            return sid_str or None
        finally:
            if tok.value:
                kernel32.CloseHandle(tok)
    except Exception:
        return None


def _windows_volume_info(path: Path) -> tuple[bool, int]:
    """Return (supports_persistent_acls, drive_type) for *path* on Windows."""
    if sys.platform != "win32":  # pragma: no cover
        return False, 0
    try:
        resolved = path.resolve()
        anchor = resolved.anchor or (str(resolved)[:3] if len(str(resolved)) >= 3 else "")
        if not anchor:
            return False, 0
        kernel32 = ctypes.windll.kernel32
        kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetDriveTypeW.restype = ctypes.c_uint32
        drive_type = int(kernel32.GetDriveTypeW(anchor))

        kernel32.GetVolumeInformationW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_wchar_p,
            ctypes.c_uint32,
        ]
        kernel32.GetVolumeInformationW.restype = ctypes.c_int
        fs_flags = ctypes.c_uint32(0)
        ok = kernel32.GetVolumeInformationW(
            anchor, None, 0, None, None, ctypes.byref(fs_flags), None, 0
        )
        # FILE_PERSISTENT_ACLS = 0x00000008
        has_acls = bool(ok) and bool(fs_flags.value & 0x00000008)
        return has_acls, drive_type
    except Exception:
        return False, 0


def check_path_admin_only_modifiable(path: Path) -> tuple[bool, str]:
    """Verify at runtime whether *path* is modifiable solely by OS administrators."""
    if sys.platform == "win32":
        has_acls, _ = _windows_volume_info(path)
        if not has_acls:
            return False, "filesystem does not enforce persistent NTFS ACLs (e.g. FAT32/exFAT)"
        try:
            facts = _query_windows_security_by_handle_or_name(
                object_name=str(path.resolve()),
                se_object_type=1,  # SE_FILE_OBJECT
                label=str(path),
            )
            verify_windows_registry_key_security(
                facts,
                policy_source=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                safe_readonly_mask=_SAFE_READONLY_FILE_MASK,
            )
            return True, "NTFS ACL verified: Administrators/SYSTEM only"
        except PolicyPermissionError as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"could not verify NTFS DACL ({exc})"

    try:
        lst = os.lstat(path)
        st = os.stat(path)
    except OSError as exc:
        return False, f"stat failed ({exc})"
    if lst.st_uid != 0 or st.st_uid != 0:
        return False, f"owned by uid={st.st_uid} (not root uid=0)"
    if (st.st_mode & 0o022) != 0:
        return False, f"group/world writable mode {oct(st.st_mode & 0o777)}"
    if hasattr(os, "getxattr"):
        try:
            raw_acl = os.getxattr(path, "system.posix_acl_access")  # type: ignore[attr-defined]
            _verify_linux_posix_acl_no_extra_writers(path, raw_acl, ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE)
        except PolicyPermissionError as exc:
            return False, str(exc)
        except OSError:
            pass
    return True, "root-owned non-022 POSIX permissions"


def verify_posix_recommended_file_trust(
    file_path: Path,
    *,
    current_uid: int | None = None,
    current_username: str | None = None,
    stat_fn: Callable[[Path, bool], PosixStatRecord] | None = None,
    group_lookup_fn: Callable[[int], tuple[str, tuple[str, ...]] | None] | None = None,
) -> tuple[bool, str]:
    """Check that a recommended policy file and its parent directory cannot be planted by another user."""
    my_uid = current_uid if current_uid is not None else (os.getuid() if hasattr(os, "getuid") else -1)
    my_user = current_username
    if my_user is None and hasattr(os, "getuid"):
        try:
            import pwd  # noqa: PLC0415

            my_user = pwd.getpwuid(my_uid).pw_name  # type: ignore[attr-defined]
        except Exception:
            my_user = ""

    def _default_stat(p: Path, follow_symlinks: bool = True) -> PosixStatRecord:
        st = os.stat(p) if follow_symlinks else os.lstat(p)
        return PosixStatRecord(
            uid=st.st_uid,
            gid=st.st_gid,
            mode=st.st_mode,
            is_symlink=(not follow_symlinks and os.path.islink(p)),
        )

    def _default_group_lookup(gid: int) -> tuple[str, tuple[str, ...]] | None:
        try:
            import grp  # noqa: PLC0415

            g = grp.getgrgid(gid)  # type: ignore[attr-defined]
            return g.gr_name, tuple(g.gr_mem)
        except Exception:
            return None

    s_fn = stat_fn or _default_stat
    g_fn = group_lookup_fn or _default_group_lookup

    allowed_uids = {0, my_uid}
    for target in (file_path.parent, file_path):
        try:
            lst = s_fn(target, False)
            st = s_fn(target, True)
        except OSError as exc:
            return False, f"could not inspect permissions on {target} ({exc})"
        if lst.uid not in allowed_uids or st.uid not in allowed_uids:
            return False, f"{target} is owned by uid={st.uid} (another user)"
        if (st.mode & 0o002) != 0:
            return False, f"{target} is world-writable ({oct(st.mode & 0o777)})"
        if (st.mode & 0o020) != 0:
            # Allow root/wheel/admin group on root-owned parent, OR Linux User Private Group
            if st.uid == 0 and st.gid == 0:
                continue
            grp_info = g_fn(st.gid)
            if grp_info is None:
                return False, f"{target} is group-writable by unresolved gid={st.gid}"
            grp_name, grp_members = grp_info
            other_members = {m for m in grp_members if m and m != my_user}
            if not (st.uid == my_uid and grp_name == my_user and not other_members):
                return (
                    False,
                    f"{target} is group-writable by shared group {grp_name!r} "
                    f"(cross-user planting risk)",
                )
    return True, "owned by root or current user without shared write access"


def check_recommended_file_safe_for_current_user(file_path: Path) -> tuple[bool, str]:
    """Cross-OS anti-planting check on a recommended policy file and its parent directory."""
    if sys.platform == "win32":
        has_acls, drive_type = _windows_volume_info(file_path)
        if not has_acls:
            # DRIVE_REMOVABLE == 2: allow user's own removable USB stick; reject shared fixed/network FAT volumes
            if drive_type == 2:
                return True, "removable portable volume without NTFS ACLs"
            return (
                False,
                "volume lacks persistent NTFS ACLs on a non-removable/network drive (cross-user planting risk)",
            )
        my_sid = _current_windows_user_sid()
        allowed_writers = set(_TRUSTED_WINDOWS_ADMIN_SIDS) | {_OWNER_RIGHTS_SID}
        if my_sid:
            allowed_writers.add(my_sid)
        allowed_owners = set(_TRUSTED_WINDOWS_ADMIN_SIDS)
        if my_sid:
            allowed_owners.add(my_sid)

        for target in (file_path.parent, file_path):
            try:
                facts = _query_windows_security_by_handle_or_name(
                    object_name=str(target.resolve()),
                    se_object_type=1,
                    label=str(target),
                )
            except Exception as exc:
                return False, f"could not inspect NTFS ACL on {target} ({exc})"
            if not facts.dacl_present or facts.dacl_is_null:
                return False, f"{target} has a NULL/missing DACL (cross-user planting risk)"
            if facts.owner_sid not in allowed_owners:
                return False, f"{target} is owned by another user ({facts.owner_name or facts.owner_sid})"
            for ace in facts.aces:
                if (ace.ace_flags & _INHERIT_ONLY_ACE) != 0:
                    continue
                if ace.ace_type == _ACCESS_ALLOWED_ACE_TYPE:
                    write_bits = ace.mask & ~_SAFE_READONLY_FILE_MASK
                    if write_bits != 0 and ace.sid not in allowed_writers:
                        who = ace.account_name or ace.sid
                        return (
                            False,
                            f"{target} is writable by {who} (cross-user planting risk)",
                        )
        return True, "NTFS ACL verified: only Administrators/SYSTEM or current user can modify"

    return verify_posix_recommended_file_trust(file_path)


def _verify_linux_posix_acl_no_extra_writers(
    path: Path,
    raw_acl: bytes,
    policy_source: str,
) -> None:
    """Reject Linux system.posix_acl_access xattrs that grant write (0x02) to non-root principals."""
    if len(raw_acl) < 4:
        return
    (version,) = struct.unpack_from("<I", raw_acl, 0)
    if version != 2:
        raise PolicyPermissionError(
            f"Unsupported POSIX extended ACL version {version} on {path}",
            policy_source=policy_source,
        )
    entries: list[tuple[int, int, int]] = []
    offset = 4
    while offset + 8 <= len(raw_acl):
        tag, perm, ugid = struct.unpack_from("<HHI", raw_acl, offset)
        entries.append((tag, perm, ugid))
        offset += 8

    # ACL_MASK == 0x10 bounds ACL_USER (0x02), ACL_GROUP_OBJ (0x04), and ACL_GROUP (0x08).
    mask_perms = [perm for tag, perm, _ in entries if tag == 0x10]
    effective_mask = mask_perms[0] if mask_perms else 0x07

    for tag, perm, ugid in entries:
        eff_perm = perm if tag in (0x01, 0x20) else (perm & effective_mask)
        if (eff_perm & 0x02) == 0:
            continue
        if tag == 0x01:  # ACL_USER_OBJ (already verified st_uid == 0)
            continue
        if tag == 0x02 and ugid == 0:  # explicit root user ACE
            continue
        raise PolicyPermissionError(
            f"Refusing mandatory policy at {path}: POSIX extended ACL grants write "
            f"permission (tag=0x{tag:02x}, id={ugid}). Remove extra ACLs with 'setfacl -b {path}'.",
            policy_source=policy_source,
        )


def _read_live_windows_hklm_policy() -> dict[str, tuple[dict[str, Any], WindowsKeySecurityFacts]] | None:
    if sys.platform != "win32":  # pragma: no cover
        return None
    import winreg  # noqa: PLC0415

    reg_rel = r"SOFTWARE\Policies\AutoApply"
    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    try:
        root_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_rel, 0, access)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PolicyPermissionError(
            f"Cannot open HKLM\\{reg_rel}: {exc}",
            policy_source=WINDOWS_HKLM_POLICY_SOURCE,
        ) from exc

    result: dict[str, tuple[dict[str, Any], WindowsKeySecurityFacts]] = {}
    try:
        with root_key:
            root_facts = _query_windows_security_by_handle_or_name(
                handle=int(root_key.handle),
                se_object_type=4,  # SE_REGISTRY_KEY
                label=f"HKLM\\{reg_rel}",
            )
            num_subkeys, num_vals, _ = winreg.QueryInfoKey(root_key)
            root_vals: dict[str, Any] = {}
            for idx in range(num_vals):
                v_name, v_data, _ = winreg.EnumValue(root_key, idx)
                if v_name:
                    root_vals[v_name] = v_data
            result[""] = (root_vals, root_facts)

            subkey_names = [winreg.EnumKey(root_key, idx) for idx in range(num_subkeys)]
            for sub_name in subkey_names:
                with winreg.OpenKey(root_key, sub_name, 0, access) as sub_key:
                    sub_facts = _query_windows_security_by_handle_or_name(
                        handle=int(sub_key.handle),
                        se_object_type=4,
                        label=f"HKLM\\{reg_rel}\\{sub_name}",
                    )
                    _, sub_val_count, _ = winreg.QueryInfoKey(sub_key)
                    sub_vals: dict[str, Any] = {}
                    for v_idx in range(sub_val_count):
                        sv_name, sv_data, _ = winreg.EnumValue(sub_key, v_idx)
                        sub_vals[sv_name] = sv_data
                    result[sub_name] = (sub_vals, sub_facts)
    except OSError as exc:
        raise PolicyPermissionError(
            f"Cannot inspect HKLM\\{reg_rel}: {exc}",
            policy_source=WINDOWS_HKLM_POLICY_SOURCE,
        ) from exc
    return result


def _coerce_windows_registry_tree(
    raw_tree: Mapping[str, tuple[Mapping[str, Any], WindowsKeySecurityFacts]],
) -> dict[str, Any]:
    for _, (_, sec_facts) in raw_tree.items():
        verify_windows_registry_key_security(
            sec_facts,
            policy_source=WINDOWS_HKLM_POLICY_SOURCE,
        )

    out: dict[str, Any] = {}
    root_vals = dict(raw_tree.get("", ({}, None))[0]) if "" in raw_tree else {}  # type: ignore[arg-type]

    if "PolicyJson" in root_vals:
        raw_json = root_vals.pop("PolicyJson")
        if not isinstance(raw_json, str):
            raise PolicySyntaxError(
                "HKLM PolicyJson value must be a REG_SZ JSON string",
                policy_source=WINDOWS_HKLM_POLICY_SOURCE,
            )
        try:
            parsed_base = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise PolicySyntaxError(
                f"Malformed JSON in HKLM PolicyJson: {exc}",
                policy_source=WINDOWS_HKLM_POLICY_SOURCE,
            ) from exc
        if not isinstance(parsed_base, dict):
            raise PolicySyntaxError(
                "HKLM PolicyJson must decode to a JSON object",
                policy_source=WINDOWS_HKLM_POLICY_SOURCE,
            )
        out.update(parsed_base)

    for k, v in root_vals.items():
        if k == "config_overrides" and isinstance(v, str):
            try:
                out[k] = json.loads(v)
            except json.JSONDecodeError as exc:
                raise PolicySyntaxError(
                    f"Malformed JSON in HKLM config_overrides: {exc}",
                    policy_source=WINDOWS_HKLM_POLICY_SOURCE,
                ) from exc
        elif k in _BOOL_REGISTRY_KEYS and isinstance(v, int) and not isinstance(v, bool):
            if v not in (0, 1):
                raise PolicySchemaError(
                    f"Invalid DWORD {v!r} for boolean policy {k!r} in HKLM (must be 0 or 1)",
                    policy_source=WINDOWS_HKLM_POLICY_SOURCE,
                )
            out[k] = bool(v)
        elif k in _FLOAT_REGISTRY_KEYS and isinstance(v, str):
            try:
                out[k] = float(v)
            except ValueError as exc:
                raise PolicySchemaError(
                    f"Invalid float string {v!r} for {k!r} in HKLM",
                    policy_source=WINDOWS_HKLM_POLICY_SOURCE,
                ) from exc
        else:
            out[k] = v

    for sub_name, (sub_vals, _) in raw_tree.items():
        if not sub_name:
            continue
        ordered_items = sorted(
            sub_vals.items(),
            key=lambda kv: (0, int(kv[0])) if str(kv[0]).isdigit() else (1, str(kv[0])),
        )
        out[sub_name] = [val for _, val in ordered_items]

    return out


def _canonical_policy_hash(policy: AdminPolicy) -> str:
    payload = json.dumps(policy.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _merge_policy_dicts(lower: Mapping[str, Any], higher: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(lower)
    low_ov = dict(lower.get("config_overrides") or {}) if isinstance(lower.get("config_overrides"), Mapping) else {}
    high_ov = dict(higher.get("config_overrides") or {}) if isinstance(higher.get("config_overrides"), Mapping) else {}
    merged.update(higher)
    if low_ov or high_ov:
        combined_ov = dict(low_ov)
        combined_ov.update(high_ov)
        merged["config_overrides"] = combined_ov
    return merged


class OSPolicySourceAdapter(PolicySourcePort):
    """Cross-platform PolicySourcePort loading mandatory OS stores and safe recommended files."""

    def __init__(
        self,
        *,
        os_name: str | None = None,
        windows_registry_reader: Callable[[], dict[str, tuple[dict[str, Any], WindowsKeySecurityFacts]] | None] | None = None,
        linux_etc_policy_path: Path | None = None,
        macos_managed_plist_path: Path | None = None,
        macos_library_policy_path: Path | None = None,
        posix_stop_at: Path | None = None,
        posix_stat_fn: Callable[[Path, bool], PosixStatRecord] | None = None,
        posix_getxattr_fn: Callable[[Path, str], bytes | None] | None = None,
        app_root_policy_path: Path | None = None,
        code_root_path: Path | None = None,
        programdata_dir: Path | None = None,
        recommended_paths: Sequence[tuple[Path, str]] | None = None,
        admin_only_path_checker: Callable[[Path], tuple[bool, str]] | None = None,
        safe_for_current_user_checker: Callable[[Path], tuple[bool, str]] | None = None,
    ) -> None:
        self._os_name = os_name or platform.system()
        self._win_reader = windows_registry_reader or _read_live_windows_hklm_policy
        self._linux_etc_path = linux_etc_policy_path or Path("/etc/auto_apply/policies/policies.json")
        self._macos_plist_path = macos_managed_plist_path or Path(
            "/Library/Managed Preferences/org.autoapply.AutoApply.plist"
        )
        self._macos_library_path = macos_library_policy_path or Path(
            "/Library/Application Support/AutoApply/policies/policies.json"
        )
        self._posix_stop_at = posix_stop_at
        self._posix_stat_fn = posix_stat_fn
        self._posix_getxattr_fn = posix_getxattr_fn
        self._app_root_policy_path = app_root_policy_path
        self._code_root_path = code_root_path or _domain_config.APP_ROOT
        self._programdata_dir = programdata_dir or Path(r"C:\ProgramData")
        self._recommended_paths = recommended_paths
        self._admin_only_checker = admin_only_path_checker or check_path_admin_only_modifiable
        self._safe_user_checker = (
            safe_for_current_user_checker or check_recommended_file_safe_for_current_user
        )
        self.last_failure_statuses: tuple[PolicySourceStatus, ...] = ()

    @classmethod
    def from_static_policy(cls, policy: AdminPolicy | None) -> OSPolicySourceAdapter:
        """Build a deterministic in-memory PolicySourcePort for unit tests."""

        class _StaticAdapter(OSPolicySourceAdapter):
            def load_policy_bundle(self) -> PolicyBundle:
                if policy is None:
                    return PolicyBundle(mandatory=None, recommended=None)
                if policy.is_mandatory:
                    return PolicyBundle(
                        mandatory=policy,
                        recommended=None,
                        source_statuses=(
                            PolicySourceStatus(
                                source_id=policy.policy_source,
                                location=policy.policy_source,
                                tier="mandatory",
                                status="APPLIED",
                                stage_reached="validated",
                            ),
                        ),
                        mandatory_policy_hash=_canonical_policy_hash(policy),
                    )
                return PolicyBundle(
                    mandatory=None,
                    recommended=policy,
                    source_statuses=(
                        PolicySourceStatus(
                            source_id=policy.policy_source,
                            location=policy.policy_source,
                            tier="recommended",
                            status="APPLIED",
                            stage_reached="validated",
                        ),
                    ),
                )

        return _StaticAdapter(recommended_paths=())

    @staticmethod
    def _probe_path_presence(
        path: Path,
    ) -> tuple[Literal["present", "absent", "unreadable"], OSError | None]:
        """Probe whether *path* exists via ``os.lstat`` without swallowing EACCES.

        ``Path.exists()`` and ``Path.is_symlink()`` return ``False`` on
        ``PermissionError`` in Python 3.14+ and raise uncaught ``PermissionError``
        in Python <= 3.13. ``os.lstat`` consistently distinguishes genuinely
        missing paths (``ENOENT`` / ``ENOTDIR``) from permission or I/O barriers
        across every supported Python minor and operating system.
        """
        try:
            os.lstat(path)
            return "present", None
        except (FileNotFoundError, NotADirectoryError):
            return "absent", None
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                return "absent", None
            return "unreadable", exc

    def _stat_posix(self, path: Path, follow_symlinks: bool = True) -> PosixStatRecord:
        if self._posix_stat_fn is not None:
            return self._posix_stat_fn(path, follow_symlinks)
        st = os.stat(path) if follow_symlinks else os.lstat(path)
        return PosixStatRecord(
            uid=st.st_uid,
            gid=st.st_gid,
            mode=st.st_mode,
            is_symlink=(not follow_symlinks and os.path.islink(path)),
        )

    def _getxattr_posix(self, path: Path, attr: str) -> bytes | None:
        if self._posix_getxattr_fn is not None:
            return self._posix_getxattr_fn(path, attr)
        if hasattr(os, "getxattr"):
            try:
                return os.getxattr(path, attr)  # type: ignore[attr-defined]
            except OSError:
                return None
        return None

    def _verify_posix_mandatory_chain(
        self,
        target_file: Path,
        *,
        policy_source: str,
        allow_macos_stock_library_group: bool = False,
    ) -> None:
        chain: list[Path] = []
        cur = target_file
        stop = self._posix_stop_at
        while True:
            chain.append(cur)
            if stop is not None and cur == stop:
                break
            if cur.parent == cur:
                break
            cur = cur.parent
        chain.reverse()

        for comp in chain:
            try:
                lst = self._stat_posix(comp, False)
            except OSError as exc:
                raise PolicyPermissionError(
                    f"Cannot inspect mandatory policy path {target_file} (at {comp}): {exc}",
                    policy_source=policy_source,
                ) from exc
            if lst.is_symlink and lst.uid != 0:
                raise PolicyPermissionError(
                    f"Refusing mandatory policy at {target_file}: non-root symlink "
                    f"at {comp} (uid={lst.uid})",
                    policy_source=policy_source,
                )
            try:
                st = self._stat_posix(comp, True)
            except OSError as exc:
                raise PolicyPermissionError(
                    f"Cannot inspect mandatory policy path {target_file} (at {comp}): {exc}",
                    policy_source=policy_source,
                ) from exc
            if st.uid != 0:
                raise PolicyPermissionError(
                    f"Refusing mandatory policy at {target_file}: path component "
                    f"{comp} is owned by uid={st.uid} (must be root uid=0)",
                    policy_source=policy_source,
                )
            if (st.mode & 0o002) != 0:
                raise PolicyPermissionError(
                    f"Refusing mandatory policy at {target_file}: path component "
                    f"{comp} is world-writable ({oct(st.mode & 0o777)})",
                    policy_source=policy_source,
                )
            if (st.mode & 0o020) != 0:
                is_stock_macos_lib = (
                    allow_macos_stock_library_group
                    and comp.name in {"Library", "Application Support"}
                    and st.gid in {0, 80}
                )
                if not is_stock_macos_lib:
                    raise PolicyPermissionError(
                        f"Refusing mandatory policy at {target_file}: path component "
                        f"{comp} is group-writable ({oct(st.mode & 0o777)}). "
                        f"Fix with 'sudo chmod go-w {comp}'.",
                        policy_source=policy_source,
                    )
            if self._os_name.lower().startswith("linux"):
                raw_acl = self._getxattr_posix(comp, "system.posix_acl_access")
                if raw_acl:
                    _verify_linux_posix_acl_no_extra_writers(comp, raw_acl, policy_source)

    def _default_recommended_candidates(self) -> tuple[tuple[Path, str], ...]:
        if self._recommended_paths is not None:
            return tuple(self._recommended_paths)
        os_low = self._os_name.lower()
        items: list[tuple[Path, str]] = []
        if os_low.startswith("win"):
            items.append((self._programdata_dir / "AutoApply" / "aa_policy.json", PROGRAMDATA_POLICY_SOURCE))
        elif os_low == "darwin":
            items.append(
                (
                    Path("/Library/Application Support/AutoApply/aa_policy.json"),
                    MACOS_APP_SUPPORT_REC_POLICY_SOURCE,
                )
            )
        else:
            items.append((Path("/etc/xdg/auto_apply/aa_policy.json"), XDG_SYSTEM_REC_POLICY_SOURCE))
            try:
                cfg_home = Path.home() / ".config"
                items.append((cfg_home / "auto_apply" / "aa_policy.json", USER_CONFIG_POLICY_SOURCE))
            except Exception:
                pass
        return tuple(items)

    def load_policy_bundle(self) -> PolicyBundle:
        statuses: list[PolicySourceStatus] = []
        ignored_unknown: list[UnknownPolicyKeyRecord] = []
        demoted_notices: list[str] = []
        limitation_notes: list[str] = []

        mandatory_dict: dict[str, Any] | None = None
        mandatory_source: str | None = None
        rec_merged_dict: dict[str, Any] = {}
        rec_last_source: str | None = None

        def _fail_mandatory(
            source_id: str,
            location: str,
            stage: str,
            exc: PolicyBootstrapError,
        ) -> None:
            statuses.append(
                PolicySourceStatus(
                    source_id=source_id,
                    location=location,
                    tier="mandatory",
                    status="REFUSED",
                    stage_reached=stage,
                    detail=str(exc),
                )
            )
            self.last_failure_statuses = tuple(statuses)
            raise exc

        os_low = self._os_name.lower()

        # ── 1. OS-native mandatory store(s) ──────────────────────────────────
        if os_low.startswith("win"):
            loc = r"HKLM\SOFTWARE\Policies\AutoApply"
            try:
                raw_tree = self._win_reader()
            except PolicyBootstrapError as exc:
                _fail_mandatory(WINDOWS_HKLM_POLICY_SOURCE, loc, "open_registry", exc)
            if raw_tree is None:
                statuses.append(
                    PolicySourceStatus(
                        source_id=WINDOWS_HKLM_POLICY_SOURCE,
                        location=loc,
                        tier="mandatory",
                        status="NONE",
                        stage_reached="checked_absent",
                    )
                )
            else:
                try:
                    coerced = _coerce_windows_registry_tree(raw_tree)
                except PolicyPermissionError as exc:
                    _fail_mandatory(WINDOWS_HKLM_POLICY_SOURCE, loc, "dacl_verification", exc)
                except PolicySyntaxError as exc:
                    _fail_mandatory(WINDOWS_HKLM_POLICY_SOURCE, loc, "syntax_parse", exc)
                except PolicySchemaError as exc:
                    _fail_mandatory(WINDOWS_HKLM_POLICY_SOURCE, loc, "schema_validation", exc)
                try:
                    validated = validate_policy_mapping(
                        coerced,
                        enforcement_tier="mandatory",
                        policy_source=WINDOWS_HKLM_POLICY_SOURCE,
                    )
                except PolicyBootstrapError as exc:
                    _fail_mandatory(WINDOWS_HKLM_POLICY_SOURCE, loc, "schema_validation", exc)
                mandatory_dict = dict(validated.cleaned_fields)
                mandatory_source = WINDOWS_HKLM_POLICY_SOURCE
                ignored_unknown.extend(validated.ignored_unknown_keys)
                statuses.append(
                    PolicySourceStatus(
                        source_id=WINDOWS_HKLM_POLICY_SOURCE,
                        location=loc,
                        tier="mandatory",
                        status="APPLIED",
                        stage_reached="validated",
                    )
                )

        elif os_low == "darwin":
            limitation_notes.append(
                "macOS note: POSIX root ownership and mode bits are verified at load time; "
                "Darwin extended ACLs (chmod +a) are not inspected by Python's standard library."
            )
            # 1a. Lasting non-MDM store: /Library/Application Support/AutoApply/policies/policies.json
            lib_path = self._macos_library_path
            lib_state, lib_probe_exc = self._probe_path_presence(lib_path)
            if lib_state == "absent":
                statuses.append(
                    PolicySourceStatus(
                        source_id=MACOS_LIBRARY_POLICY_SOURCE,
                        location=str(lib_path),
                        tier="mandatory",
                        status="NONE",
                        stage_reached="checked_absent",
                    )
                )
            elif lib_state == "unreadable":
                _fail_mandatory(
                    MACOS_LIBRARY_POLICY_SOURCE,
                    str(lib_path),
                    "existence_check",
                    PolicyPermissionError(
                        f"Cannot check mandatory policy at {lib_path}: {lib_probe_exc}",
                        policy_source=MACOS_LIBRARY_POLICY_SOURCE,
                    ),
                )
            else:
                try:
                    self._verify_posix_mandatory_chain(
                        lib_path,
                        policy_source=MACOS_LIBRARY_POLICY_SOURCE,
                        allow_macos_stock_library_group=True,
                    )
                except PolicyBootstrapError as exc:
                    _fail_mandatory(MACOS_LIBRARY_POLICY_SOURCE, str(lib_path), "posix_permissions", exc)
                try:
                    raw_lib_bytes = lib_path.read_bytes()
                except OSError as exc:
                    _fail_mandatory(
                        MACOS_LIBRARY_POLICY_SOURCE,
                        str(lib_path),
                        "read_policy",
                        PolicyPermissionError(
                            f"Cannot read mandatory policy file {lib_path}: {exc}",
                            policy_source=MACOS_LIBRARY_POLICY_SOURCE,
                        ),
                    )
                try:
                    raw_lib = json.loads(raw_lib_bytes.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    _fail_mandatory(
                        MACOS_LIBRARY_POLICY_SOURCE,
                        str(lib_path),
                        "syntax_parse",
                        PolicySyntaxError(
                            f"Malformed JSON in {lib_path}: {exc}",
                            policy_source=MACOS_LIBRARY_POLICY_SOURCE,
                        ),
                    )
                raw_m, raw_r = self._split_mandatory_recommended_sections(
                    raw_lib, MACOS_LIBRARY_POLICY_SOURCE
                )
                try:
                    val_lib = validate_policy_mapping(
                        raw_m,
                        enforcement_tier="mandatory",
                        policy_source=MACOS_LIBRARY_POLICY_SOURCE,
                    )
                except PolicyBootstrapError as exc:
                    _fail_mandatory(MACOS_LIBRARY_POLICY_SOURCE, str(lib_path), "schema_validation", exc)
                mandatory_dict = dict(val_lib.cleaned_fields)
                mandatory_source = MACOS_LIBRARY_POLICY_SOURCE
                ignored_unknown.extend(val_lib.ignored_unknown_keys)
                if raw_r is not None:
                    self._merge_recommended_dict(
                        raw_r,
                        MACOS_LIBRARY_POLICY_SOURCE,
                        str(lib_path),
                        rec_merged_dict,
                        statuses,
                        record_status=False,
                    )
                    rec_last_source = MACOS_LIBRARY_POLICY_SOURCE
                statuses.append(
                    PolicySourceStatus(
                        source_id=MACOS_LIBRARY_POLICY_SOURCE,
                        location=str(lib_path),
                        tier="mandatory",
                        status="APPLIED",
                        stage_reached="validated",
                    )
                )

            # 1b. MDM Managed Preferences plist (higher precedence than lasting JSON on collision):
            plist_path = self._macos_plist_path
            plist_state, plist_probe_exc = self._probe_path_presence(plist_path)
            if plist_state == "absent":
                statuses.append(
                    PolicySourceStatus(
                        source_id=MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        location=str(plist_path),
                        tier="mandatory",
                        status="NONE",
                        stage_reached="checked_absent",
                    )
                )
            elif plist_state == "unreadable":
                _fail_mandatory(
                    MACOS_MANAGED_PREFS_POLICY_SOURCE,
                    str(plist_path),
                    "existence_check",
                    PolicyPermissionError(
                        f"Cannot check mandatory policy at {plist_path}: {plist_probe_exc}",
                        policy_source=MACOS_MANAGED_PREFS_POLICY_SOURCE,
                    ),
                )
            else:
                try:
                    self._verify_posix_mandatory_chain(
                        plist_path,
                        policy_source=MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        allow_macos_stock_library_group=True,
                    )
                except PolicyBootstrapError as exc:
                    _fail_mandatory(
                        MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        str(plist_path),
                        "posix_permissions",
                        exc,
                    )
                try:
                    raw_plist_bytes = plist_path.read_bytes()
                except OSError as exc:
                    _fail_mandatory(
                        MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        str(plist_path),
                        "read_policy",
                        PolicyPermissionError(
                            f"Cannot read mandatory policy file {plist_path}: {exc}",
                            policy_source=MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        ),
                    )
                try:
                    raw_plist = plistlib.loads(raw_plist_bytes)
                except Exception as exc:
                    _fail_mandatory(
                        MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        str(plist_path),
                        "syntax_parse",
                        PolicySyntaxError(
                            f"Malformed plist in {plist_path}: {exc}",
                            policy_source=MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        ),
                    )
                try:
                    val_plist = validate_policy_mapping(
                        raw_plist,
                        enforcement_tier="mandatory",
                        policy_source=MACOS_MANAGED_PREFS_POLICY_SOURCE,
                    )
                except PolicyBootstrapError as exc:
                    _fail_mandatory(
                        MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        str(plist_path),
                        "schema_validation",
                        exc,
                    )
                if mandatory_dict is None:
                    mandatory_dict = dict(val_plist.cleaned_fields)
                else:
                    mandatory_dict = _merge_policy_dicts(
                        mandatory_dict, val_plist.cleaned_fields
                    )
                mandatory_source = MACOS_MANAGED_PREFS_POLICY_SOURCE
                mandatory_dict["policy_source"] = MACOS_MANAGED_PREFS_POLICY_SOURCE
                ignored_unknown.extend(val_plist.ignored_unknown_keys)
                statuses.append(
                    PolicySourceStatus(
                        source_id=MACOS_MANAGED_PREFS_POLICY_SOURCE,
                        location=str(plist_path),
                        tier="mandatory",
                        status="APPLIED",
                        stage_reached="validated",
                    )
                )

        else:
            # Linux / POSIX mandatory store: /etc/auto_apply/policies/policies.json
            etc_path = self._linux_etc_path
            etc_state, etc_probe_exc = self._probe_path_presence(etc_path)
            if etc_state == "absent":
                statuses.append(
                    PolicySourceStatus(
                        source_id=LINUX_ETC_POLICY_SOURCE,
                        location=str(etc_path),
                        tier="mandatory",
                        status="NONE",
                        stage_reached="checked_absent",
                    )
                )
            elif etc_state == "unreadable":
                _fail_mandatory(
                    LINUX_ETC_POLICY_SOURCE,
                    str(etc_path),
                    "existence_check",
                    PolicyPermissionError(
                        f"Cannot check mandatory policy at {etc_path}: {etc_probe_exc}",
                        policy_source=LINUX_ETC_POLICY_SOURCE,
                    ),
                )
            else:
                try:
                    self._verify_posix_mandatory_chain(
                        etc_path,
                        policy_source=LINUX_ETC_POLICY_SOURCE,
                    )
                except PolicyBootstrapError as exc:
                    _fail_mandatory(LINUX_ETC_POLICY_SOURCE, str(etc_path), "posix_permissions", exc)
                try:
                    raw_etc_text = etc_path.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    _fail_mandatory(
                        LINUX_ETC_POLICY_SOURCE,
                        str(etc_path),
                        "syntax_parse",
                        PolicySyntaxError(
                            f"Malformed UTF-8 JSON in {etc_path}: {exc}",
                            policy_source=LINUX_ETC_POLICY_SOURCE,
                        ),
                    )
                except OSError as exc:
                    _fail_mandatory(
                        LINUX_ETC_POLICY_SOURCE,
                        str(etc_path),
                        "read_policy",
                        PolicyPermissionError(
                            f"Cannot read mandatory policy file {etc_path}: {exc}",
                            policy_source=LINUX_ETC_POLICY_SOURCE,
                        ),
                    )
                try:
                    raw_etc = json.loads(raw_etc_text)
                except json.JSONDecodeError as exc:
                    _fail_mandatory(
                        LINUX_ETC_POLICY_SOURCE,
                        str(etc_path),
                        "syntax_parse",
                        PolicySyntaxError(
                            f"Malformed JSON in {etc_path}: {exc}",
                            policy_source=LINUX_ETC_POLICY_SOURCE,
                        ),
                    )
                raw_m, raw_r = self._split_mandatory_recommended_sections(
                    raw_etc, LINUX_ETC_POLICY_SOURCE
                )
                try:
                    val_etc = validate_policy_mapping(
                        raw_m,
                        enforcement_tier="mandatory",
                        policy_source=LINUX_ETC_POLICY_SOURCE,
                    )
                except PolicyBootstrapError as exc:
                    _fail_mandatory(LINUX_ETC_POLICY_SOURCE, str(etc_path), "schema_validation", exc)
                mandatory_dict = dict(val_etc.cleaned_fields)
                mandatory_source = LINUX_ETC_POLICY_SOURCE
                ignored_unknown.extend(val_etc.ignored_unknown_keys)
                if raw_r is not None:
                    if self._merge_recommended_dict(
                        raw_r,
                        LINUX_ETC_POLICY_SOURCE,
                        str(etc_path),
                        rec_merged_dict,
                        statuses,
                        record_status=False,
                    ):
                        rec_last_source = LINUX_ETC_POLICY_SOURCE
                statuses.append(
                    PolicySourceStatus(
                        source_id=LINUX_ETC_POLICY_SOURCE,
                        location=str(etc_path),
                        tier="mandatory",
                        status="APPLIED",
                        stage_reached="validated",
                    )
                )

        # ── 2. Shared & user recommended policy files (anti-planting checked) ─
        for rec_path, rec_source in self._default_recommended_candidates():
            rec_state, rec_probe_exc = self._probe_path_presence(rec_path)
            if rec_state == "absent":
                statuses.append(
                    PolicySourceStatus(
                        source_id=rec_source,
                        location=str(rec_path),
                        tier="recommended",
                        status="NONE",
                        stage_reached="checked_absent",
                    )
                )
                continue
            if rec_state == "unreadable":
                rec_unreadable_notice = (
                    f"Suggested policy location {rec_path} could not be checked "
                    f"({rec_probe_exc}); continuing without it."
                )
                demoted_notices.append(rec_unreadable_notice)
                logger.warning("%s", rec_unreadable_notice)
                statuses.append(
                    PolicySourceStatus(
                        source_id=rec_source,
                        location=str(rec_path),
                        tier="recommended",
                        status="UNREADABLE",
                        stage_reached="existence_check",
                        detail=str(rec_probe_exc),
                    )
                )
                continue
            trusted, reason = self._safe_user_checker(rec_path)
            if not trusted:
                logger.warning(
                    "Ignoring untrusted recommended policy file %s: %s",
                    rec_path,
                    reason,
                )
                statuses.append(
                    PolicySourceStatus(
                        source_id=rec_source,
                        location=str(rec_path),
                        tier="recommended",
                        status="IGNORED_UNTRUSTED",
                        stage_reached="anti_planting_check",
                        detail=reason,
                    )
                )
                continue
            try:
                raw_rec_text = rec_path.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                logger.warning(
                    "Ignoring malformed recommended policy file %s: %s",
                    rec_path,
                    exc,
                )
                statuses.append(
                    PolicySourceStatus(
                        source_id=rec_source,
                        location=str(rec_path),
                        tier="recommended",
                        status="ERROR",
                        stage_reached="syntax_parse",
                        detail=str(exc),
                    )
                )
                continue
            except OSError as exc:
                rec_read_notice = (
                    f"Suggested policy file {rec_path} could not be read "
                    f"({exc}); continuing without it."
                )
                demoted_notices.append(rec_read_notice)
                logger.warning("%s", rec_read_notice)
                statuses.append(
                    PolicySourceStatus(
                        source_id=rec_source,
                        location=str(rec_path),
                        tier="recommended",
                        status="UNREADABLE",
                        stage_reached="read_policy",
                        detail=str(exc),
                    )
                )
                continue
            try:
                raw_rec_obj = json.loads(raw_rec_text)
            except Exception as exc:
                logger.warning(
                    "Ignoring malformed recommended policy file %s: %s",
                    rec_path,
                    exc,
                )
                statuses.append(
                    PolicySourceStatus(
                        source_id=rec_source,
                        location=str(rec_path),
                        tier="recommended",
                        status="ERROR",
                        stage_reached="syntax_parse",
                        detail=str(exc),
                    )
                )
                continue
            if self._merge_recommended_dict(
                raw_rec_obj,
                rec_source,
                str(rec_path),
                rec_merged_dict,
                statuses,
                record_status=True,
            ):
                rec_last_source = rec_source

        # ── 3. Application-folder <APP_ROOT>/aa_policy.json ──
        app_pol_path = (
            self._app_root_policy_path
            if self._app_root_policy_path is not None
            else (_domain_config.APP_ROOT / "aa_policy.json")
        )
        app_state, app_probe_exc = self._probe_path_presence(app_pol_path)
        if app_state == "unreadable":
            dir_admin, dir_reason = self._admin_only_checker(app_pol_path.parent)
            code_admin, code_reason = self._admin_only_checker(self._code_root_path)
            parent_uninspectable = "stat failed" in dir_reason or "could not verify" in dir_reason
            if (dir_admin and code_admin) or parent_uninspectable:
                _fail_mandatory(
                    ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                    str(app_pol_path),
                    "existence_check",
                    PolicyPermissionError(
                        f"Cannot check mandatory policy at {app_pol_path}: {app_probe_exc}",
                        policy_source=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                    ),
                )
            app_unreadable_notice = (
                f"Suggested application-folder policy {app_pol_path} could not be checked "
                f"({app_probe_exc}); continuing without it."
            )
            demoted_notices.append(app_unreadable_notice)
            logger.warning("%s", app_unreadable_notice)
            statuses.append(
                PolicySourceStatus(
                    source_id=UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                    location=str(app_pol_path),
                    tier="recommended",
                    status="UNREADABLE",
                    stage_reached="existence_check",
                    detail=str(app_probe_exc),
                )
            )
        elif app_state == "present":
            file_admin, file_reason = self._admin_only_checker(app_pol_path)
            dir_admin, dir_reason = self._admin_only_checker(app_pol_path.parent)
            code_admin, code_reason = self._admin_only_checker(self._code_root_path)
            file_uninspectable = "stat failed" in file_reason or "could not verify" in file_reason
            if dir_admin and code_admin and not file_admin and file_uninspectable:
                _fail_mandatory(
                    ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                    str(app_pol_path),
                    "read_policy",
                    PolicyPermissionError(
                        f"Cannot inspect admin-protected mandatory policy file {app_pol_path}: {file_reason}",
                        policy_source=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                    ),
                )
            all_admin_protected = file_admin and dir_admin and code_admin

            if all_admin_protected:
                try:
                    raw_app_text = app_pol_path.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    _fail_mandatory(
                        ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                        str(app_pol_path),
                        "syntax_parse",
                        PolicySyntaxError(
                            f"Malformed UTF-8 JSON in admin-protected {app_pol_path}: {exc}",
                            policy_source=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                        ),
                    )
                except OSError as exc:
                    _fail_mandatory(
                        ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                        str(app_pol_path),
                        "read_policy",
                        PolicyPermissionError(
                            f"Cannot read admin-protected mandatory policy file {app_pol_path}: {exc}",
                            policy_source=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                        ),
                    )
                try:
                    raw_app = json.loads(raw_app_text)
                except json.JSONDecodeError as exc:
                    _fail_mandatory(
                        ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                        str(app_pol_path),
                        "syntax_parse",
                        PolicySyntaxError(
                            f"Malformed JSON in admin-protected {app_pol_path}: {exc}",
                            policy_source=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                        ),
                    )
                if isinstance(raw_app, Mapping) and raw_app.get("enforcement_tier") == "recommended":
                    if self._merge_recommended_dict(
                        raw_app,
                        UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                        str(app_pol_path),
                        rec_merged_dict,
                        statuses,
                        record_status=True,
                    ):
                        rec_last_source = UNPROTECTED_APP_FOLDER_POLICY_SOURCE
                else:
                    try:
                        val_app = validate_policy_mapping(
                            raw_app,
                            enforcement_tier="mandatory",
                            policy_source=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                        )
                    except PolicyBootstrapError as exc:
                        _fail_mandatory(
                            ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                            str(app_pol_path),
                            "schema_validation",
                            exc,
                        )
                    if mandatory_dict is None:
                        mandatory_dict = dict(val_app.cleaned_fields)
                        mandatory_source = ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE
                    else:
                        # OS-native mandatory store outranks app-folder file on key collision
                        os_src = mandatory_source or WINDOWS_HKLM_POLICY_SOURCE
                        mandatory_dict = _merge_policy_dicts(
                            val_app.cleaned_fields, mandatory_dict
                        )
                        mandatory_dict["policy_source"] = os_src
                        mandatory_source = os_src
                    ignored_unknown.extend(val_app.ignored_unknown_keys)
                    statuses.append(
                        PolicySourceStatus(
                            source_id=ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
                            location=str(app_pol_path),
                            tier="mandatory",
                            status="APPLIED",
                            stage_reached="validated",
                        )
                    )
            else:
                non_admin_reason = (
                    file_reason if not file_admin else (dir_reason if not dir_admin else code_reason)
                )
                safe_user, user_reason = self._safe_user_checker(app_pol_path)
                if not safe_user:
                    logger.warning(
                        "Ignoring untrusted application-folder policy %s: %s",
                        app_pol_path,
                        user_reason,
                    )
                    statuses.append(
                        PolicySourceStatus(
                            source_id=UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                            location=str(app_pol_path),
                            tier="recommended",
                            status="IGNORED_UNTRUSTED",
                            stage_reached="anti_planting_check",
                            detail=user_reason,
                        )
                    )
                else:
                    try:
                        raw_app_rec_text = app_pol_path.read_text(encoding="utf-8")
                    except UnicodeDecodeError as exc:
                        logger.warning(
                            "Ignoring malformed application-folder policy %s: %s",
                            app_pol_path,
                            exc,
                        )
                        statuses.append(
                            PolicySourceStatus(
                                source_id=UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                                location=str(app_pol_path),
                                tier="recommended",
                                status="ERROR",
                                stage_reached="syntax_parse",
                                detail=str(exc),
                            )
                        )
                        raw_app_rec_text = None
                    except OSError as exc:
                        app_read_notice = (
                            f"Suggested application-folder policy {app_pol_path} could not be read "
                            f"({exc}); continuing without it."
                        )
                        demoted_notices.append(app_read_notice)
                        logger.warning("%s", app_read_notice)
                        statuses.append(
                            PolicySourceStatus(
                                source_id=UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                                location=str(app_pol_path),
                                tier="recommended",
                                status="UNREADABLE",
                                stage_reached="read_policy",
                                detail=str(exc),
                            )
                        )
                        raw_app_rec_text = None

                    if raw_app_rec_text is not None:
                        try:
                            raw_app_rec = json.loads(raw_app_rec_text)
                        except Exception as exc:
                            logger.warning(
                                "Ignoring malformed application-folder policy %s: %s",
                                app_pol_path,
                                exc,
                            )
                            statuses.append(
                                PolicySourceStatus(
                                    source_id=UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                                    location=str(app_pol_path),
                                    tier="recommended",
                                    status="ERROR",
                                    stage_reached="syntax_parse",
                                    detail=str(exc),
                                )
                            )
                        else:
                            wanted_rec = (
                                isinstance(raw_app_rec, Mapping)
                                and raw_app_rec.get("enforcement_tier") == "recommended"
                            )
                            ok = self._merge_recommended_dict(
                                raw_app_rec,
                                UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                                str(app_pol_path),
                                rec_merged_dict,
                                statuses,
                                record_status=wanted_rec,
                            )
                            if ok:
                                rec_last_source = UNPROTECTED_APP_FOLDER_POLICY_SOURCE
                                if not wanted_rec and isinstance(raw_app_rec, Mapping):
                                    affected = sorted(
                                        k
                                        for k, v in raw_app_rec.items()
                                        if v is not None
                                        and k
                                        not in {
                                            "$schema",
                                            "allow_unknown_future_keys",
                                            "created_at",
                                            "created_by",
                                            "enforcement_tier",
                                            "policy_source",
                                            "policy_version",
                                        }
                                    )
                                    store_hint = lasting_os_mandatory_store_hint(self._os_name)
                                    notice = (
                                        f"Policy file {app_pol_path} is writable by non-administrators "
                                        f"({non_admin_reason}) and was demoted to recommended defaults "
                                        f"(never mandatory locks). Affected settings: "
                                        f"{', '.join(affected) or 'none'}. For mandatory enforcement, "
                                        f"deploy policy in {store_hint}."
                                    )
                                    demoted_notices.append(notice)
                                    logger.warning("%s", notice)
                                    statuses.append(
                                        PolicySourceStatus(
                                            source_id=UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
                                            location=str(app_pol_path),
                                            tier="recommended",
                                            status="DEMOTED_TO_RECOMMENDED",
                                            stage_reached="validated_as_recommended",
                                            detail=non_admin_reason,
                                        )
                                    )

        mandatory_policy: AdminPolicy | None = None
        mandatory_hash: str | None = None
        if mandatory_dict is not None and mandatory_source is not None:
            mandatory_dict["enforcement_tier"] = "mandatory"
            mandatory_dict["policy_source"] = mandatory_source
            mandatory_policy = AdminPolicy(**mandatory_dict)
            mandatory_hash = _canonical_policy_hash(mandatory_policy)

        recommended_policy: AdminPolicy | None = None
        if rec_merged_dict and rec_last_source is not None:
            rec_merged_dict["enforcement_tier"] = "recommended"
            rec_merged_dict["policy_source"] = rec_last_source
            recommended_policy = AdminPolicy(**rec_merged_dict)

        self.last_failure_statuses = ()
        return PolicyBundle(
            mandatory=mandatory_policy,
            recommended=recommended_policy,
            source_statuses=tuple(statuses),
            ignored_unknown_keys=tuple(ignored_unknown),
            mandatory_policy_hash=mandatory_hash,
            demoted_notices=tuple(demoted_notices),
            limitation_notes=tuple(limitation_notes),
        )

    @staticmethod
    def _split_mandatory_recommended_sections(
        raw_obj: Any,
        policy_source: str,
    ) -> tuple[Any, Any]:
        if isinstance(raw_obj, Mapping) and (
            "mandatory" in raw_obj or "recommended" in raw_obj
        ):
            extra = set(raw_obj.keys()) - {"mandatory", "recommended", "$schema"}
            if not extra:
                m_sec = raw_obj.get("mandatory")
                r_sec = raw_obj.get("recommended")
                if m_sec is not None and not isinstance(m_sec, Mapping):
                    raise PolicySyntaxError(
                        f"'mandatory' section in {policy_source} must be an object",
                        policy_source=policy_source,
                    )
                return (m_sec if m_sec is not None else {}), r_sec
        return raw_obj, None

    @staticmethod
    def _merge_recommended_dict(
        raw_rec: Any,
        rec_source: str,
        location: str,
        target: dict[str, Any],
        statuses: list[PolicySourceStatus],
        *,
        record_status: bool,
    ) -> bool:
        try:
            validated = validate_policy_mapping(
                raw_rec,
                enforcement_tier="recommended",
                policy_source=rec_source,
            )
        except PolicyBootstrapError as exc:
            logger.warning(
                "Ignoring invalid recommended policy at %s: %s",
                location,
                exc,
            )
            statuses.append(
                PolicySourceStatus(
                    source_id=rec_source,
                    location=location,
                    tier="recommended",
                    status="ERROR",
                    stage_reached="schema_validation",
                    detail=str(exc),
                )
            )
            return False

        cleaned = dict(validated.cleaned_fields)
        for k, v in cleaned.items():
            if k in {"enforcement_tier", "policy_source"}:
                continue
            if k == "config_overrides" and isinstance(v, Mapping):
                cur_ov = dict(target.get("config_overrides") or {})
                cur_ov.update(v)
                target["config_overrides"] = cur_ov
            elif v is not None:
                target[k] = v
        if record_status:
            statuses.append(
                PolicySourceStatus(
                    source_id=rec_source,
                    location=location,
                    tier="recommended",
                    status="APPLIED",
                    stage_reached="validated",
                )
            )
        return True


__all__ = (
    "MANAGED_ROOT_REC_POLICY_SOURCE",
    "OSPolicySourceAdapter",
    "PosixStatRecord",
    "WindowsAceRecord",
    "WindowsKeySecurityFacts",
    "check_path_admin_only_modifiable",
    "check_recommended_file_safe_for_current_user",
    "verify_posix_recommended_file_trust",
    "verify_windows_registry_key_security",
)
