"""Data model for AdminPolicy — device-level configuration constraints.

AdminPolicy represents constraints configured via a local policy file.
When active in mandatory tier, non-None fields clamp stored profile settings
in memory (without modifying profile JSON on disk) and refuse conflicting
explicit command-line flags.

Important Provenance Note:
    When loaded from ``aa_policy.json`` inside the application folder, the
    policy comes from an application-folder file that is NOT protected by an
    operating-system kernel policy store on user-writable installations. Its
    ``policy_source`` is recorded honestly as
    ``"app_folder_policy_file_unprotected"``.

Active vs Planned Summary Rule:
    ``AdminPolicy.__repr__`` lists only actively enforced runtime constraints
    under ``active=[...]``. Any set field whose runtime consumer is still
    planned (such as ``force_respect_robots_txt``, ``robots_mode``, or
    ``max_external_spending_cap_usd``) is reported separately under
    ``planned=[...]``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, fields
from typing import Any, ClassVar

from auto_apply.domain.options.models import UNPROTECTED_APP_FOLDER_POLICY_SOURCE

logger = logging.getLogger(__name__)

_NON_LOCK_FIELDS: frozenset[str] = frozenset(
    {
        "allow_unknown_future_keys",
        "created_at",
        "created_by",
        "policy_version",
        "enforcement_tier",
        "policy_source",
    }
)


@dataclass
class AdminPolicy:
    """Device-level configuration constraints and policy metadata."""

    PLANNED_LOCK_FIELDS: ClassVar[frozenset[str]] = frozenset(
        {
            "force_respect_robots_txt",
            "robots_mode",
            "max_external_spending_cap_usd",
        }
    )

    # -- Browser constraints ------------------------------------------------
    allowed_browsers: list[str] | None = None
    blocked_tools: list[str] | None = None

    # -- Session & daily limits ---------------------------------------------
    max_applications_per_session: int | None = None
    daily_application_limit: int | None = None

    # -- Behavior overrides -------------------------------------------------
    force_headless: bool | None = None

    # -- Safety & compliance overrides --------------------------------------
    force_humanization: bool | None = None
    force_respect_robots_txt: bool | None = None
    robots_mode: str | None = None
    min_action_delay_seconds: float | None = None

    # -- Domain navigation rules --------------------------------------------
    allowed_domains: list[str] | None = None
    blocked_domains: list[str] | None = None

    # -- Interaction behaviour ----------------------------------------------
    motion_profile: str | None = None

    # -- Search scope -------------------------------------------------------
    search_platforms: list[str] | None = None

    # -- Data collection ----------------------------------------------------
    disable_research_collection: bool | None = None

    # -- Policy & external spending controls --------------------------------
    allow_environment_overrides: bool | None = None
    allow_custom_browser_binaries: bool | None = None
    allow_debug_unredacted_console: bool | None = None
    allow_plaintext_export: bool | None = None
    allow_audit_discovery: bool | None = None
    max_external_spending_cap_usd: float | None = None
    allow_unknown_future_keys: bool = False

    # -- Arbitrary config overrides -----------------------------------------
    config_overrides: dict[str, Any] = field(default_factory=dict)

    # -- Metadata & provenance ----------------------------------------------
    created_at: str | None = None
    created_by: str | None = None
    policy_version: str = "1.0.0"
    enforcement_tier: str = "mandatory"
    policy_source: str = UNPROTECTED_APP_FOLDER_POLICY_SOURCE

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AdminPolicy:
        """Deserialize an AdminPolicy from a dictionary, ignoring unknown keys."""
        known_fields = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in known_fields}
        return cls(**filtered)

    @classmethod
    def empty(cls) -> AdminPolicy:
        """Return a no-constraint AdminPolicy."""
        return cls()

    def to_dict(self) -> dict[str, Any]:
        """Serialize this policy to a JSON-serializable dictionary."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize this policy to a formatted JSON string."""
        return json.dumps(self.to_dict(), indent=indent)

    @property
    def is_mandatory(self) -> bool:
        """Return True only when this policy comes from an enforced mandatory tier."""
        return self.enforcement_tier != "recommended"

    def is_browser_allowed(self, browser_name: str) -> bool:
        """Return True if this browser is permitted by mandatory policy."""
        if not self.is_mandatory or self.allowed_browsers is None:
            return True
        return browser_name.lower() in [b.lower() for b in self.allowed_browsers]

    def is_tool_blocked(self, tool_name: str) -> bool:
        """Return True if this tool is explicitly blocked by mandatory policy."""
        if not self.is_mandatory or self.blocked_tools is None:
            return False
        return tool_name.lower() in [t.lower() for t in self.blocked_tools]

    def get_session_limit(self, user_limit: int | None, default_limit: int) -> int:
        """Return the effective max applications per session."""
        user_effective = user_limit if user_limit is not None else default_limit
        if self.is_mandatory and self.max_applications_per_session is not None:
            return min(user_effective, self.max_applications_per_session)
        return user_effective

    def is_field_locked(self, field_name: str) -> bool:
        """Return True if the given policy constraint field is locked by mandatory policy."""
        if not self.is_mandatory or field_name in _NON_LOCK_FIELDS:
            return False
        value = getattr(self, field_name, None)
        if field_name == "config_overrides":
            return bool(value)
        return value is not None

    def active_constraint_labels(self) -> tuple[str, ...]:
        """Return summary labels for set fields that are actively enforced at runtime."""
        labels = [
            f
            for f in [
                "allowed_browsers" if self.allowed_browsers is not None else None,
                "blocked_tools" if self.blocked_tools is not None else None,
                "max_apps" if self.max_applications_per_session is not None else None,
                "daily_cap" if self.daily_application_limit is not None else None,
                "force_headless" if self.force_headless else None,
                "force_humanization" if self.force_humanization else None,
                f"min_delay={self.min_action_delay_seconds}s"
                if self.min_action_delay_seconds is not None
                else None,
                f"allowed_domains={len(self.allowed_domains)}"
                if self.allowed_domains is not None
                else None,
                f"blocked_domains={len(self.blocked_domains)}"
                if self.blocked_domains is not None
                else None,
                f"motion={self.motion_profile}"
                if self.motion_profile is not None
                else None,
                f"platforms={len(self.search_platforms)}"
                if self.search_platforms is not None
                else None,
                "no_research" if self.disable_research_collection else None,
                "no_env_overrides"
                if self.allow_environment_overrides is False
                else None,
                "no_custom_binaries"
                if self.allow_custom_browser_binaries is False
                else None,
                "no_debug_console"
                if self.allow_debug_unredacted_console is False
                else None,
                "no_plaintext_export"
                if self.allow_plaintext_export is False
                else None,
                "no_audit_discovery"
                if self.allow_audit_discovery is False
                else None,
                f"overrides({len(self.config_overrides)})"
                if self.config_overrides
                else None,
            ]
            if f is not None
        ]
        return tuple(labels)

    def planned_constraint_labels(self) -> tuple[str, ...]:
        """Return summary labels for set fields whose runtime consumer is planned."""
        labels = [
            f
            for f in [
                "force_robots_txt" if self.force_respect_robots_txt else None,
                f"robots_mode={self.robots_mode}"
                if self.robots_mode is not None
                else None,
                f"max_spend_usd={self.max_external_spending_cap_usd}"
                if self.max_external_spending_cap_usd is not None
                else None,
            ]
            if f is not None
        ]
        return tuple(labels)

    def has_any_constraint(self) -> bool:
        """Return True if any constraint field on this policy is set."""
        return bool(self.active_constraint_labels() or self.planned_constraint_labels())

    def __repr__(self) -> str:
        active = self.active_constraint_labels()
        planned = self.planned_constraint_labels()
        tier_label = "active" if self.is_mandatory else "recommended"
        active_part = f"{tier_label}=[{', '.join(active) or 'none'}]"
        if planned:
            return (
                f"AdminPolicy({active_part}, planned=[{', '.join(planned)}], "
                f"source={self.policy_source})"
            )
        return f"AdminPolicy({active_part}, source={self.policy_source})"
