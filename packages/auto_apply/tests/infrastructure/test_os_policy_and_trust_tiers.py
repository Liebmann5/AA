"""Failing-first TEETH pins for OS-native policy stores, DACL/ACL allowlists,
anti-planting, recommended-never-locks, fail-closed validation, trust tiers,
--check-policy, lazy RuntimePaths, trusted manifest data discovery,
SE_AVOID_STATS='true', deterministic policy templates, force_humanization
decoupling, ExecutionContextProbe, HardwareInspector hooks, detector capture
year, and source-aware / '(default)' wording.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import plistlib
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]
_SRC_ROOT = _PKG_ROOT / "src"


def _posix_acl_bytes(entries: list[tuple[int, int, int]]) -> bytes:
    """Build Linux system.posix_acl_access xattr binary payload (version 2)."""
    buf = bytearray(struct.pack("<I", 2))
    for tag, perm, uid_or_gid in entries:
        buf.extend(struct.pack("<HHI", tag, perm, uid_or_gid))
    return bytes(buf)


def test_windows_hklm_mandatory_policy_loads_and_allowlists_only_admin_owner_and_write_sids() -> None:
    """TEETH: Windows HKLM\\SOFTWARE\\Policies\\AutoApply opens
    the 64-bit registry view, checks owner + DACL on the root key and every
    subkey, allows only SYSTEM / Administrators / TrustedInstaller to own or
    modify it (ignoring INHERIT_ONLY_ACE templates and permitting OWNER RIGHTS
    only when the owner is an allowlisted admin SID), and refuses with
    PolicyPermissionError (exit_code == 78) naming the offending principal and
    remediation steps when a single standard user SID has write access, the
    owner is non-admin, the DACL is missing, or an unknown ACE type appears.
    """
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        WindowsAceRecord,
        WindowsKeySecurityFacts,
        verify_windows_registry_key_security,
    )
    from auto_apply.domain.options.models import (
        POLICY_CONFLICT_EXIT_CODE,
        PolicyPermissionError,
    )

    # Valid stock Windows inherited DACL: SYSTEM + Administrators full control,
    # CREATOR OWNER inherit-only full control, Authenticated Users read-only,
    # OWNER RIGHTS write under SYSTEM owner.
    clean_facts = WindowsKeySecurityFacts(
        key_path=r"HKLM\SOFTWARE\Policies\AutoApply",
        owner_sid="S-1-5-18",
        dacl_present=True,
        dacl_is_null=False,
        aces=(
            WindowsAceRecord(ace_type=0x00, ace_flags=0x02, mask=0x000F003F, sid="S-1-5-18"),
            WindowsAceRecord(ace_type=0x00, ace_flags=0x02, mask=0x000F003F, sid="S-1-5-32-544"),
            WindowsAceRecord(ace_type=0x00, ace_flags=0x0A, mask=0x10000000, sid="S-1-3-0"),
            WindowsAceRecord(ace_type=0x00, ace_flags=0x02, mask=0x00020019, sid="S-1-5-11"),
            WindowsAceRecord(ace_type=0x00, ace_flags=0x02, mask=0x000F003F, sid="S-1-3-4"),
        ),
    )
    verify_windows_registry_key_security(clean_facts)

    # Single ordinary user's own SID granted KEY_SET_VALUE (0x0002) -> refused!
    single_user_write = WindowsKeySecurityFacts(
        key_path=r"HKLM\SOFTWARE\Policies\AutoApply",
        owner_sid="S-1-5-18",
        dacl_present=True,
        dacl_is_null=False,
        aces=(
            WindowsAceRecord(
                ace_type=0x00,
                ace_flags=0x00,
                mask=0x00020019 | 0x0002,
                sid="S-1-5-21-111111111-222222222-333333333-1001",
                account_name=r"LIBRARYPC\patron01",
            ),
        ),
    )
    with pytest.raises(PolicyPermissionError) as exc_info:
        verify_windows_registry_key_security(single_user_write)
    assert exc_info.value.exit_code == POLICY_CONFLICT_EXIT_CODE == 78
    assert "patron01" in str(exc_info.value)
    assert "Administrators" in str(exc_info.value)

    # Unexpected non-admin owner -> refused even if ACEs look clean!
    bad_owner = WindowsKeySecurityFacts(
        key_path=r"HKLM\SOFTWARE\Policies\AutoApply",
        owner_sid="S-1-5-21-111111111-222222222-333333333-1001",
        owner_name=r"LIBRARYPC\patron01",
        dacl_present=True,
        dacl_is_null=False,
        aces=(),
    )
    with pytest.raises(PolicyPermissionError) as owner_exc:
        verify_windows_registry_key_security(bad_owner)
    assert owner_exc.value.exit_code == 78

    # NULL DACL or unknown callback ACE type (0x09) -> refused!
    null_dacl = WindowsKeySecurityFacts(
        key_path=r"HKLM\SOFTWARE\Policies\AutoApply",
        owner_sid="S-1-5-18",
        dacl_present=True,
        dacl_is_null=True,
        aces=(),
    )
    with pytest.raises(PolicyPermissionError):
        verify_windows_registry_key_security(null_dacl)

    callback_ace = WindowsKeySecurityFacts(
        key_path=r"HKLM\SOFTWARE\Policies\AutoApply\blocked_domains",
        owner_sid="S-1-5-18",
        dacl_present=True,
        dacl_is_null=False,
        aces=(WindowsAceRecord(ace_type=0x09, ace_flags=0x00, mask=0x00020019, sid="S-1-5-11"),),
    )
    with pytest.raises(PolicyPermissionError):
        verify_windows_registry_key_security(callback_ace)

    # End-to-end Windows HKLM adapter load with ADMX numbered list subkey security check:
    fake_hklm = {
        "": (
            {"force_headless": 1, "max_applications_per_session": 12},
            clean_facts,
        ),
        "blocked_domains": (
            {"1": "lever.co", "2": "workday.com"},
            WindowsKeySecurityFacts(
                key_path=r"HKLM\SOFTWARE\Policies\AutoApply\blocked_domains",
                owner_sid="S-1-5-32-544",
                dacl_present=True,
                dacl_is_null=False,
                aces=clean_facts.aces,
            ),
        ),
    }
    adapter = OSPolicySourceAdapter(
        os_name="Windows",
        windows_registry_reader=lambda: fake_hklm,
        recommended_paths=(),
    )
    bundle = adapter.load_policy_bundle()
    assert bundle.mandatory is not None
    assert bundle.mandatory.is_mandatory is True
    assert bundle.mandatory.policy_source == "windows_hklm_registry"
    assert bundle.mandatory.force_headless is True
    assert bundle.mandatory.max_applications_per_session == 12
    assert bundle.mandatory.blocked_domains == ["lever.co", "workday.com"]


def test_linux_etc_mandatory_policy_enforces_root_ownership_022_no_symlinks_and_no_extra_posix_write_acls(
    tmp_path: Path,
) -> None:
    """TEETH: Linux /etc/auto_apply/policies/policies.json
    verifies every path component via lstat/stat (st_uid == 0, (st_mode & 0o022) == 0,
    no non-root symlinks) AND parses system.posix_acl_access xattrs so extra
    named user/group write grants (setfacl -m u:1000:rw) fail closed with exit 78.
    """
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        PosixStatRecord,
    )
    from auto_apply.domain.options.models import PolicyPermissionError

    etc_root = tmp_path / "etc"
    pol_dir = etc_root / "auto_apply" / "policies"
    pol_dir.mkdir(parents=True)
    pol_file = pol_dir / "policies.json"
    pol_file.write_text(
        json.dumps({"mandatory": {"disable_research_collection": True}, "recommended": {"max_applications_per_session": 10}}),
        encoding="utf-8",
    )

    stats: dict[Path, PosixStatRecord] = {}
    for p in (tmp_path, etc_root, etc_root / "auto_apply", pol_dir, pol_file):
        mode = 0o100644 if p == pol_file else 0o040755
        stats[p] = PosixStatRecord(uid=0, gid=0, mode=mode, is_symlink=False)

    xattrs: dict[Path, bytes] = {}
    adapter = OSPolicySourceAdapter(
        os_name="Linux",
        linux_etc_policy_path=pol_file,
        posix_stop_at=tmp_path,
        posix_stat_fn=lambda p, follow_symlinks=True: stats[p],
        posix_getxattr_fn=lambda p, attr: xattrs.get(p),
        recommended_paths=(),
    )
    bundle = adapter.load_policy_bundle()
    assert bundle.mandatory is not None
    assert bundle.mandatory.policy_source == "linux_etc_policies"
    assert bundle.mandatory.disable_research_collection is True
    assert bundle.recommended is not None
    assert bundle.recommended.is_mandatory is False
    assert bundle.recommended.max_applications_per_session == 10

    # Group-writable 0o664 -> exit 78
    stats[pol_file] = PosixStatRecord(uid=0, gid=0, mode=0o100664, is_symlink=False)
    with pytest.raises(PolicyPermissionError) as mode_exc:
        adapter.load_policy_bundle()
    assert mode_exc.value.exit_code == 78
    stats[pol_file] = PosixStatRecord(uid=0, gid=0, mode=0o100644, is_symlink=False)

    # Non-root symlink on ancestor -> exit 78
    stats[pol_dir] = PosixStatRecord(uid=1000, gid=1000, mode=0o120777, is_symlink=True)
    with pytest.raises(PolicyPermissionError) as sym_exc:
        adapter.load_policy_bundle()
    assert sym_exc.value.exit_code == 78
    stats[pol_dir] = PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False)

    # POSIX extended ACL granting ACL_USER (tag=0x02) write (perm=0x02) to uid 1000 -> exit 78!
    xattrs[pol_file] = _posix_acl_bytes(
        [
            (0x01, 0x06, 0xFFFFFFFF),  # ACL_USER_OBJ rw-
            (0x02, 0x06, 1000),        # ACL_USER uid=1000 rw- (setfacl write!)
            (0x10, 0x06, 0xFFFFFFFF),  # ACL_MASK rw-
            (0x20, 0x04, 0xFFFFFFFF),  # ACL_OTHER r--
        ]
    )
    with pytest.raises(PolicyPermissionError) as acl_exc:
        adapter.load_policy_bundle()
    assert acl_exc.value.exit_code == 78
    assert "ACL" in str(acl_exc.value) or "1000" in str(acl_exc.value)


def test_macos_managed_preferences_and_lasting_library_policies_load_and_enforce_root_permissions(
    tmp_path: Path,
) -> None:
    """TEETH: macOS supports BOTH MDM
    /Library/Managed Preferences/org.autoapply.AutoApply.plist AND a lasting
    reboot-safe /Library/Application Support/AutoApply/policies/policies.json
    store for unmanaged Macs, enforces root ownership + non-022 modes (allowing
    stock macOS /Library wheel/admin gid 0/80 ancestor bits), gives MDM
    precedence on collision, and discloses that Darwin extended ACLs are not checked.
    """
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        PosixStatRecord,
    )

    lib_dir = tmp_path / "Library"
    mdm_dir = lib_dir / "Managed Preferences"
    lasting_dir = lib_dir / "Application Support" / "AutoApply" / "policies"
    mdm_dir.mkdir(parents=True)
    lasting_dir.mkdir(parents=True)

    plist_path = mdm_dir / "org.autoapply.AutoApply.plist"
    lasting_path = lasting_dir / "policies.json"
    lasting_path.write_text(
        json.dumps({"force_headless": True, "daily_application_limit": 20}),
        encoding="utf-8",
    )

    stats: dict[Path, PosixStatRecord] = {
        tmp_path: PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False),
        lib_dir: PosixStatRecord(uid=0, gid=0, mode=0o040775, is_symlink=False),
        lib_dir / "Application Support": PosixStatRecord(uid=0, gid=80, mode=0o040775, is_symlink=False),
        lib_dir / "Application Support" / "AutoApply": PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False),
        lasting_dir: PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False),
        lasting_path: PosixStatRecord(uid=0, gid=0, mode=0o100644, is_symlink=False),
        mdm_dir: PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False),
        plist_path: PosixStatRecord(uid=0, gid=0, mode=0o100644, is_symlink=False),
    }

    # Without MDM plist (or after reboot clears Managed Preferences), lasting store enforces mandatory locks:
    adapter_no_mdm = OSPolicySourceAdapter(
        os_name="Darwin",
        macos_managed_plist_path=plist_path,
        macos_library_policy_path=lasting_path,
        posix_stop_at=tmp_path,
        posix_stat_fn=lambda p, follow_symlinks=True: stats[p],
        recommended_paths=(),
    )
    bundle_lasting = adapter_no_mdm.load_policy_bundle()
    assert bundle_lasting.mandatory is not None
    assert bundle_lasting.mandatory.is_mandatory is True
    assert bundle_lasting.mandatory.policy_source == "macos_library_policies"
    assert bundle_lasting.mandatory.force_headless is True
    assert bundle_lasting.mandatory.daily_application_limit == 20
    assert any("extended ACL" in note for note in bundle_lasting.limitation_notes)

    # When MDM plist is also present, MDM wins on key collision while keeping non-colliding lasting locks:
    plist_path.write_bytes(plistlib.dumps({"daily_application_limit": 8}))
    bundle_both = adapter_no_mdm.load_policy_bundle()
    assert bundle_both.mandatory is not None
    assert bundle_both.mandatory.policy_source == "macos_managed_preferences"
    assert bundle_both.mandatory.daily_application_limit == 8
    assert bundle_both.mandatory.force_headless is True


def test_app_folder_policy_locks_only_when_file_dir_and_code_are_admin_protected_and_warns_when_demoted(
    tmp_path: Path,
) -> None:
    """TEETH: <APP_ROOT>/aa_policy.json enforces
    mandatory locks ONLY when the file, <APP_ROOT>, and AA's code root are
    verified admin-only writable; user-writable or FAT/exFAT copies demote to
    recommended with a once-per-run warning naming affected keys and the OS
    mandatory store; spoofed 'policy_source' inside JSON is always ignored.
    """
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
    )

    app_root = tmp_path / "app"
    code_root = tmp_path / "code"
    app_root.mkdir()
    code_root.mkdir()
    pol_file = app_root / "aa_policy.json"
    pol_file.write_text(
        json.dumps(
            {
                "disable_research_collection": True,
                "force_headless": True,
                "policy_source": "windows_hklm_registry",
                "enforcement_tier": "mandatory",
            }
        ),
        encoding="utf-8",
    )

    # Case 1: User-writable app folder -> NEVER mandatory; demoted to recommended with warning; spoofed source stripped!
    user_adapter = OSPolicySourceAdapter(
        os_name="Windows",
        windows_registry_reader=lambda: None,
        app_root_policy_path=pol_file,
        code_root_path=code_root,
        admin_only_path_checker=lambda p: (False, "writable by current standard user"),
        safe_for_current_user_checker=lambda p: (True, "owned by current user"),
        recommended_paths=(),
    )
    demoted_bundle = user_adapter.load_policy_bundle()
    assert demoted_bundle.mandatory is None
    assert demoted_bundle.recommended is not None
    assert demoted_bundle.recommended.is_mandatory is False
    assert demoted_bundle.recommended.policy_source != "windows_hklm_registry"
    assert len(demoted_bundle.demoted_notices) == 1
    notice = demoted_bundle.demoted_notices[0]
    assert "disable_research_collection" in notice
    assert "HKLM" in notice

    # Case 2: Admin-protected file + app_root + code_root -> mandatory lock preserved, real source recorded!
    admin_adapter = OSPolicySourceAdapter(
        os_name="Windows",
        windows_registry_reader=lambda: None,
        app_root_policy_path=pol_file,
        code_root_path=code_root,
        admin_only_path_checker=lambda p: (True, "NTFS Administrators/SYSTEM only"),
        safe_for_current_user_checker=lambda p: (True, "admin-owned"),
        recommended_paths=(),
    )
    locked_bundle = admin_adapter.load_policy_bundle()
    assert locked_bundle.mandatory is not None
    assert locked_bundle.mandatory.is_mandatory is True
    assert locked_bundle.mandatory.policy_source == "app_folder_policy_file_admin_protected"
    assert locked_bundle.mandatory.disable_research_collection is True
    assert not locked_bundle.demoted_notices


def test_recommended_policy_rejects_files_plantable_by_other_standard_users_and_supports_linux_upg(
    tmp_path: Path,
) -> None:
    """TEETH: Recommended policy files writable or replaceable by
    another ordinary user (e.g. C:\\ProgramData writable by BUILTIN\\Users or
    multi-member POSIX group) are ignored with IGNORED_UNTRUSTED status without
    halting startup, while Linux User Private Groups (single-member group == user)
    pass cleanly.
    """
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        PosixStatRecord,
        verify_posix_recommended_file_trust,
    )

    planted_dir = tmp_path / "ProgramData" / "AutoApply"
    planted_dir.mkdir(parents=True)
    planted_file = planted_dir / "aa_policy.json"
    planted_file.write_text(json.dumps({"max_applications_per_session": 1}), encoding="utf-8")

    adapter = OSPolicySourceAdapter(
        os_name="Windows",
        windows_registry_reader=lambda: None,
        recommended_paths=((planted_file, "programdata_policy_file"),),
        safe_for_current_user_checker=lambda p: (
            False,
            r"parent folder writable by BUILTIN\Users (cross-user planting risk)",
        ),
    )
    bundle = adapter.load_policy_bundle()
    assert bundle.mandatory is None
    assert bundle.recommended is None
    assert any(
        s.status == "IGNORED_UNTRUSTED" and "planting" in (s.detail or "")
        for s in bundle.source_statuses
    )

    # Linux User Private Group (uid=1000 'alice', gid=1000 'alice' with members=(), mode 0664) -> trusted!
    upg_dir = tmp_path / "alice_cfg"
    upg_dir.mkdir()
    upg_file = upg_dir / "aa_policy.json"
    upg_file.write_text("{}", encoding="utf-8")
    upg_stats = {
        upg_dir: PosixStatRecord(uid=1000, gid=1000, mode=0o040775, is_symlink=False),
        upg_file: PosixStatRecord(uid=1000, gid=1000, mode=0o100664, is_symlink=False),
    }
    ok, reason = verify_posix_recommended_file_trust(
        upg_file,
        current_uid=1000,
        current_username="alice",
        stat_fn=lambda p, follow_symlinks=True: upg_stats[p],
        group_lookup_fn=lambda gid: ("alice", ()),
    )
    assert ok is True, reason

    # Shared group 'staff' with bob in members and mode 0664 -> rejected!
    ok_shared, reason_shared = verify_posix_recommended_file_trust(
        upg_file,
        current_uid=1000,
        current_username="alice",
        stat_fn=lambda p, follow_symlinks=True: upg_stats[p],
        group_lookup_fn=lambda gid: ("staff", ("alice", "bob")),
    )
    assert ok_shared is False
    assert "staff" in reason_shared


def test_recommended_policy_never_locks_clamps_blocks_or_greys_out_and_reports_every_key_outcome() -> None:
    """TEETH: Verify recommended tier never acts as a lock:
    a recommended policy setting force_headless=True, max_applications_per_session=3,
    daily_application_limit=4, min_action_delay_seconds=3.0,
    disable_research_collection=True, and allowed_browsers=['firefox'] against a
    stored profile with headless_mode=False, max_applications_per_session=20,
    daily_application_limit=40, min_action_delay_ms=2000, and
    enable_research_collection=True leaves every stored profile choice intact,
    keeps research enabled, keeps Chrome/Edge usable (ordering Firefox first as
    a preference only), reports get_admin_policy() as None, records explicit
    APPLIED / OVERRIDDEN_BY_PROFILE / NOT_APPLIED outcomes, and seeds new profiles.
    """
    from auto_apply.adapters.secondary.security.policy_enforcement import PolicyEnforcement
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.policy_resolver import (
        PolicyResolver,
        seed_profile_defaults_from_recommended,
    )

    rec = AdminPolicy(
        force_headless=True,
        max_applications_per_session=3,
        daily_application_limit=4,
        min_action_delay_seconds=3.0,
        disable_research_collection=True,
        allowed_browsers=["firefox"],
        enforcement_tier="recommended",
        policy_source="programdata_policy_file",
    )
    assert rec.is_mandatory is False
    assert rec.is_field_locked("headless_mode") is False
    assert rec.is_browser_allowed("chrome") is True
    assert rec.is_tool_blocked("undetected_chromedriver") is False

    stored_profile_settings = {
        "headless_mode": False,
        "max_applications_per_session": 20,
        "daily_application_limit": 40,
        "min_action_delay_ms": 2000,
        "enable_research_collection": True,
    }
    resolved = PolicyResolver.resolve(
        user_settings=stored_profile_settings,
        admin_policy=None,
        recommended_policy=rec,
    )
    eff = resolved.effective_config
    assert eff["headless_mode"] is False
    assert eff["max_applications_per_session"] == 20
    assert eff["daily_application_limit"] == 40
    assert eff["min_action_delay_ms"] == 2000
    assert eff["enable_research_collection"] is True
    assert not resolved.clamped_notices

    # PolicyEnforcement(registry).enforce() also refuses to clamp when only recommended exists:
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    fake_reg = CapabilitiesRegistry.__new__(CapabilitiesRegistry)
    fake_reg._admin_policy = None
    fake_reg._recommended_policy = rec
    fake_reg._effective_config = dict(stored_profile_settings)
    PolicyEnforcement(fake_reg).enforce()
    assert fake_reg.get_effective_config("headless_mode") is False
    assert fake_reg.get_effective_config("daily_application_limit") == 40

    outcomes = {o.policy_key: o for o in resolved.recommended_outcomes}
    assert outcomes["force_headless"].status == "OVERRIDDEN_BY_PROFILE"
    assert outcomes["daily_application_limit"].status == "OVERRIDDEN_BY_PROFILE"
    assert outcomes["disable_research_collection"].status == "NOT_APPLIED"

    # When profile omits max_applications_per_session, recommended default 3 applies above catalog 25:
    resolved_unset = PolicyResolver.resolve(
        user_settings={"headless_mode": False},
        admin_policy=None,
        recommended_policy=rec,
    )
    assert resolved_unset.effective_config["max_applications_per_session"] == 3
    assert {o.policy_key: o for o in resolved_unset.recommended_outcomes}[
        "max_applications_per_session"
    ].status == "APPLIED"

    # New-profile seeding starts from recommended defaults:
    seeded = seed_profile_defaults_from_recommended(rec)
    assert seeded["headless_mode"] is True
    assert seeded["max_applications_per_session"] == 3
    assert seeded["daily_application_limit"] == 4
    assert seeded["min_action_delay_ms"] == 3000


def test_malformed_mandatory_policy_and_invalid_schema_types_halt_with_exit_78_while_recommended_warns(
    tmp_path: Path,
) -> None:
    """TEETH: Malformed syntax or invalid schema types (e.g. bool passed
    for int, string passed for int, out-of-range values) on a mandatory OS policy
    raise PolicySyntaxError / PolicySchemaError with exit_code == 78, whereas a
    malformed recommended file is atomically ignored with ERROR status.
    """
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        PosixStatRecord,
    )
    from auto_apply.domain.options.models import PolicySchemaError, PolicySyntaxError
    from auto_apply.domain.options.policy_validator import validate_policy_mapping

    # bool is a subclass of int in Python; validator MUST reject bool for int field!
    with pytest.raises(PolicySchemaError) as bool_exc:
        validate_policy_mapping(
            {"max_applications_per_session": True},
            enforcement_tier="mandatory",
            policy_source="windows_hklm_registry",
        )
    assert bool_exc.value.exit_code == 78

    with pytest.raises(PolicySchemaError) as str_exc:
        validate_policy_mapping(
            {"daily_application_limit": "fifty"},
            enforcement_tier="mandatory",
            policy_source="windows_hklm_registry",
        )
    assert str_exc.value.exit_code == 78

    # Corrupt mandatory JSON on Linux -> raises PolicySyntaxError (exit 78)
    pol_dir = tmp_path / "etc" / "auto_apply" / "policies"
    pol_dir.mkdir(parents=True)
    pol_file = pol_dir / "policies.json"
    pol_file.write_text("{corrupt json", encoding="utf-8")
    root_stat = PosixStatRecord(uid=0, gid=0, mode=0o100644, is_symlink=False)
    dir_stat = PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False)
    mandatory_adapter = OSPolicySourceAdapter(
        os_name="Linux",
        linux_etc_policy_path=pol_file,
        posix_stop_at=tmp_path,
        posix_stat_fn=lambda p, follow_symlinks=True: root_stat if p == pol_file else dir_stat,
        recommended_paths=(),
    )
    with pytest.raises(PolicySyntaxError) as syn_exc:
        mandatory_adapter.load_policy_bundle()
    assert syn_exc.value.exit_code == 78

    # Corrupt recommended JSON -> atomically ignored, status == ERROR, startup continues!
    rec_file = tmp_path / "rec_aa_policy.json"
    rec_file.write_text("{corrupt recommended", encoding="utf-8")
    rec_adapter = OSPolicySourceAdapter(
        os_name="Windows",
        windows_registry_reader=lambda: None,
        recommended_paths=((rec_file, "user_config_policy_file"),),
        safe_for_current_user_checker=lambda p: (True, "current user"),
    )
    bundle = rec_adapter.load_policy_bundle()
    assert bundle.mandatory is None
    assert bundle.recommended is None
    assert any(s.status == "ERROR" for s in bundle.source_statuses)


def test_unknown_mandatory_policy_keys_exit_78_by_default_and_report_ignored_unknown_when_opted_in() -> None:
    """TEETH: Unknown top-level or config_overrides keys in a
    mandatory policy raise PolicySchemaError (exit 78) by default
    (allow_unknown_future_keys=False (default)), and are stripped + reported as
    IGNORED_UNKNOWN when allow_unknown_future_keys is strictly True.
    """
    from auto_apply.domain.options.models import PolicySchemaError
    from auto_apply.domain.options.policy_validator import validate_policy_mapping

    with pytest.raises(PolicySchemaError) as unk_exc:
        validate_policy_mapping(
            {"force_headless": True, "future_typo_lock": 123},
            enforcement_tier="mandatory",
            policy_source="windows_hklm_registry",
        )
    assert unk_exc.value.exit_code == 78
    assert "future_typo_lock" in str(unk_exc.value)

    with pytest.raises(PolicySchemaError):
        validate_policy_mapping(
            {"config_overrides": {"nonexistent.dotted.option": True}},
            enforcement_tier="mandatory",
            policy_source="windows_hklm_registry",
        )

    res = validate_policy_mapping(
        {
            "allow_unknown_future_keys": True,
            "force_headless": True,
            "future_v9_key": "enabled",
            "config_overrides": {"future.v9.nested": 42},
        },
        enforcement_tier="mandatory",
        policy_source="windows_hklm_registry",
    )
    assert res.policy.force_headless is True
    assert res.policy.allow_unknown_future_keys is True
    ignored_names = {u.key for u in res.ignored_unknown_keys}
    assert ignored_names == {"future_v9_key", "config_overrides.future.v9.nested"}


def test_install_trust_tier_and_isolated_python_classified_from_evidence() -> None:
    """TEETH: Classifies OS_ENFORCED, PORTABLE_OWNER, DEV_CHECKOUT, and
    HOST_PERSONAL strictly from measured evidence (code root protection,
    interpreter protection, python -I isolated flag, git checkout marker, and
    portable/removable markers).
    """
    from auto_apply.domain.models.execution_context import (
        InstallTrustTier,
        classify_install_trust_tier,
    )

    assert (
        classify_install_trust_tier(
            code_root_admin_only=True,
            interpreter_admin_only=True,
            isolated_python=True,
            is_git_checkout=False,
            is_portable_or_removable=False,
            running_as_unverified_root=False,
        )
        == InstallTrustTier.OS_ENFORCED
    )
    # Without python -I, even an admin-owned install cannot claim OS_ENFORCED:
    assert (
        classify_install_trust_tier(
            code_root_admin_only=True,
            interpreter_admin_only=True,
            isolated_python=False,
            is_git_checkout=False,
            is_portable_or_removable=False,
            running_as_unverified_root=False,
        )
        == InstallTrustTier.HOST_PERSONAL
    )
    assert (
        classify_install_trust_tier(
            code_root_admin_only=False,
            interpreter_admin_only=False,
            isolated_python=False,
            is_git_checkout=False,
            is_portable_or_removable=True,
            running_as_unverified_root=False,
        )
        == InstallTrustTier.PORTABLE_OWNER
    )
    assert (
        classify_install_trust_tier(
            code_root_admin_only=False,
            interpreter_admin_only=False,
            isolated_python=False,
            is_git_checkout=True,
            is_portable_or_removable=False,
            running_as_unverified_root=False,
        )
        == InstallTrustTier.DEV_CHECKOUT
    )


def test_trust_tier_dependent_defaults_lock_down_env_and_custom_binaries_on_os_enforced() -> None:
    """TEETH: allow_environment_overrides and allow_custom_browser_binaries
    default to False on OS_ENFORCED installs and True on personal/portable/dev
    installs, while an explicit mandatory OS policy can override either.
    """
    from auto_apply.domain.models.execution_context import InstallTrustTier
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    res_enforced = PolicyResolver.resolve(
        user_settings={},
        admin_policy=None,
        trust_tier=InstallTrustTier.OS_ENFORCED,
    )
    assert res_enforced.effective_config["policy"]["allow_environment_overrides"] is False
    assert res_enforced.effective_config["policy"]["allow_custom_browser_binaries"] is False

    res_personal = PolicyResolver.resolve(
        user_settings={},
        admin_policy=None,
        trust_tier=InstallTrustTier.HOST_PERSONAL,
    )
    assert res_personal.effective_config["policy"]["allow_environment_overrides"] is True
    assert res_personal.effective_config["policy"]["allow_custom_browser_binaries"] is True

    # Explicit mandatory policy overriding OS_ENFORCED default:
    res_override = PolicyResolver.resolve(
        user_settings={},
        admin_policy=AdminPolicy(
            allow_custom_browser_binaries=True,
            policy_source="linux_etc_policies",
        ),
        trust_tier=InstallTrustTier.OS_ENFORCED,
    )
    assert res_override.effective_config["policy"]["allow_custom_browser_binaries"] is True


def test_check_policy_cli_runs_offline_and_diagnoses_broken_mandatory_policy_before_exiting_78(
    tmp_path: Path,
) -> None:
    """TEETH: --check-policy runs offline with zero mkdir,
    zero DB, and zero profile; prints exact pinned header lines, a pre-profile
    disclaimer pointing to --print-plan, '(default)' labels, and a separate
    planned-options section; and when a mandatory policy is broken, prints the
    store stage & failure reason (never applied) and exits 78.
    """
    from auto_apply.adapters.primary.cli.policy_screen import render_check_policy_report
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        PosixStatRecord,
    )
    from auto_apply.infrastructure.policy_bootstrap import PolicyBootstrapService

    # Subprocess smoke test: --check-policy creates zero directories even when AA_DATA_DIR points to non-existent dir
    non_existent_data = tmp_path / "must_not_be_created"
    env = dict(os.environ)
    env["AA_DATA_DIR"] = str(non_existent_data)
    env["PYTHONPATH"] = str(_SRC_ROOT)
    proc = subprocess.run(
        [sys.executable, "-m", "auto_apply", "--check-policy"],
        cwd=str(_PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert not non_existent_data.exists(), "--check-policy created AA_DATA_DIR on disk!"
    assert "Install Trust Tier:" in proc.stdout
    assert "Python Isolated Mode (-I):" in proc.stdout
    assert "Mandatory OS Policy:" in proc.stdout
    assert "--print-plan" in proc.stdout
    assert " (default)" in proc.stdout
    assert "Planned / Not Yet Connected Options" in proc.stdout

    # Broken mandatory policy diagnostic check:
    pol_dir = tmp_path / "etc" / "auto_apply" / "policies"
    pol_dir.mkdir(parents=True)
    pol_file = pol_dir / "policies.json"
    pol_file.write_text(json.dumps({"unknown_broken_key": 1}), encoding="utf-8")
    root_stat = PosixStatRecord(uid=0, gid=0, mode=0o100644, is_symlink=False)
    dir_stat = PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False)
    broken_adapter = OSPolicySourceAdapter(
        os_name="Linux",
        linux_etc_policy_path=pol_file,
        posix_stop_at=tmp_path,
        posix_stat_fn=lambda p, follow_symlinks=True: root_stat if p == pol_file else dir_stat,
        recommended_paths=(),
    )
    diag = PolicyBootstrapService(policy_adapter=broken_adapter).inspect_for_check_policy(
        argv=["--check-policy"],
        environ={},
    )
    text, exit_code = render_check_policy_report(diag)
    assert exit_code == 78
    assert "Mandatory OS Policy: error (refused)" in text
    assert "unknown_broken_key" in text
    assert "APPLIED" not in text


def test_importing_domain_config_and_main_has_zero_mkdir_zero_environ_mutation_and_guards_pre_bootstrap_reads(
    tmp_path: Path,
) -> None:
    """TEETH: Importing auto_apply.domain.config and
    auto_apply.main in a fresh Python process creates zero directories, mutates
    zero environment variables, exposes no AppSettings, and raises
    RuntimePathsNotConfiguredError if a dynamic path is read after
    begin_startup_bootstrap() before configure_runtime_paths().
    """
    target_data = tmp_path / "import_side_effect_dir"
    env = dict(os.environ)
    env["AA_DATA_DIR"] = str(target_data)
    env.pop("SE_CACHE_PATH", None)
    env.pop("SE_AVOID_STATS", None)
    env.pop("AA_NO_CREATE_DIRS", None)
    env["PYTHONPATH"] = str(_SRC_ROOT)

    code = (
        "import os, auto_apply.domain.config as cfg, auto_apply.main as m\n"
        "assert not hasattr(cfg, 'AppSettings'), 'AppSettings still present'\n"
        "assert 'SE_CACHE_PATH' not in os.environ, 'SE_CACHE_PATH mutated on import'\n"
        "assert 'SE_AVOID_STATS' not in os.environ, 'SE_AVOID_STATS mutated on import'\n"
        "cfg.begin_startup_bootstrap()\n"
        "try:\n"
        "    _ = cfg.USER_DATA_DIR\n"
        "except cfg.RuntimePathsNotConfiguredError:\n"
        "    print('PRE_BOOTSTRAP_GUARD_OK')\n"
        "else:\n"
        "    raise AssertionError('Premature USER_DATA_DIR read did not fail')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "PRE_BOOTSTRAP_GUARD_OK" in proc.stdout
    assert not target_data.exists(), f"Import created {target_data} on disk!"


def test_real_startup_under_env_override_lock_ignores_aa_data_dir_discovers_trusted_install_manifest_and_blocks_portable_flag(
    tmp_path: Path,
) -> None:
    """TEETH: When mandatory OS policy sets
    allow_environment_overrides=False:
    1. AA_DATA_DIR in os.environ is ignored during real startup bootstrap.
    2. An existing managed install's <root>/data is discovered from trusted
       <root>/install.json (without needing AA_DATA_DIR / AA_MANAGED_ROOT) so
       profiles and daily counts do not vanish.
    3. If AA_MANAGED_ROOT points to a split custom-root install.json that cannot
       be verified from trusted filesystem ancestors, startup stops with exit 78
       and a plain explanation rather than opening an empty dev_data folder.
    4. Passing --portable refuses consistently with exit 78.
    """
    from auto_apply.adapters.secondary.security.os_policy_sources import OSPolicySourceAdapter
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.models import PolicyLockConflictError
    from auto_apply.infrastructure.policy_bootstrap import PolicyBootstrapService

    locked_policy = AdminPolicy(
        allow_environment_overrides=False,
        policy_source="windows_hklm_registry",
        enforcement_tier="mandatory",
    )
    adapter = OSPolicySourceAdapter.from_static_policy(locked_policy)

    # Managed install root containing trusted install.json + data/
    managed_root = tmp_path / "managed_root"
    (managed_root / "data").mkdir(parents=True)
    (managed_root / "install.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "install_root": str(managed_root),
                "data_root": str(managed_root / "data"),
                "project_dir": str(_PKG_ROOT.parents[1]),
            }
        ),
        encoding="utf-8",
    )
    attacker_dir = tmp_path / "attacker_empty_data"

    svc = PolicyBootstrapService(
        policy_adapter=adapter,
        trusted_install_manifest_roots=(managed_root,),
    )
    res = svc.bootstrap(
        argv=["--check-config"],
        environ={},
    )
    assert res.runtime_paths.user_data_dir == managed_root / "data"

    res_same = svc.bootstrap(
        argv=["--check-config"],
        environ={
            "AA_DATA_DIR": str(managed_root / "data"),
            "AA_MANAGED_ROOT": str(managed_root),
        },
    )
    assert res_same.runtime_paths.user_data_dir == managed_root / "data"

    with pytest.raises(PolicyLockConflictError) as mismatch_exc:
        svc.bootstrap(
            argv=["--check-config"],
            environ={"AA_DATA_DIR": str(attacker_dir)},
        )
    assert mismatch_exc.value.exit_code == 78
    assert not attacker_dir.exists()

    # --portable flag under allow_environment_overrides=False -> refuses with exit 78!
    with pytest.raises(PolicyLockConflictError) as port_exc:
        svc.bootstrap(argv=["--portable"], environ={})
    assert port_exc.value.exit_code == 78

    # Unverifiable split AA_MANAGED_ROOT with real install.json -> refuses with exit 78 instead of opening empty dev_data!
    split_root = tmp_path / "split_custom_install"
    (split_root / "data").mkdir(parents=True)
    (split_root / "install.json").write_text(
        json.dumps({"schema_version": 1, "install_root": str(split_root), "data_root": str(split_root / "data")}),
        encoding="utf-8",
    )
    svc_no_ancestor = PolicyBootstrapService(
        policy_adapter=adapter,
        trusted_install_manifest_roots=(),
    )
    with pytest.raises(PolicyLockConflictError) as split_exc:
        svc_no_ancestor.bootstrap(
            argv=[],
            environ={"AA_MANAGED_ROOT": str(split_root), "AA_DATA_DIR": str(split_root / "data")},
        )
    assert split_exc.value.exit_code == 78
    assert str(split_root) in str(split_exc.value)


def test_selenium_provider_forces_se_avoid_stats_true_even_when_legacy_launcher_set_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH: Selenium Manager 4.48 sends Plausible
    telemetry when SE_AVOID_STATS='1' and disables it only for 'true'.
    SeleniumProvider must overwrite pre-existing SE_AVOID_STATS='1' from
    already-installed launchers with 'true' before driver launch, and installer
    launcher templates must emit SE_AVOID_STATS=true.
    """
    from auto_apply.adapters.secondary.browser.selenium_provider import SeleniumProvider

    monkeypatch.setenv("SE_AVOID_STATS", "1")
    observed_env_during_driver_init: dict[str, str] = {}

    def _fake_chrome_ctor(*args: Any, **kwargs: Any) -> object:
        observed_env_during_driver_init["SE_AVOID_STATS"] = os.environ.get("SE_AVOID_STATS", "")
        observed_env_during_driver_init["SE_CACHE_PATH"] = os.environ.get("SE_CACHE_PATH", "")
        raise RuntimeError("stop_after_env_capture")

    monkeypatch.setattr(
        "selenium.webdriver.Chrome",
        _fake_chrome_ctor,
    )
    provider = SeleniumProvider()
    with pytest.raises(RuntimeError, match="stop_after_env_capture"):
        provider.create({"browser_type": "chrome", "headless": True})

    assert observed_env_during_driver_init.get("SE_AVOID_STATS") == "true"
    assert observed_env_during_driver_init.get("SE_CACHE_PATH")

    engine_src = (_SRC_ROOT / "auto_apply" / "application" / "services" / "install" / "engine.py").read_text(
        encoding="utf-8"
    )
    assert "SE_AVOID_STATS=1" not in engine_src
    assert "SE_AVOID_STATS=true" in engine_src


