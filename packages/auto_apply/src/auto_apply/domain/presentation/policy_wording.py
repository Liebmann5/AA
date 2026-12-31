"""Single source of truth for source-aware policy lock and suggestion wording.

Ensures every UI surface, CLI summary, and refusal message names the real OS
policy store when mandatory and never claims organisation enforcement for a
recommended or user-writable policy file.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.options.models import (
    ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
    LINUX_ETC_POLICY_SOURCE,
    MACOS_APP_SUPPORT_REC_POLICY_SOURCE,
    MACOS_LIBRARY_POLICY_SOURCE,
    MACOS_MANAGED_PREFS_POLICY_SOURCE,
    MANAGED_ROOT_REC_POLICY_SOURCE,
    PROGRAMDATA_POLICY_SOURCE,
    UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
    USER_CONFIG_POLICY_SOURCE,
    WINDOWS_HKLM_POLICY_SOURCE,
    XDG_SYSTEM_REC_POLICY_SOURCE,
)

_MANDATORY_SOURCE_LABELS: Mapping[str, str] = MappingProxyType(
    {
        WINDOWS_HKLM_POLICY_SOURCE: r"Windows Registry HKLM\SOFTWARE\Policies\AutoApply",
        MACOS_MANAGED_PREFS_POLICY_SOURCE: "macOS Managed Preferences",
        MACOS_LIBRARY_POLICY_SOURCE: "/Library/Application Support/AutoApply/policies/policies.json",
        LINUX_ETC_POLICY_SOURCE: "/etc/auto_apply/policies/policies.json",
        ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE: "admin-protected aa_policy.json",
    }
)

_RECOMMENDED_SOURCE_LABELS: Mapping[str, str] = MappingProxyType(
    {
        PROGRAMDATA_POLICY_SOURCE: r"C:\ProgramData\AutoApply\aa_policy.json",
        MACOS_APP_SUPPORT_REC_POLICY_SOURCE: "/Library/Application Support/AutoApply/aa_policy.json",
        XDG_SYSTEM_REC_POLICY_SOURCE: "/etc/xdg/auto_apply/aa_policy.json",
        USER_CONFIG_POLICY_SOURCE: "user config aa_policy.json",
        MANAGED_ROOT_REC_POLICY_SOURCE: "managed install aa_policy.json",
        UNPROTECTED_APP_FOLDER_POLICY_SOURCE: "application-folder aa_policy.json",
    }
)


def describe_policy_source(policy_source: str | None, *, is_mandatory: bool = True) -> str:
    """Return a plain human-readable description of a policy store."""
    src = (policy_source or "").strip()
    if is_mandatory:
        if src in _MANDATORY_SOURCE_LABELS:
            return _MANDATORY_SOURCE_LABELS[src]
        return "local policy (not OS-protected)"
    if src in _RECOMMENDED_SOURCE_LABELS:
        return _RECOMMENDED_SOURCE_LABELS[src]
    return src or "recommended policy file"


def format_policy_lock_badge(policy: AdminPolicy | None) -> str:
    """Format a widget lock suffix for an active mandatory policy, or '' when unlocked."""
    if policy is None or not policy.is_mandatory:
        return ""
    src = policy.policy_source
    if src in _MANDATORY_SOURCE_LABELS:
        return f"Locked by OS policy ({_MANDATORY_SOURCE_LABELS[src]})"
    return "Locked by local policy (not OS-protected)"


def format_policy_banner(policy: AdminPolicy | None) -> str:
    """Format the top banner in Settings when a mandatory or recommended policy exists."""
    if policy is None:
        return ""
    if policy.is_mandatory:
        label = describe_policy_source(policy.policy_source, is_mandatory=True)
        return (
            f"Some settings are locked by OS policy ({label}) and cannot be changed here."
        )
    rec_label = describe_policy_source(policy.policy_source, is_mandatory=False)
    return (
        f"Suggested defaults loaded from {rec_label} (editable — your saved profile choices win)."
    )


def format_recommended_suggestion_note(policy: AdminPolicy | None) -> str:
    """Format the provenance label for a recommended-tier policy suggestion."""
    if policy is None or policy.is_mandatory:
        return ""
    rec_label = describe_policy_source(policy.policy_source, is_mandatory=False)
    return f"Suggested by your organisation ({rec_label}, editable)"


def lasting_os_mandatory_store_hint(os_name: str) -> str:
    """Return the lasting admin-protected mandatory policy location for an OS."""
    low = os_name.strip().lower()
    if low.startswith("win"):
        return r"HKLM\SOFTWARE\Policies\AutoApply"
    if low in {"darwin", "macos", "mac"}:
        return (
            "/Library/Managed Preferences/org.autoapply.AutoApply.plist (MDM) or "
            "/Library/Application Support/AutoApply/policies/policies.json (non-MDM)"
        )
    return "/etc/auto_apply/policies/policies.json"


__all__ = (
    "describe_policy_source",
    "format_policy_banner",
    "format_policy_lock_badge",
    "format_recommended_suggestion_note",
    "lasting_os_mandatory_store_hint",
)
