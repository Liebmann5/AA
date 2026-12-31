"""Driving ports for primary CLI and GUI surfaces (`AppServices`).

Every primary adapter (`adapters/primary/cli/*` and `adapters/primary/gui/*`)
depends strictly on `auto_apply.domain.*` and its own primary-adapter siblings.
`main.py` is the sole caller of `infrastructure.composition_root`, constructing
an `AppServices` instance via `build_app_services` and passing it (or one of
its sub-ports) into the active surface.

No UI toolkit, browser driver, or optional NLP library is imported here, so
importing this module in a headless or constrained environment is instantaneous
and side-effect-free.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from auto_apply.domain.models.lifecycle import (
    InstallPlan,
    InstallReport,
    UninstallDecision,
    UninstallPlan,
    UninstallReport,
)
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.profile import UserProfile
from auto_apply.domain.models.search_query import (
    AutomationPlatformOffer,
    BuilderDefaults,
    PlatformOffer,
    QueryRequest,
    QueryResult,
    SurfaceOffer,
)
from auto_apply.domain.models.ui_contract import (
    ApprovalRequest,
    QueueSnapshot,
    SearchPlanPreview,
    SessionEventRecord,
    SessionHistoryEntry,
    SessionRequest,
    SessionSnapshot,
    SessionSummary,
)
from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort
from auto_apply.domain.ports.registry_port import RegistryPort
from auto_apply.domain.ports.research_consent_port import ResearchConsentPort

BundleVerifierFn = Callable[[Path], Any]


@runtime_checkable
class QueryBuilderPort(Protocol):
    """Pre-session and in-session search query composition contract."""

    def query_surfaces(self) -> tuple[SurfaceOffer, ...]:
        """Return every verified search surface offered by the builder."""
        ...

    def query_platforms(self) -> tuple[PlatformOffer, ...]:
        """Return every hiring platform targetable by the builder."""
        ...

    def query_defaults(self) -> BuilderDefaults:
        """Return read-only profile defaults for one-click builder fields."""
        ...

    def build_query(self, request: QueryRequest) -> QueryResult:
        """Compose search-bar text and/or a URL for one surface."""
        ...

    def build_platform_query(self, platform: str, request: QueryRequest) -> QueryResult:
        """Compose a site-restricted search for one hiring platform."""
        ...

    def build_company_query(self, url: str, request: QueryRequest) -> QueryResult:
        """Compose a tenant-scoped search from a company careers URL."""
        ...

    def resolve_query_target(
        self,
        request: QueryRequest,
        *,
        platform: str | None = None,
        company_url: str | None = None,
    ) -> QueryRequest:
        """Fold a platform or company target into its resolved site restriction."""
        ...

    def remember_query(self, request: QueryRequest) -> None:
        """Record a built query in the recent-queries list."""
        ...

    def recent_queries(self) -> tuple[QueryRequest, ...]:
        """Return remembered queries, newest first."""
        ...

    def clear_recent_queries(self) -> None:
        """Clear all remembered queries."""
        ...

    def automation_platform_vocabulary(self) -> tuple[AutomationPlatformOffer, ...]:
        """Return hiring platforms eligible for automated site-restricted search."""
        ...


@runtime_checkable
class ResearchServicesPort(Protocol):
    """Pre-session and in-session research consent, export, and key inspection."""

    @property
    def consent(self) -> ResearchConsentPort:
        """Return the active research-consent port."""
        ...

    def with_consent(self, consent: ResearchConsentPort) -> ResearchServicesPort:
        """Return a view bound to an active session's consent instance."""
        ...

    def export_bundle(self, fmt: str = "csv", export_root: Path | None = None) -> Any:
        """Export the research database into a signed/verifiable bundle."""
        ...

    def verify_bundle(self, bundle_dir: Path) -> Any:
        """Verify an exported research bundle directory offline."""
        ...

    def public_key_fingerprint(self) -> str | None:
        """Return the SHA-256 hex fingerprint of the provenance public key, or None."""
        ...


@runtime_checkable
class InstallEnginePort(Protocol):
    """Driving contract for managed installation planning and execution."""

    env: Any

    def build_plan(self) -> InstallPlan:
        """Compute the read-only install plan."""
        ...

    def execute(self, plan: InstallPlan) -> InstallReport:
        """Execute a confirmed install plan and return its report."""
        ...

    def macos_version(self) -> tuple[int, int] | None:
        """Return the host macOS `(major, minor)` tuple on Darwin, else None."""
        ...


@runtime_checkable
class UninstallEnginePort(Protocol):
    """Driving contract for uninstall planning and execution."""

    env: Any

    def build_plan(self) -> UninstallPlan:
        """Compute the read-only uninstall plan."""
        ...

    def execute(
        self,
        plan: UninstallPlan,
        decision: UninstallDecision,
        *,
        dry_run: bool = False,
    ) -> UninstallReport:
        """Execute a confirmed uninstall decision and return its report."""
        ...