def test_startup_order_allows_uninstall_on_broken_policy_enforces_debug_lock_from_line_one_and_notifies_gui_shortcut(
    tmp_path: Path,
) -> None:
    """TEETH:
    1. --uninstall dispatches before mandatory policy validation so a broken
       policy never traps an installation.
    2. --debug under mandatory allow_debug_unredacted_console=False exits 78
       before setup_logging or USER_DATA_DIR creation.
    3. On a GUI-surface exit-78 refusal with a display present and non-piped
       launch, AA invokes the minimal no-profile/no-DB refusal dialog helper.
    """
    import auto_apply.main as aa_main
    from auto_apply.adapters.secondary.security.os_policy_sources import OSPolicySourceAdapter
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.models import PolicySyntaxError

    # 1. Broken mandatory policy still allows --uninstall dispatch:
    uninstall_called: list[bool] = []

    def _fake_uninstall(_args: Any) -> int:
        uninstall_called.append(True)
        return 0

    class _BrokenPolicyAdapter:
        def load_policy_bundle(self) -> Any:
            raise PolicySyntaxError("corrupt mandatory store", policy_source="linux_etc_policies")

    rc_uninst = aa_main.run_main(
        argv=["--uninstall", "--uninstall-report", str(tmp_path / "uninstall_report.json")],
        policy_adapter=_BrokenPolicyAdapter(),  # type: ignore[arg-type]
        uninstall_handler=_fake_uninstall,
    )
    assert rc_uninst == 0
    assert uninstall_called == [True]

    # 2. --debug under allow_debug_unredacted_console=False exits 78 before setup_logging / mkdir,
    # and on GUI launch notifies the minimal refusal window helper when display_available=True:
    no_debug_policy = AdminPolicy(
        allow_debug_unredacted_console=False,
        policy_source="windows_hklm_registry",
        enforcement_tier="mandatory",
    )
    uncreated_data = tmp_path / "no_mkdir_on_78"
    gui_dialogs: list[tuple[str, str]] = []
    rc_debug = aa_main.run_main(
        argv=["--debug"],
        environ={"AA_DATA_DIR": str(uncreated_data)},
        policy_adapter=OSPolicySourceAdapter.from_static_policy(no_debug_policy),
        gui_refusal_notifier=lambda title, msg: gui_dialogs.append((title, msg)),
        force_gui_refusal_dialog=True,
    )
    assert rc_debug == 78
    assert not uncreated_data.exists()
    assert len(gui_dialogs) == 1
    assert "--debug" in gui_dialogs[0][1]


