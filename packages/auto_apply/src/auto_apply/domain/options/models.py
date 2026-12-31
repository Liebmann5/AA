"""Pure standard-library value objects for option specifications and provenance.

Defines immutable option contracts, external-provider compliance specifications,
install trust tiers, policy validation exceptions, and per-option resolution
provenance records with zero external dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Literal, Mapping, TypeAlias

ValueKind: TypeAlias = Literal[
    "bool",
    "int",
    "float",
    "str",
    "list_str",
    "list_float",
    "mapping",
]

OptionScope: TypeAlias = Literal[
    "session",
    "profile",
    "device",
    "provider",
]

OptionAudience: TypeAlias = Literal[
    "basic",
    "advanced",
    "accessibility",
    "research",
    "policy",
]

LockKind: TypeAlias = Literal[
    "exact",
    "ceiling",
    "floor",
    "allowlist",
    "blocklist",
    "none",
]

OptionStatus: TypeAlias = Literal["active", "planned"]

OptionSourceLayer: TypeAlias = Literal[
    "default",
    "recommended_policy",
    "stored_profile",
    "environment",
    "cli_flag",
    "policy_lock",
    "low_resource_clamp",
]

ProviderTier: TypeAlias = Literal[
    "free_public",
    "keyed_free",
    "paid_metered",
]

ProviderAuthScheme: TypeAlias = Literal[
    "none",
    "api_key_header",
    "basic",
    "bearer",
    "oauth_pkce",
]

RecommendedOutcomeStatus: TypeAlias = Literal[
    "APPLIED",
    "OVERRIDDEN_BY_PROFILE",
    "NOT_APPLIED",
]


class InstallTrustTier(str, Enum):
    """Evidence-based classification of the running AutoApply installation."""

    OS_ENFORCED = "OS_ENFORCED"
    HOST_PERSONAL = "HOST_PERSONAL"
    PORTABLE_OWNER = "PORTABLE_OWNER"
    DEV_CHECKOUT = "DEV_CHECKOUT"


POLICY_CONFLICT_EXIT_CODE: int = 78

# Canonical policy-source identifiers assigned strictly by the verified loader
# (never trusted from incoming JSON/plist fields).
WINDOWS_HKLM_POLICY_SOURCE: str = "windows_hklm_registry"
MACOS_MANAGED_PREFS_POLICY_SOURCE: str = "macos_managed_preferences"
MACOS_LIBRARY_POLICY_SOURCE: str = "macos_library_policies"
LINUX_ETC_POLICY_SOURCE: str = "linux_etc_policies"
ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE: str = "app_folder_policy_file_admin_protected"
UNPROTECTED_APP_FOLDER_POLICY_SOURCE: str = "app_folder_policy_file_unprotected"
PROGRAMDATA_POLICY_SOURCE: str = "programdata_policy_file"
MACOS_APP_SUPPORT_REC_POLICY_SOURCE: str = "macos_app_support_policy_file"
XDG_SYSTEM_REC_POLICY_SOURCE: str = "xdg_system_policy_file"
USER_CONFIG_POLICY_SOURCE: str = "user_config_policy_file"
MANAGED_ROOT_REC_POLICY_SOURCE: str = "managed_root_policy_file"

MANDATORY_OS_POLICY_SOURCES: frozenset[str] = frozenset(
    {
        WINDOWS_HKLM_POLICY_SOURCE,
        MACOS_MANAGED_PREFS_POLICY_SOURCE,
        MACOS_LIBRARY_POLICY_SOURCE,
        LINUX_ETC_POLICY_SOURCE,
        ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE,
    }
)

TRUST_TIER_FALSE_ON_OS_ENFORCED_KEYS: frozenset[str] = frozenset(
    {
        "policy.allow_environment_overrides",
        "policy.allow_custom_browser_binaries",
    }
)


def _format_default_value(value: Any) -> str:
    if isinstance(value, tuple):
        return str(list(value))
    if isinstance(value, MappingProxyType):
        return str(dict(value))
    return str(value)


@dataclass(frozen=True)
class OptionSpec:
    """Declarative specification for one configuration option."""

    key: str
    value_kind: ValueKind
    default: Any
    default_safety_reason: str
    scope: OptionScope = "session"
    audience: OptionAudience = "basic"
    lockable: bool = False
    lock_kind: LockKind = "none"
    policy_key: str | None = None
    enforcement_points: tuple[str, ...] = ()
    choices: tuple[Any, ...] | None = None
    min_value: float | None = None
    max_value: float | None = None
    unit: str | None = None
    live_reload: bool = False
    research_manifest_field: str | None = None
    status: OptionStatus = "active"
    planned_owner: str | None = None
    include_in_runtime_defaults: bool = True

    def __post_init__(self) -> None:
        if not self.key.strip():
            raise ValueError("OptionSpec.key must be non-empty")
        if len(self.default_safety_reason.strip()) < 20:
            raise ValueError(
                f"OptionSpec({self.key!r}) requires a substantive default_safety_reason"
            )
        if self.lockable:
            if self.lock_kind == "none" or not self.policy_key:
                raise ValueError(
                    f"Lockable OptionSpec({self.key!r}) must declare lock_kind and policy_key"
                )
            if not self.enforcement_points:
                raise ValueError(
                    f"Lockable OptionSpec({self.key!r}) must declare enforcement_points"
                )
        if self.status == "planned" and not (self.planned_owner and self.planned_owner.strip()):
            raise ValueError(
                f"Planned OptionSpec({self.key!r}) must declare planned_owner"
            )

    def effective_default_for_tier(
        self,
        trust_tier: InstallTrustTier | None = None,
    ) -> Any:
        """Return the safest default for the active installation trust tier."""
        if (
            trust_tier == InstallTrustTier.OS_ENFORCED
            and self.key in TRUST_TIER_FALSE_ON_OS_ENFORCED_KEYS
        ):
            return False
        return self.default

    def format_default_label(
        self,
        trust_tier: InstallTrustTier | None = None,
    ) -> str:
        """Render the option's safest default value with the explicit default label."""
        val = self.effective_default_for_tier(trust_tier)
        return f"{_format_default_value(val)} (default)"


