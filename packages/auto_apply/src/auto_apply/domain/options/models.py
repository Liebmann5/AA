"""Pure standard-library value objects for option specifications and provenance.

Defines immutable option contracts, external-provider compliance specifications,
and per-option resolution provenance records with zero external dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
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

POLICY_CONFLICT_EXIT_CODE: int = 78

# Honest policy-source identifier for the application-folder policy file, which
# resides in the application directory and is not protected by an OS kernel ACL
# on user-writable installations.
UNPROTECTED_APP_FOLDER_POLICY_SOURCE: str = "app_folder_policy_file_unprotected"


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

    def format_default_label(self) -> str:
        """Render the option's safest default value with the explicit default label."""
        return f"{_format_default_value(self.default)} (default)"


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


class PolicyViolationError(Exception):
    """Raised when a runtime action violates an active policy or mode boundary."""


class PolicyLockConflictError(Exception):
    """Raised when an explicit CLI flag conflicts with an active policy lock."""

    exit_code: int = POLICY_CONFLICT_EXIT_CODE

    def __init__(self, *, flag: str, policy_key: str, locked_value: Any) -> None:
        self.flag = flag
        self.policy_key = policy_key
        self.locked_value = locked_value
        message = (
            f"Refusing run: CLI flag {flag} conflicts with active policy lock "
            f"{policy_key}={locked_value!r}"
        )
        super().__init__(message)


__all__ = (
    "ExternalProviderSpec",
    "LockKind",
    "OptionAudience",
    "OptionScope",
    "OptionSourceLayer",
    "OptionSpec",
    "OptionStatus",
    "POLICY_CONFLICT_EXIT_CODE",
    "PolicyLockConflictError",
    "PolicyViolationError",
    "ProviderAuthScheme",
    "ProviderComplianceMeta",
    "ProviderTier",
    "ResolvedOptionValue",
    "UNPROTECTED_APP_FOLDER_POLICY_SOURCE",
    "ValueKind",
)