def test_policy_templates_on_disk_are_deterministic_match_option_catalog_and_exclude_planned_locks_from_gpo_mdm() -> None:
    """TEETH: Generated policy templates under
    src/auto_apply/resources/policy_templates/ exist, match two independent
    generator calls byte-for-byte (deterministic UUIDs), cover every active
    lockable option, and exclude PLANNED_LOCK_FIELDS from ADMX and mobileconfig.
    """
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.catalog import OPTION_CATALOG
    from auto_apply.domain.options.policy_templates import render_all_policy_templates

    first_pass = render_all_policy_templates()
    second_pass = render_all_policy_templates()
    assert first_pass == second_pass, "Template generator is non-deterministic!"

    tpl_root = _SRC_ROOT / "auto_apply" / "resources" / "policy_templates"
    expected_rel_paths = {
        "policies.schema.json",
        "AutoApply.admx",
        "en-US/AutoApply.adml",
        "org.autoapply.AutoApply.mobileconfig",
    }
    assert set(first_pass) == expected_rel_paths
    for rel, expected_content in first_pass.items():
        disk_path = tpl_root / rel
        assert disk_path.is_file(), f"Missing generated policy template {disk_path}"
        assert disk_path.read_text(encoding="utf-8") == expected_content

    active_policy_keys = {
        s.policy_key
        for s in OPTION_CATALOG
        if s.lockable and s.status == "active" and s.policy_key is not None
    }
    admx_text = first_pass["AutoApply.admx"]
    mobileconfig_bytes = first_pass["org.autoapply.AutoApply.mobileconfig"].encode("utf-8")
    mc_plist = plistlib.loads(mobileconfig_bytes)
    mc_managed = mc_plist["PayloadContent"][0]["PayloadContent"]["org.autoapply.AutoApply"]["Forced"][0]["mcx_preference_settings"]

    for active_key in sorted(active_policy_keys):
        assert active_key in admx_text, f"Active lock {active_key} missing from AutoApply.admx"
        assert active_key in mc_managed, f"Active lock {active_key} missing from mobileconfig"

    for planned_key in sorted(AdminPolicy.PLANNED_LOCK_FIELDS):
        assert planned_key not in admx_text, f"Planned lock {planned_key} leaked into AutoApply.admx"
        assert planned_key not in mc_managed, f"Planned lock {planned_key} leaked into mobileconfig"