@dataclass(frozen=True)
class ProviderComplianceMeta:
    """Compliance metadata recorded for an optional external provider."""

    endpoint_pattern: str
    intended_use: str
    terms_review_required: bool = True
    sends_personal_data: bool = False


@dataclass(frozen=True)
class ExternalProviderSpec:
    """Specification for an optional outside API provider (free, keyed, or paid)."""

    provider_id: str
    display_name: str
    tier: ProviderTier
    auth_scheme: ProviderAuthScheme
    compliance: ProviderComplianceMeta
    enabled_by_default: bool = False
    spending_cap_usd_default: float = 0.0
    rate_ceiling_rpm_default: int = 20
    requires_vault_secret: bool = False

    def __post_init__(self) -> None:
        if not self.provider_id.strip():
            raise ValueError("ExternalProviderSpec.provider_id must be non-empty")
        if self.enabled_by_default is not False:
            raise ValueError(
                f"ExternalProviderSpec({self.provider_id!r}): enabled_by_default "
                "must be False so no outside API is contacted without explicit opt-in"
            )
        if self.spending_cap_usd_default != 0.0:
            raise ValueError(
                f"ExternalProviderSpec({self.provider_id!r}): spending_cap_usd_default "
                "must be 0.0 so no external charges can occur by default"
            )


@dataclass(frozen=True)
class ResolvedOptionValue:
    """Provenance record for one resolved option after policy and hardware passes."""

    key: str
    effective_value: Any
    source_layer: OptionSourceLayer
    stored_value: Any = None
    has_stored_value: bool = False
    from_explicit_cli_flag: bool = False
    was_clamped: bool = False
    clamped_by_policy_source: str | None = None
    status: OptionStatus = "active"


