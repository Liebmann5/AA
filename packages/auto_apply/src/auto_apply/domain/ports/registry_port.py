"""Port for accessing the capabilities registry from the application layer.

This protocol defines the minimal interface that SessionController needs
from the infrastructure's CapabilitiesRegistry.  By depending on this port
instead of the concrete class the circular dependency is removed and the
hexagonal rule (application must not import from infrastructure) is satisfied.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from auto_apply.domain.models.environment import EnvironmentCapabilities
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.profile import UserProfile
from auto_apply.domain.models.resources import RuntimeProfile
from auto_apply.domain.models.session_plan import SessionPlan


@runtime_checkable
class RegistryPort(Protocol):
    """Contract for querying the session's runtime capabilities and configuration.

    Concrete implementation: CapabilitiesRegistry in infrastructure/registry.py.
    """

    def get_active_profile(self) -> UserProfile:
        """Return the user profile active for this session."""
        ...

    def get_runtime_profile(self) -> RuntimeProfile:
        """Return the resolved runtime profile (browser, concurrency, ...)."""
        ...

    def get_all_effective_config(self) -> dict:
        """Return a copy of the fully merged configuration dictionary."""
        ...

    def get_effective_config(self, key: str, default: Any = None) -> Any:
        """Return a single effective-config value by key."""
        ...

    def is_research_offered(self) -> bool:
        """Return True if research is OFFERED on this device/build.

        Says nothing about consent — the collection decision is the consent
        service's should_collect().
        """
        ...

    def is_research_enabled(self) -> bool:
        """Deprecated alias for is_research_offered(). The old name claimed
        to answer "has the user opted in"; it never measured consent."""
        ...

    def discovery_requires_live_browser(self) -> bool:
        """Return True if the active PageAccessStrategy requires a live browser."""
        ...

    def get_session_plan(self) -> SessionPlan:
        """Return the frozen SessionPlan for the current session."""
        ...

    def get_admin_policy(self) -> AdminPolicy | None:
        """Return the active AdminPolicy, or None if none is configured."""
        ...

    def get_environment_capabilities(self) -> EnvironmentCapabilities:
        """Return the detected environment capabilities snapshot."""
        ...

    def get_allowed_browsers(self) -> list[str]:
        """Return the list of browsers allowed in the current environment."""
        ...

    def apply_config_override(self, key: str, value: Any) -> None:
        """Apply a single enforcement override to the effective configuration.

        The public write-path for policy enforcement — components must not
        mutate the registry's private config attribute directly.
        """
        ...