def test_force_humanization_governs_pacing_and_motion_only_never_forcing_stealth_driver_and_emits_notice() -> None:
    """TEETH: force_humanization=True forces
    enable_human_timing=True and motion.profile='natural' while leaving
    enable_behavior_humanization (stealth driver eligibility) untouched, and
    emits a notice pointing administrators to blocked_tools: ['undetected_chromedriver'].
    """
    from auto_apply.adapters.secondary.security.policy_enforcement import PolicyEnforcement
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.catalog import OPTION_CATALOG_BY_KEY
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    stealth_spec = OPTION_CATALOG_BY_KEY["enable_behavior_humanization"]
    assert stealth_spec.lockable is False
    assert "undetected_chromedriver" in stealth_spec.default_safety_reason or "stealth" in stealth_spec.default_safety_reason.lower()

    policy = AdminPolicy(
        force_humanization=True,
        policy_source="windows_hklm_registry",
        enforcement_tier="mandatory",
    )
    resolved = PolicyResolver.resolve(
        user_settings={
            "enable_human_timing": False,
            "enable_behavior_humanization": False,
            "motion": {"profile": "instant"},
        },
        admin_policy=policy,
    )
    assert resolved.effective_config["enable_human_timing"] is True
    assert resolved.effective_config["motion"]["profile"] == "human"
    assert resolved.effective_config.get("enable_behavior_humanization") is False
    assert any("undetected_chromedriver" in n for n in resolved.policy_notices)

    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    fake_reg = CapabilitiesRegistry.__new__(CapabilitiesRegistry)
    fake_reg._admin_policy = policy
    fake_reg._effective_config = {
        "enable_human_timing": False,
        "enable_behavior_humanization": False,
        "motion": {"profile": "instant"},
    }
    PolicyEnforcement(fake_reg).enforce()
    assert fake_reg.get_effective_config("enable_human_timing") is True
    assert fake_reg.get_effective_config("enable_behavior_humanization") is False