@dataclass(frozen=True)
class UnknownPolicyKeyRecord:
    """Records an unknown policy key stripped under allow_unknown_future_keys=True."""

    key: str
    policy_source: str


@dataclass(frozen=True)
class RecommendedKeyOutcome:
    """Reports how one key from a recommended-tier policy was handled."""

    policy_key: str
    option_key: str | None
    status: RecommendedOutcomeStatus
    reason: str


class PolicyViolationError(Exception):
    """Raised when a runtime action violates an active policy or mode boundary."""


class PolicyBootstrapError(Exception):
    """Base error for fail-closed mandatory OS policy load or validation failures."""

    exit_code: int = POLICY_CONFLICT_EXIT_CODE

    def __init__(self, message: str, *, policy_source: str = "mandatory_policy") -> None:
        self.policy_source = policy_source
        super().__init__(message)


class PolicyPermissionError(PolicyBootstrapError):
    """Raised when a mandatory OS policy store has unsafe ownership, ACL, or symlinks."""


class PolicySyntaxError(PolicyBootstrapError):
    """Raised when a mandatory OS policy store contains malformed JSON/plist/registry syntax."""


class PolicySchemaError(PolicyBootstrapError):
    """Raised when a mandatory OS policy store has invalid value types, ranges, or unknown keys."""


class PolicyLockConflictError(PolicyBootstrapError):
    """Raised when an explicit CLI flag or unverifiable override conflicts with an active lock."""

    exit_code: int = POLICY_CONFLICT_EXIT_CODE

    def __init__(
        self,
        *,
        flag: str,
        policy_key: str,
        locked_value: Any,
        policy_source: str = "mandatory_policy",
        detail: str | None = None,
    ) -> None:
        self.flag = flag
        self.policy_key = policy_key
        self.locked_value = locked_value
        message = detail or (
            f"Refusing run: CLI flag {flag} conflicts with active policy lock "
            f"{policy_key}={locked_value!r}"
        )
        super().__init__(message, policy_source=policy_source)


__all__ = (
    "ADMIN_PROTECTED_APP_FOLDER_POLICY_SOURCE",
    "ExternalProviderSpec",
    "InstallTrustTier",
    "LINUX_ETC_POLICY_SOURCE",
    "LockKind",
    "MACOS_APP_SUPPORT_REC_POLICY_SOURCE",
    "MACOS_LIBRARY_POLICY_SOURCE",
    "MACOS_MANAGED_PREFS_POLICY_SOURCE",
    "MANAGED_ROOT_REC_POLICY_SOURCE",
    "MANDATORY_OS_POLICY_SOURCES",
    "OptionAudience",
    "OptionScope",
    "OptionSourceLayer",
    "OptionSpec",
    "OptionStatus",
    "POLICY_CONFLICT_EXIT_CODE",
    "PROGRAMDATA_POLICY_SOURCE",
    "PolicyBootstrapError",
    "PolicyLockConflictError",
    "PolicyPermissionError",
    "PolicySchemaError",
    "PolicySyntaxError",
    "PolicyViolationError",
    "ProviderAuthScheme",
    "ProviderComplianceMeta",
    "ProviderTier",
    "RecommendedKeyOutcome",
    "RecommendedOutcomeStatus",
    "ResolvedOptionValue",
    "TRUST_TIER_FALSE_ON_OS_ENFORCED_KEYS",
    "UNPROTECTED_APP_FOLDER_POLICY_SOURCE",
    "USER_CONFIG_POLICY_SOURCE",
    "UnknownPolicyKeyRecord",
    "ValueKind",
    "WINDOWS_HKLM_POLICY_SOURCE",
    "XDG_SYSTEM_REC_POLICY_SOURCE",
)