@runtime_checkable
class SessionHandlePort(Protocol):
    """Runtime session controller handle returned to CLI and GUI drivers."""

    registry: RegistryPort
    orchestrator: Any

    @property
    def is_running(self) -> bool:
        """True while the background orchestrator thread is alive."""
        ...

    @property
    def research_consent(self) -> ResearchConsentPort | None:
        """Active session consent service, if wired."""
        ...

    @property
    def query_builder(self) -> QueryBuilderPort | None:
        """Active session query-builder service, if wired."""
        ...

    def initialize_session(self, ui_config: dict[str, Any] | SessionRequest) -> int:
        """Seed the session work queue and return the initial task count."""
        ...

    def start(self) -> None:
        """Start the background orchestrator thread."""
        ...

    def stop(self) -> None:
        """Request graceful stop and wait for the orchestrator loop."""
        ...

    def shutdown(self) -> None:
        """Release browser and session resources idempotently."""
        ...

    def pause(self) -> None:
        """Pause task dispatching."""
        ...

    def resume(self) -> None:
        """Resume task dispatching."""
        ...

    def provide_approval(self, context_id: str, choice: str) -> bool:
        """Resolve an open human-in-the-loop gate."""
        ...

    def set_autonomy(
        self,
        enabled: bool,
        acknowledgements: tuple[str, ...] = (),
    ) -> bool:
        """Persist the autonomy setting for subsequent sessions."""
        ...

    def autonomy(self) -> bool:
        """Return whether this session submits without per-form confirmation."""
        ...

    def snapshot(self) -> SessionSnapshot:
        """Return the current session poll snapshot."""
        ...

    def summary(self) -> SessionSummary:
        """Return the end-of-session summary projection."""
        ...

    def preview_search_plan(self, request: SessionRequest) -> SearchPlanPreview:
        """Preview the planned searches for *request* without starting a browser."""
        ...

    def queue_snapshot(self) -> QueueSnapshot:
        """Return work-queue status counts."""
        ...

    def pending_approvals(self) -> tuple[ApprovalRequest, ...]:
        """Return currently open human-in-the-loop approval requests."""
        ...

    def recent_events(self, limit: int = 50) -> tuple[SessionEventRecord, ...]:
        """Return recent projected activity records."""
        ...

    def get_stats(self) -> dict[str, Any]:
        """Return the dashboard metrics dictionary."""
        ...

    def get_current_state(self) -> str:
        """Return the current state-machine state name."""
        ...

    def get_queue_stats(self) -> dict[str, int]:
        """Return raw queue status counts."""
        ...

    def export_session_results(
        self,
        destination_dir: Path,
        *,
        overwrite: bool = False,
    ) -> Path:
        """Export current session discovered jobs as CSV."""
        ...

    def export_profile(
        self,
        name: str,
        destination_dir: Path,
        *,
        overwrite: bool = False,
    ) -> Path:
        """Export the named profile to *destination_dir*."""
        ...

    def list_session_history(self) -> tuple[SessionHistoryEntry, ...]:
        """Return past session summaries newest-first."""
        ...

    def query_surfaces(self) -> tuple[SurfaceOffer, ...]: ...

    def query_platforms(self) -> tuple[PlatformOffer, ...]: ...

    def query_defaults(self) -> BuilderDefaults: ...

    def build_query(self, request: QueryRequest) -> QueryResult: ...

    def build_platform_query(self, platform: str, request: QueryRequest) -> QueryResult: ...

    def build_company_query(self, url: str, request: QueryRequest) -> QueryResult: ...

    def resolve_query_target(
        self,
        request: QueryRequest,
        *,
        platform: str | None = None,
        company_url: str | None = None,
    ) -> QueryRequest: ...

    def remember_query(self, request: QueryRequest) -> None: ...

    def recent_queries(self) -> tuple[QueryRequest, ...]: ...

    def clear_recent_queries(self) -> None: ...


@runtime_checkable
class AppServices(Protocol):
    """Top-level application-services facade injected into CLI and GUI entry points."""

    @property
    def profile_repo(self) -> ProfileRepositoryPort:
        """Return the active profile repository."""
        ...

    @property
    def research(self) -> ResearchServicesPort:
        """Return pre-session research consent, export, and verification services."""
        ...

    def create_profile_repo(
        self,
        master_password: str | None = None,
    ) -> ProfileRepositoryPort:
        """Build or re-open the profile repository with an optional master password."""
        ...

    def get_recommended_policy(self) -> AdminPolicy | None:
        """Return the active recommended-tier policy suggestions, if any."""
        ...

    def build_registry(self, profile: UserProfile) -> RegistryPort:
        """Build the capabilities and policy registry for *profile*."""
        ...

    def build_session(
        self,
        profile: UserProfile,
        profile_repo: ProfileRepositoryPort | None = None,
    ) -> SessionHandlePort:
        """Build a fully wired session controller for *profile*."""
        ...

    def build_query_builder(
        self,
        profile: UserProfile | None = None,
    ) -> QueryBuilderPort:
        """Build the pre-session query builder service."""
        ...

    def build_search_plan_preview(
        self,
        profile: UserProfile,
        request: SessionRequest,
        registry: RegistryPort | None = None,
    ) -> SearchPlanPreview:
        """Compute an offline search-plan preview for *profile* and *request*."""
        ...

    def configure_accessibility(
        self,
        registry: RegistryPort | None = None,
    ) -> None:
        """Configure session accessibility presentation from resolved settings."""
        ...

    def validate_cli_requests(
        self,
        cli_requests: Sequence[Any],
    ) -> None:
        """Validate explicit CLI option requests against active policy locks."""
        ...

    def build_install_engine(
        self,
        *,
        root: Path | None = None,
        source: Path | None = None,
        project_origin: str = "aa",
        offline: bool = False,
        shortcut: bool = False,
        extras: tuple[str, ...] = (),
        python_request: str | None = None,
    ) -> InstallEnginePort:
        """Prepare a managed-install engine instance."""
        ...

    def build_uninstall_engine(
        self,
        *,
        is_session_running: bool = False,
    ) -> UninstallEnginePort:
        """Prepare an uninstall engine instance over the resolved environment."""
        ...


__all__ = [
    "AppServices",
    "BundleVerifierFn",
    "InstallEnginePort",
    "QueryBuilderPort",
    "ResearchServicesPort",
    "SessionHandlePort",
    "UninstallEnginePort",
]