def test_execution_context_probe_hardware_hook_and_detector_capture_year(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH:
    1. ExecutionContextProbe ignores CONTAINER=1 env var and reports 'unknown'
       rather than guessing when VM/DMI probes fail with PermissionError.
    2. HardwareInspector.inspect(data_dir=...) checks disk space on data_dir
       and caps Linux RAM by cgroup memory.max.
    3. qualification_detectors uses ctx.current_date.year instead of hard-coded
       2026 so 2027+ runs and 2024 historical replays give accurate answers.
    """
    from auto_apply.adapters.secondary.os.execution_context_probe import ExecutionContextProbe
    from auto_apply.adapters.secondary.os.hardware import HardwareInspector
    from auto_apply.domain.services.signal_detectors import qualification_detectors as qd
    from auto_apply.domain.services.signal_detectors.base import DetectionContext

    monkeypatch.setenv("CONTAINER", "1")
    probe = ExecutionContextProbe(
        os_name="Linux",
        file_exists_fn=lambda p: False,
        read_text_fn=lambda p: (_ for _ in ()).throw(PermissionError("denied")),
        environ={"CONTAINER": "1"},
    )
    snap = probe.probe(data_dir=tmp_path)
    assert snap.container.value == "false"
    assert snap.vm.value == "unknown"
    assert snap.display.value == "false"

    # HardwareInspector cgroup v2 cap (1 GiB limit on a 32 GiB host -> low_resource!)
    cgroup_max = tmp_path / "memory.max"
    cgroup_max.write_text(str(1024 * 1024 * 1024), encoding="utf-8")
    profile = HardwareInspector.inspect(
        data_dir=tmp_path,
        cgroup_memory_max_paths=(cgroup_max,),
    )
    assert profile.ram_total_gb <= 1.1
    assert profile.is_low_resource is True

    # Detector capture-year check: FastAPI released 2018; asking for 10 years in 2024 is impossible (2024-2018=6),
    # whereas in 2032 (2032-2018=14, 14*0.8=11.2 >= 10) it is NOT flagged!
    assert not hasattr(qd.ExperienceYearImpossibilityDetector, "_CURRENT_YEAR")
    text = "Requirements: 10+ years of experience with FastAPI required."
    ctx_2024 = DetectionContext(
        job_title="Backend Engineer",
        job_description=text,
        current_date=datetime.date(2024, 6, 15),
    )
    ctx_2032 = DetectionContext(
        job_title="Backend Engineer",
        job_description=text,
        current_date=datetime.date(2032, 6, 15),
    )
    det = qd.ExperienceYearImpossibilityDetector()
    assert len(det.detect(ctx_2024)) >= 1
    assert len(det.detect(ctx_2032)) == 0


def test_source_aware_lock_wording_and_default_disambiguation_across_ui_and_consent() -> None:
    """TEETH:
    1. policy_wording names the real mandatory OS policy store and formats
       recommended policy values as 'Suggested by your organisation (<source>, editable)',
       never claiming administrator locks for recommended files.
    2. AA's own default choices use '(default)' rather than '(recommended)' across
       GUI strings, CLI wizard, research consent text & dialog doc, and locales,
       and the robots.txt checkbox states that runtime enforcement is planned.
    """
    from auto_apply.adapters.primary.gui import strings as gui_strings
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.presentation.policy_wording import (
        format_policy_lock_badge,
        format_recommended_suggestion_note,
    )
    from auto_apply.domain.services.research_consent_text import WITHDRAW_BODY

    win_pol = AdminPolicy(force_headless=True, policy_source="windows_hklm_registry")
    assert "HKLM" in format_policy_lock_badge(win_pol)

    rec_pol = AdminPolicy(
        force_headless=True,
        policy_source="programdata_policy_file",
        enforcement_tier="recommended",
    )
    assert format_policy_lock_badge(rec_pol) == ""
    rec_note = format_recommended_suggestion_note(rec_pol)
    assert "Suggested by your organisation" in rec_note
    assert "editable" in rec_note

    strs = gui_strings.get_strings("en")
    assert "(default)" in strs["motion_option_human"]
    assert "(recommended)" not in strs["motion_option_human"].lower()
    assert "(default)" in WITHDRAW_BODY
    assert "(recommended)" not in WITHDRAW_BODY.lower()

    en_locale = json.loads(
        (_SRC_ROOT / "auto_apply" / "resources" / "locales" / "en.json").read_text(encoding="utf-8")
    )
    assert "(default)" in en_locale["gui"]["opt_adaptive"]
    assert "(default)" in en_locale["settings"]["answer_trust_never"]
    assert "Locked by your administrator" not in json.dumps(en_locale)

    editor_src = (_SRC_ROOT / "auto_apply" / "adapters" / "primary" / "gui" / "settings_editor.py").read_text(
        encoding="utf-8"
    )
    assert "Respect robots.txt (on (default); planned" in editor_src


def test_unreadable_mandatory_and_recommended_policy_paths_fail_closed_or_warn_across_python_exists_behaviours(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TEETH:
    1. When a mandatory OS policy folder cannot be searched (e.g. /etc/auto_apply/policies
       mode 0700 raising PermissionError on lstat/stat), startup and --check-policy
       refuse with exit code 78 naming the path and reason under BOTH Python <= 3.13
       (Path.exists raises PermissionError) and Python >= 3.14 (Path.exists returns
       False on PermissionError) — never reporting 'Mandatory OS Policy: none'.
    2. When a suggested (recommended) policy folder cannot be searched, startup and
       --check-policy report that it could not be read and carry on with exit code 0
       under both Python behaviours.
    3. When a mandatory or suggested policy file exists and passes stat checks but
       cannot be opened for reading (e.g. mode 0600 root-owned file), it is reported
       as a permission/read error (exit 78 for mandatory, warning + exit 0 for
       recommended) and never misreported as 'Malformed JSON'.
    """
    import errno

    import auto_apply.main as aa_main
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        PosixStatRecord,
    )

    etc_file = tmp_path / "etc" / "auto_apply" / "policies" / "policies.json"
    rec_file = tmp_path / "etc" / "xdg" / "auto_apply" / "aa_policy.json"
    absent_app_pol = tmp_path / "no_app_policy" / "aa_policy.json"
    data_dir = tmp_path / "run_data"

    real_lstat = os.lstat
    real_stat = os.stat
    real_exists = Path.exists
    real_is_symlink = Path.is_symlink
    real_read_text = Path.read_text

    for py_mode in ("python_312_raises", "python_314_returns_false"):
        # 1A. Mandatory store parent unreadable (EACCES on lstat/stat):
        with monkeypatch.context() as mp:
            def _deny_etc_lstat(p: Any, *args: Any, **kwargs: Any) -> Any:
                if Path(p) == etc_file:
                    raise PermissionError(errno.EACCES, "Permission denied", str(p))
                return real_lstat(p, *args, **kwargs)

            def _deny_etc_stat(p: Any, *args: Any, **kwargs: Any) -> Any:
                if Path(p) == etc_file:
                    raise PermissionError(errno.EACCES, "Permission denied", str(p))
                return real_stat(p, *args, **kwargs)

            def _sim_exists_etc(self: Path) -> bool:
                if self == etc_file:
                    if py_mode == "python_314_returns_false":
                        return False
                    raise PermissionError(errno.EACCES, "Permission denied", str(self))
                return real_exists(self)

            def _sim_is_symlink_etc(self: Path) -> bool:
                if self == etc_file:
                    if py_mode == "python_314_returns_false":
                        return False
                    raise PermissionError(errno.EACCES, "Permission denied", str(self))
                return real_is_symlink(self)

            mp.setattr(os, "lstat", _deny_etc_lstat)
            mp.setattr(os, "stat", _deny_etc_stat)
            mp.setattr(Path, "exists", _sim_exists_etc)
            mp.setattr(Path, "is_symlink", _sim_is_symlink_etc)

            adapter_mand = OSPolicySourceAdapter(
                os_name="Linux",
                linux_etc_policy_path=etc_file,
                app_root_policy_path=absent_app_pol,
                recommended_paths=(),
            )
            capsys.readouterr()
            rc_cp = aa_main.run_main(
                argv=["--check-policy"],
                environ={"AA_DATA_DIR": str(data_dir)},
                policy_adapter=adapter_mand,
            )
            cp_out = capsys.readouterr()
            assert rc_cp == 78, f"{py_mode}: expected exit 78, got {rc_cp}\n{cp_out.out}"
            assert "Mandatory OS Policy: error (refused)" in cp_out.out
            assert "Mandatory OS Policy: none" not in cp_out.out
            assert str(etc_file) in cp_out.out
            assert "Permission denied" in cp_out.out

            adapter_mand_boot = OSPolicySourceAdapter(
                os_name="Linux",
                linux_etc_policy_path=etc_file,
                app_root_policy_path=absent_app_pol,
                recommended_paths=(),
            )
            rc_boot = aa_main.run_main(
                argv=["--check-config"],
                environ={"AA_DATA_DIR": str(data_dir)},
                policy_adapter=adapter_mand_boot,
            )
            boot_out = capsys.readouterr()
            assert rc_boot == 78, f"{py_mode}: startup should exit 78, got {rc_boot}"
            assert str(etc_file) in boot_out.err
            assert "Permission denied" in boot_out.err

        # 1B. Suggested (recommended) policy folder unreadable -> warns & exits 0:
        with monkeypatch.context() as mp:
            def _deny_rec_lstat(p: Any, *args: Any, **kwargs: Any) -> Any:
                if Path(p) == rec_file:
                    raise PermissionError(errno.EACCES, "Permission denied", str(p))
                return real_lstat(p, *args, **kwargs)

            def _sim_exists_rec(self: Path) -> bool:
                if self == rec_file:
                    if py_mode == "python_314_returns_false":
                        return False
                    raise PermissionError(errno.EACCES, "Permission denied", str(self))
                return real_exists(self)

            def _sim_is_symlink_rec(self: Path) -> bool:
                if self == rec_file:
                    if py_mode == "python_314_returns_false":
                        return False
                    raise PermissionError(errno.EACCES, "Permission denied", str(self))
                return real_is_symlink(self)

            mp.setattr(os, "lstat", _deny_rec_lstat)
            mp.setattr(Path, "exists", _sim_exists_rec)
            mp.setattr(Path, "is_symlink", _sim_is_symlink_rec)

            adapter_rec = OSPolicySourceAdapter(
                os_name="Linux",
                linux_etc_policy_path=tmp_path / "absent_etc" / "policies.json",
                app_root_policy_path=absent_app_pol,
                recommended_paths=((rec_file, "xdg_system_policy_file"),),
            )
            capsys.readouterr()
            rc_rec_cp = aa_main.run_main(
                argv=["--check-policy"],
                environ={"AA_DATA_DIR": str(data_dir)},
                policy_adapter=adapter_rec,
            )
            rec_cp_out = capsys.readouterr()
            assert rc_rec_cp == 0, f"{py_mode}: unreadable suggestion must not fail startup"
            assert "UNREADABLE" in rec_cp_out.out
            assert "checked_absent" not in [
                ln for ln in rec_cp_out.out.splitlines() if "xdg_system_policy_file" in ln
            ][0]

            adapter_rec_boot = OSPolicySourceAdapter(
                os_name="Linux",
                linux_etc_policy_path=tmp_path / "absent_etc" / "policies.json",
                app_root_policy_path=absent_app_pol,
                recommended_paths=((rec_file, "xdg_system_policy_file"),),
            )
            rc_rec_boot = aa_main.run_main(
                argv=["--check-config"],
                environ={"AA_DATA_DIR": str(data_dir)},
                policy_adapter=adapter_rec_boot,
            )
            rec_boot_out = capsys.readouterr()
            assert rc_rec_boot == 0
            assert str(rec_file) in rec_boot_out.err

    # 1C. Existing policy file whose open/read raises PermissionError (e.g. mode 0600)
    # must report a permission/read failure, NEVER 'Malformed JSON':
    existing_etc_dir = tmp_path / "etc_0600" / "auto_apply" / "policies"
    existing_etc_dir.mkdir(parents=True)
    existing_etc_file = existing_etc_dir / "policies.json"
    existing_etc_file.write_text('{"disable_research_collection": true}', encoding="utf-8")

    existing_rec_dir = tmp_path / "rec_0600"
    existing_rec_dir.mkdir(parents=True)
    existing_rec_file = existing_rec_dir / "aa_policy.json"
    existing_rec_file.write_text('{"daily_application_limit": 7}', encoding="utf-8")

    root_file_stat = PosixStatRecord(uid=0, gid=0, mode=0o100600, is_symlink=False)
    root_dir_stat = PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False)

    with monkeypatch.context() as mp:
        def _deny_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
            if self in {existing_etc_file, existing_rec_file}:
                raise PermissionError(errno.EACCES, "Permission denied", str(self))
            return real_read_text(self, *args, **kwargs)

        mp.setattr(Path, "read_text", _deny_read_text)

        adapter_0600_mand = OSPolicySourceAdapter(
            os_name="Linux",
            linux_etc_policy_path=existing_etc_file,
            posix_stop_at=tmp_path,
            posix_stat_fn=lambda p, follow_symlinks=True: (
                root_file_stat if p == existing_etc_file else root_dir_stat
            ),
            app_root_policy_path=absent_app_pol,
            recommended_paths=(),
        )
        capsys.readouterr()
        rc_0600 = aa_main.run_main(
            argv=["--check-policy"],
            environ={"AA_DATA_DIR": str(data_dir)},
            policy_adapter=adapter_0600_mand,
        )
        out_0600 = capsys.readouterr()
        assert rc_0600 == 78
        assert "Malformed JSON" not in out_0600.out
        assert "Malformed JSON" not in out_0600.err
        assert "Permission denied" in out_0600.out

        adapter_0600_rec = OSPolicySourceAdapter(
            os_name="Linux",
            linux_etc_policy_path=tmp_path / "absent_etc_2" / "policies.json",
            app_root_policy_path=absent_app_pol,
            recommended_paths=((existing_rec_file, "xdg_system_policy_file"),),
            safe_for_current_user_checker=lambda p: (True, "root-owned non-022"),
        )
        rc_0600_rec = aa_main.run_main(
            argv=["--check-policy"],
            environ={"AA_DATA_DIR": str(data_dir)},
            policy_adapter=adapter_0600_rec,
        )
        out_0600_rec = capsys.readouterr()
        assert rc_0600_rec == 0
        assert "Malformed JSON" not in out_0600_rec.out
        assert "malformed" not in out_0600_rec.out.lower()
        assert "UNREADABLE" in out_0600_rec.out


def test_ignored_data_location_under_env_override_lock_refuses_unless_trusted_path_matches_and_portable_launcher_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TEETH:
    1. When allow_environment_overrides=False and AA_DATA_DIR (or AA_MANAGED_ROOT)
       points to a folder AA cannot reach through a trusted source (e.g. running
       from source on a flash drive with no PORTABLE marker), both real startup
       and --check-policy refuse with exit code 78 naming AA_DATA_DIR and explaining
       how to fix it, without opening or seeding an empty fallback data directory.
    2. When a trusted source (a PORTABLE marker on the drive, a frozen executable
       beside data/, or a verified install.json) resolves to the same data folder
       given in AA_DATA_DIR, startup and --check-policy succeed (exit 0) and open
       that exact data folder.
    3. launch_portable.sh and pyinstaller_portable.md's Windows batch launcher
       preserve portable data discovery / non-zero refusal exit codes cleanly.
    """
    import auto_apply.domain.config as domain_config
    import auto_apply.main as aa_main
    from auto_apply.adapters.secondary.security.os_policy_sources import OSPolicySourceAdapter
    from auto_apply.domain.models.policy import AdminPolicy

    locked_policy = AdminPolicy(
        allow_environment_overrides=False,
        policy_source="linux_etc_policies",
        enforcement_tier="mandatory",
    )
    adapter = OSPolicySourceAdapter.from_static_policy(locked_policy)

    # Simulate source tree on a USB flash drive: <usb_root>/AA/packages/auto_apply/src/auto_apply
    usb_root = tmp_path / "usb_drive"
    fake_app_root = usb_root / "AA" / "packages" / "auto_apply" / "src" / "auto_apply"
    fake_app_root.mkdir(parents=True)
    usb_data = usb_root / "data"
    (usb_data / "profiles").mkdir(parents=True)
    fake_dev_data = fake_app_root.parent.parent / "dev_data"

    monkeypatch.setattr(domain_config, "APP_ROOT", fake_app_root)
    monkeypatch.setattr(domain_config, "IS_FROZEN", False)

    # 2A. Without PORTABLE marker on usb_root, AA_DATA_DIR would be ignored and
    # fake_dev_data would open empty -> MUST refuse with exit 78 in startup AND --check-policy!
    capsys.readouterr()
    rc_start = aa_main.run_main(
        argv=["--check-config"],
        environ={"AA_DATA_DIR": str(usb_data)},
        policy_adapter=adapter,
    )
    start_out = capsys.readouterr()
    assert rc_start == 78
    assert "AA_DATA_DIR" in start_out.err
    assert "PORTABLE" in start_out.err
    assert not fake_dev_data.exists(), "AA created an empty dev_data folder on refusal!"

    rc_cp = aa_main.run_main(
        argv=["--check-policy"],
        environ={"AA_DATA_DIR": str(usb_data)},
        policy_adapter=adapter,
    )
    cp_out = capsys.readouterr()
    assert rc_cp == 78
    assert "AA_DATA_DIR" in cp_out.out

    # 2B. With PORTABLE marker on usb_root, trusted portable marker resolves to
    # usb_root / 'data' == AA_DATA_DIR -> both --check-policy and --check-config succeed!
    (usb_root / "PORTABLE").write_text("", encoding="utf-8")
    rc_cp_ok = aa_main.run_main(
        argv=["--check-policy"],
        environ={"AA_DATA_DIR": str(usb_data)},
        policy_adapter=adapter,
    )
    cp_ok_out = capsys.readouterr()
    assert rc_cp_ok == 0, cp_ok_out.out

    rc_start_ok = aa_main.run_main(
        argv=["--check-config"],
        environ={"AA_DATA_DIR": str(usb_data)},
        policy_adapter=adapter,
    )
    start_ok_out = capsys.readouterr()
    assert rc_start_ok == 0, start_ok_out.err
    assert f"Data directory    : {usb_data.resolve()}" in start_ok_out.out
    assert not fake_dev_data.exists()

    # 2C. Check shipped launch_portable.sh and documented launch_portable.bat:
    sh_text = (_PKG_ROOT / "launch_portable.sh").read_text(encoding="utf-8")
    assert "PORTABLE" in sh_text, "launch_portable.sh must ensure PORTABLE marker on USB root"
    assert "AA_STATUS" in sh_text

    doc_text = (_PKG_ROOT / "docs" / "deployment" / "pyinstaller_portable.md").read_text(
        encoding="utf-8"
    )
    assert "EXIT_STATUS" in doc_text and "ERRORLEVEL" in doc_text


def test_recommended_policy_seeds_every_new_profile_creation_path_leaves_existing_untouched_and_check_policy_is_honest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TEETH:
    1. A recommended policy (e.g. daily_application_limit=7, force_headless=True,
       max_applications_per_session=9, min_action_delay_seconds=1.5,
       motion_profile='careful', allowed_browsers=['firefox']) seeds EVERY
       new-profile creation path:
       - First-run template seeding via real startup (run_main);
       - CLI first-run profile wizard (run_profile_wizard);
       - CLI menu profile creation (CLIStartup._create_new_profile);
       - GUI first-run onboarding (_build_profile_from_onboarding).
    2. Newly created profiles stay fully editable, and pre-existing profiles on
       disk remain byte-for-byte untouched and keep their own settings at runtime.
    3. --check-policy never labels recommended options as 'enforced_lock' and does
       not report no-op false lock flags (force_headless=False) as APPLIED.
    """
    import auto_apply.main as aa_main
    from auto_apply.adapters.primary.cli.policy_screen import render_check_policy_report
    from auto_apply.adapters.primary.cli.profile_wizard import run_profile_wizard
    from auto_apply.adapters.primary.cli.startup import CLIStartup
    from auto_apply.adapters.primary.gui.app import _build_profile_from_onboarding
    from auto_apply.adapters.secondary.persistence.profile_repository import ProfileRepository
    from auto_apply.adapters.secondary.security.os_policy_sources import OSPolicySourceAdapter
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.composition_root import build_app_services
    from auto_apply.infrastructure.policy_bootstrap import PolicyBootstrapService
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    rec_policy = AdminPolicy(
        daily_application_limit=7,
        force_headless=True,
        max_applications_per_session=9,
        min_action_delay_seconds=1.5,
        motion_profile="careful",
        allowed_browsers=["firefox"],
        enforcement_tier="recommended",
        policy_source="xdg_system_policy_file",
    )
    rec_adapter = OSPolicySourceAdapter.from_static_policy(rec_policy)

    # Path A: First-run startup seeds default_profile.json from recommended policy
    # (never leaving template_profile.json's 200 and run_headless=False):
    first_run_data = tmp_path / "first_run_data"
    capsys.readouterr()
    rc = aa_main.run_main(
        argv=["--check-config"],
        environ={"AA_DATA_DIR": str(first_run_data)},
        policy_adapter=rec_adapter,
    )
    assert rc == 0
    repo_first = ProfileRepository(storage_dir=first_run_data / "profiles")
    seeded_default = repo_first.load_profile("default_profile")
    assert seeded_default is not None
    assert seeded_default.app_config.daily_application_limit == 7
    assert seeded_default.app_config.headless_mode is True
    assert seeded_default.app_config.max_applications_per_session == 9
    assert seeded_default.app_config.motion_profile == "careful"
    assert seeded_default.app_config.preferred_browser == "firefox"
    assert seeded_default.politeness.default_delay == pytest.approx(1.5)

    reg_first = CapabilitiesRegistry.build(user_profile=seeded_default)
    assert reg_first.get_effective_config("daily_application_limit") == 7
    assert reg_first.get_effective_config("headless_mode") is True

    # Path B: CLI first-run wizard accepting defaults starts from suggestions & stays editable:
    wiz_dir = tmp_path / "wiz_profiles"
    wiz_repo = ProfileRepository(storage_dir=wiz_dir, recommended_policy=rec_policy)
    answers = iter(
        [
            "Ada",
            "Lovelace",
            "ada@example.com",
            "555-0142",
            "",
            "",
            "",
            "",
            "Analytical engine programmer and mathematician.",
            "",  # behaviour -> accepts recommended 'careful'
            "",  # time limits
            "",  # answer in aa
            "",  # screen reader
            "",  # answer trust
            "",  # review timing
            "",  # drafts
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    wiz_path = run_profile_wizard(
        wiz_dir,
        save=wiz_repo.save_profile,
        recommended_policy=rec_policy,
    )
    assert wiz_path is not None
    wiz_loaded = wiz_repo.load_profile(wiz_path.stem)
    assert wiz_loaded is not None
    assert wiz_loaded.app_config.daily_application_limit == 7
    assert wiz_loaded.app_config.headless_mode is True
    assert wiz_loaded.app_config.max_applications_per_session == 9
    assert wiz_loaded.app_config.motion_profile == "careful"
    assert wiz_loaded.politeness.default_delay == pytest.approx(1.5)

    # Stays fully editable by the person:
    wiz_loaded.app_config.daily_application_limit = 30
    wiz_loaded.app_config.headless_mode = False
    wiz_repo.save_profile(wiz_loaded, target_path=wiz_path)
    edited = wiz_repo.load_profile(wiz_path.stem)
    assert edited is not None
    reg_edited = CapabilitiesRegistry.build(user_profile=edited)
    assert reg_edited.get_effective_config("daily_application_limit") == 30
    assert reg_edited.get_effective_config("headless_mode") is False

    # Path C: CLIStartup._create_new_profile applies active recommended suggestions
    # even when default_profile.json on disk predated the recommended policy:
    cli_dir = tmp_path / "cli_menu_profiles"
    cli_repo = ProfileRepository(storage_dir=cli_dir, recommended_policy=None)
    old_default = cli_repo.load_profile("default_profile")
    assert old_default is not None
    assert old_default.app_config.daily_application_limit == 200
    services = build_app_services(profile_repo=cli_repo)
    cli_startup = CLIStartup(app_services=services)
    menu_answers = iter(["Menu-Person", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(menu_answers))
    created_menu = cli_startup._create_new_profile()
    assert created_menu is not None
    assert created_menu.app_config.daily_application_limit == 7
    assert created_menu.app_config.headless_mode is True

    # Path D: GUI onboarding builds from user input + recommended policy defaults:
    onboard_values = {
        "profile_name": "Grace-GUI",
        "personal_info.first_name": "Grace",
        "personal_info.last_name": "Hopper",
        "personal_info.email": "grace@example.com",
        "personal_info.phone_number": "555-0199",
        "personal_info.street_address": "1 Compiler Way",
        "personal_info.city": "Arlington",
        "personal_info.state": "VA",
        "personal_info.zip_code": "22202",
        "personal_info.resume_path": "",
        "career_summary": "Built compilers and standardized programming languages.",
        "search_preferences.desired_job_titles": "Systems Engineer",
    }
    gui_profile = _build_profile_from_onboarding(
        onboard_values,
        {"has_work_authorization": True, "requires_sponsorship": False},
        recommended_policy=rec_policy,
    )
    assert gui_profile.app_config.daily_application_limit == 7
    assert gui_profile.app_config.headless_mode is True
    assert gui_profile.app_config.max_applications_per_session == 9
    assert gui_profile.app_config.motion_profile == "careful"
    assert gui_profile.politeness.default_delay == pytest.approx(1.5)

    # Pre-existing profile on disk is untouched:
    existing_dir = tmp_path / "existing_profiles"
    existing_dir.mkdir(parents=True)
    existing_profile = gui_profile.model_copy(deep=True)
    existing_profile.profile_name = "Existing-User"
    existing_profile.app_config.daily_application_limit = 42
    existing_profile.app_config.headless_mode = False
    existing_file = existing_dir / "Existing-User.json"
    existing_file.write_text(existing_profile.to_json(), encoding="utf-8")
    before_bytes = existing_file.read_bytes()

    repo_existing = ProfileRepository(storage_dir=existing_dir, recommended_policy=rec_policy)
    loaded_existing = repo_existing.load_profile("Existing-User")
    assert loaded_existing is not None
    assert existing_file.read_bytes() == before_bytes
    assert loaded_existing.app_config.daily_application_limit == 42
    assert loaded_existing.app_config.headless_mode is False

    # --check-policy honesty: recommended options show editable_suggestion (never enforced_lock),
    # and force_headless=False is NOT reported as APPLIED:
    diag = PolicyBootstrapService(policy_adapter=rec_adapter).inspect_for_check_policy(
        argv=["--check-policy"],
        environ={},
    )
    report_text, report_rc = render_check_policy_report(diag)
    assert report_rc == 0
    daily_row = next(
        ln for ln in report_text.splitlines() if ln.strip().startswith("daily_application_limit ")
    )
    assert "editable_suggestion" in daily_row
    assert "enforced_lock" not in daily_row

    noop_rec = AdminPolicy(
        force_headless=False,
        force_humanization=False,
        enforcement_tier="recommended",
        policy_source="xdg_system_policy_file",
    )
    diag_noop = PolicyBootstrapService(
        policy_adapter=OSPolicySourceAdapter.from_static_policy(noop_rec)
    ).inspect_for_check_policy(argv=["--check-policy"], environ={})
    noop_text, _ = render_check_policy_report(diag_noop)
    assert "force_headless: NOT_APPLIED" in noop_text
    assert "force_humanization: NOT_APPLIED" in noop_text


def test_mandatory_policy_rejects_non_acting_domain_tool_and_platform_rules_and_check_policy_lists_blocked_tools(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TEETH:
    1. Mandatory policy rules that cannot act at runtime fail closed with exit 78
       through real startup and --check-policy, naming the offending entry and
       what would be valid:
       - blocked_domains / allowed_domains with wildcards ('*.lever.co') or URLs
         ('https://lever.co/jobs') — refused even under allow_unknown_future_keys=True;
       - blocked_tools with typos ('undetected-chromedriver') or core unblockable
         packages ('psutil');
       - search_platforms with typos ('greenhose') or unverified ATS descriptors
         ('icims').
    2. Valid cross-machine tool blocks (['undetected_chromedriver', 'gpt4all', 'spacy'])
       are accepted on every machine, block SpaCy in TextMatcher when active, and
       appear visibly in --check-policy (both under active rules and policy.blocked_tools).
    3. Validator platform and browser vocabularies match ATSRegistry (AUTOMATION_STATUSES)
       and CANDIDATE_PRIORITY without drift.
    """
    import auto_apply.main as aa_main
    from auto_apply.adapters.secondary.discovery.ats_registry import ATSRegistry
    from auto_apply.adapters.secondary.security.os_policy_sources import (
        OSPolicySourceAdapter,
        PosixStatRecord,
    )
    from auto_apply.domain.models.browser_candidates import CANDIDATE_PRIORITY
    from auto_apply.domain.models.search_surface import VerificationStatus
    from auto_apply.domain.services.search_planner import AUTOMATION_STATUSES

    pol_dir = tmp_path / "etc" / "auto_apply" / "policies"
    pol_dir.mkdir(parents=True)
    pol_file = pol_dir / "policies.json"
    root_file_stat = PosixStatRecord(uid=0, gid=0, mode=0o100644, is_symlink=False)
    root_dir_stat = PosixStatRecord(uid=0, gid=0, mode=0o040755, is_symlink=False)

    def _make_adapter() -> OSPolicySourceAdapter:
        return OSPolicySourceAdapter(
            os_name="Linux",
            linux_etc_policy_path=pol_file,
            posix_stop_at=tmp_path,
            posix_stat_fn=lambda p, follow_symlinks=True: (
                root_file_stat if p == pol_file else root_dir_stat
            ),
            app_root_policy_path=tmp_path / "no_app_pol" / "aa_policy.json",
            recommended_paths=(),
        )

    invalid_cases: list[tuple[dict[str, Any], str, str]] = [
        (
            {"blocked_domains": ["*.lever.co"], "allow_unknown_future_keys": True},
            "*.lever.co",
            "lever.co",
        ),
        (
            {"blocked_domains": ["https://lever.co/jobs"], "allow_unknown_future_keys": True},
            "https://lever.co/jobs",
            "lever.co",
        ),
        (
            {"allowed_domains": ["https://boards.greenhouse.io/acme"]},
            "https://boards.greenhouse.io/acme",
            "boards.greenhouse.io",
        ),
        (
            {"blocked_tools": ["undetected-chromedriver"]},
            "undetected-chromedriver",
            "undetected_chromedriver",
        ),
        (
            {"blocked_tools": ["psutil"]},
            "psutil",
            "undetected_chromedriver",
        ),
        (
            {"search_platforms": ["greenhose"]},
            "greenhose",
            "greenhouse",
        ),
        (
            {"search_platforms": ["icims"]},
            "icims",
            "greenhouse",
        ),
    ]

    for payload, bad_entry, suggestion in invalid_cases:
        pol_file.write_text(json.dumps(payload), encoding="utf-8")
        capsys.readouterr()
        rc_cp = aa_main.run_main(
            argv=["--check-policy"],
            environ={"AA_DATA_DIR": str(tmp_path / "unused_data")},
            policy_adapter=_make_adapter(),
        )
        out_cp = capsys.readouterr()
        assert rc_cp == 78, f"Expected exit 78 for {payload}, got {rc_cp}\n{out_cp.out}"
        assert bad_entry in out_cp.out
        assert suggestion in out_cp.out

        rc_start = aa_main.run_main(
            argv=["--check-config"],
            environ={"AA_DATA_DIR": str(tmp_path / "unused_data")},
            policy_adapter=_make_adapter(),
        )
        out_start = capsys.readouterr()
        assert rc_start == 78
        assert bad_entry in out_start.err

    # Vocabulary drift pin against live ATSRegistry and CANDIDATE_PRIORITY:
    from auto_apply.domain.options.policy_validator import (
        VALID_AUTOMATABLE_PLATFORMS,
        VALID_BLOCKABLE_TOOLS,
        VALID_BROWSER_NAMES,
    )

    live_automatable = {
        d.name
        for d in ATSRegistry().all_descriptors()
        if d.search_restriction
        and d.search_restriction_status in {s.value for s in AUTOMATION_STATUSES}
        and VerificationStatus(d.search_restriction_status) in AUTOMATION_STATUSES
    }
    assert set(VALID_AUTOMATABLE_PLATFORMS) == live_automatable
    live_browsers = {c.browser_type for c in CANDIDATE_PRIORITY if c.browser_type != "none"}
    assert set(VALID_BROWSER_NAMES) == live_browsers
    assert {"playwright", "selenium", "camoufox", "undetected_chromedriver", "gpt4all", "spacy"} == set(
        VALID_BLOCKABLE_TOOLS
    )

    # Valid mandatory policy with blocked_tools and blocked_domains is visible in --check-policy:
    pol_file.write_text(
        json.dumps(
            {
                "blocked_tools": ["undetected_chromedriver", "spacy"],
                "blocked_domains": ["lever.co"],
                "search_platforms": ["greenhouse"],
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    rc_valid = aa_main.run_main(
        argv=["--check-policy"],
        environ={},
        policy_adapter=_make_adapter(),
    )
    valid_out = capsys.readouterr().out
    assert rc_valid == 0, valid_out
    assert "policy.blocked_tools" in valid_out
    assert "undetected_chromedriver" in valid_out
    assert "spacy" in valid_out
    assert "lever.co" in valid_out
    assert "enforced_lock" in valid_out

    # Under allow_unknown_future_keys=True, unknown future tool names are stripped into
    # IGNORED_UNKNOWN (never displayed as enforced), while valid tools stay enforced:
    pol_file.write_text(
        json.dumps(
            {
                "allow_unknown_future_keys": True,
                "blocked_tools": ["undetected_chromedriver", "future_driver_v9"],
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    rc_future = aa_main.run_main(
        argv=["--check-policy"],
        environ={},
        policy_adapter=_make_adapter(),
    )
    future_out = capsys.readouterr().out
    assert rc_future == 0, future_out
    assert "IGNORED_UNKNOWN" in future_out
    assert "future_driver_v9" in future_out
    bt_row = next(
        ln for ln in future_out.splitlines() if ln.strip().startswith("policy.blocked_tools ")
    )
    assert "undetected_chromedriver" in bt_row
    assert "future_driver_v9" not in bt_row

