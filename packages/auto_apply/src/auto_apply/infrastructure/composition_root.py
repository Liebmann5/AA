"""Composition root — the only wiring layer.

This module is the ONLY place in the codebase that may import from both
``adapters/`` and ``domain/`` simultaneously. Every concrete adapter,
filter, engine, and port dependency is constructed here and injected into
the components that need them.

`CapabilitiesRegistry` is re-exported here for backward compatibility; new
code should import it directly from `auto_apply.infrastructure.registry`.

Example:
    >>> from auto_apply.infrastructure.composition_root import build_orchestrator
    >>> orchestrator = build_orchestrator(registry)
    >>> orchestrator.run()
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
import auto_apply.domain.config as _domain_config
from auto_apply.domain.presentation.i18n import configure_locale
from auto_apply.application.services.mathematical_web_analyzer import MathematicalWebAnalyzer
from auto_apply.domain.config import (
    IS_FROZEN,
    ensure_data_dirs,
    get_install_root,
    get_run_mode,
)
from auto_apply.domain.exceptions import BrowserSetupError
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.timing import BehaviorParameters
from auto_apply.domain.ports.browser_port import BrowserInterface
from auto_apply.domain.ports.navigation_port import InterruptionHandlerPort, NullInterruptionHandler
from auto_apply.infrastructure.registry import CapabilitiesRegistry
from auto_apply.infrastructure.browser_cascade import BrowserCascade
from auto_apply.infrastructure.driver_registry import DriverRegistry
from auto_apply.infrastructure.browser_lease_manager import BrowserLeaseManager
from auto_apply.adapters.secondary.browser.selenium_provider import SeleniumProvider
from auto_apply.adapters.secondary.browser.playwright_provider import PlaywrightProvider

if TYPE_CHECKING:
    from auto_apply.domain.models.ui_contract import (
        SearchPlanPreview,
        SessionRequest,
    )
    from auto_apply.application.agent.orchestrator import AgentOrchestrator
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.application.services.research_consent import ResearchConsentManager
    from auto_apply.domain.ports.app_services_port import (
        AppServices,
        InstallEnginePort,
        QueryBuilderPort,
        ResearchServicesPort,
        SessionHandlePort,
        UninstallEnginePort,
    )
    from auto_apply.domain.ports.nlp_engine_port import NLPEnginePort
    from auto_apply.domain.ports.page_copy_port import PageCopierPort
    from auto_apply.application.services.session_controller import SessionController
    from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort
    from auto_apply.domain.ports.registry_port import RegistryPort
    from auto_apply.domain.ports.research_consent_port import ResearchConsentPort
    from auto_apply.application.services.instance_registry import InstanceRegistry
    from auto_apply.application.services.data_processing.submit_intent_journal import (
        SubmitIntentJournal,
    )
    from auto_apply.adapters.secondary.research.research_exporter import (
        ExportResult,
    )
    from auto_apply.adapters.secondary.research.research_verifier import (
        VerifyResult,
    )
    from auto_apply.domain.models.replay import ReplayReport
    from auto_apply.application.services.query_builder import QueryBuilderService

# Re-export so existing callers don't break.
__all__ = [
    "CapabilitiesRegistry",
    "ConcreteAppServices",
    "ConcreteResearchServices",
    "build_app_services",
    "build_orchestrator",
    "build_page_copier",
    "build_query_builder",
    "build_research_consent",
    "build_search_plan_preview",
    "build_session",
    "build_session_controller",
    "export_research_bundle",
    "research_public_key_fingerprint",
    "run_replay",
    "verify_research_bundle",
]

logger = logging.getLogger(__name__)


def _build_default_nlp_engine(prefer_small: bool) -> "NLPEnginePort":
    """Lazily resolve the SpaCy or rule-based NLP adapter on first TextMatcher use."""
    from auto_apply.adapters.secondary.nlp.spacy_nlp_adapter import (  # noqa: PLC0415
        build_nlp_engine,
    )

    return build_nlp_engine(prefer_small=prefer_small)


def _wire_default_secondary_adapters() -> None:
    """Register process-default secondary adapters for application I/O seams."""
    from auto_apply.adapters.secondary.network.http_probes import (  # noqa: PLC0415
        download_url_to_file,
        head_probe_url,
        resolve_external_ip,
    )
    from auto_apply.adapters.secondary.os.file_lock_adapter import (  # noqa: PLC0415
        OSFileLockAdapter,
        windows_onedrive_registry_roots,
    )
    from auto_apply.adapters.secondary.os.platform_inspector import (  # noqa: PLC0415
        PlatformInspector,
    )
    from auto_apply.adapters.secondary.os.subprocess_runner import (  # noqa: PLC0415
        SubprocessRunnerAdapter,
    )
    from auto_apply.application.services.auditing.network_auditor import (  # noqa: PLC0415
        set_default_ip_resolver,
    )
    from auto_apply.application.services.install.engine import (  # noqa: PLC0415
        set_default_install_io,
    )
    from auto_apply.application.services.instance_registry import (  # noqa: PLC0415
        set_default_host_resolver,
    )
    from auto_apply.application.services.profile_lock import (  # noqa: PLC0415
        set_default_lock_backend,
    )
    from auto_apply.application.services.session_controller import (  # noqa: PLC0415
        set_default_connectivity_probe,
    )
    from auto_apply.application.services.text_matching import (  # noqa: PLC0415
        set_default_nlp_factory,
    )
    from auto_apply.application.services.uninstall.finisher import (  # noqa: PLC0415
        set_default_process_runner,
    )

    runner = SubprocessRunnerAdapter()
    set_default_lock_backend(OSFileLockAdapter(), windows_onedrive_registry_roots)
    set_default_install_io(process_runner=runner, downloader=download_url_to_file)
    set_default_process_runner(runner)
    set_default_host_resolver(PlatformInspector.hostname)
    set_default_nlp_factory(_build_default_nlp_engine)
    set_default_ip_resolver(resolve_external_ip)
    set_default_connectivity_probe(head_probe_url)


_wire_default_secondary_adapters()

# --------------------------------------------------------------------------
# CONSTANTS
# --------------------------------------------------------------------------

# BrowserLeaseManager MUST always be created with max_concurrent=1.
# The lease wraps a SINGLE shared browser driver instance.  Any value above 1
# permits concurrent access to the same instance, which is the exact bug the
# lease exists to prevent.  Never derive this from config or session plan.
_MAX_LEASES_PER_SHARED_DRIVER = 1


def _search_engine_hosts() -> tuple[str, ...] | None:
    """Hosts of the search engines in the bundled search-surface catalog.

    Job boards are not engines. None when the catalog cannot be read (each
    consumer then keeps its own pinned fallback).
    """
    try:
        from urllib.parse import urlparse  # noqa: PLC0415

        from auto_apply.adapters.secondary.discovery.search_surface_registry import (  # noqa: PLC0415
            list_surface_names,
            load_surface_bundled,
        )

        hosts: set[str] = set()
        for surface_name in list_surface_names():
            try:
                spec = load_surface_bundled(surface_name)
            except Exception:
                continue
            if spec.kind != "engine":
                continue
            host = urlparse(spec.homepage).netloc.lower().removeprefix("www.")
            if host:
                hosts.add(host)
        return tuple(sorted(hosts)) or None
    except Exception as exc:
        logger.debug("composition_root: engine-host derivation unavailable: %s", exc)
        return None


def _posting_reader():
    """The reader of a posting's own structured data (StructuredPostingPort).

    pagecomp is vendored and standard-library only, so this is baseline, not
    an enhancement. None (the card's values are kept) only if it cannot load.
    """
    try:
        from auto_apply.adapters.secondary.perception.pagecomp_posting import (  # noqa: PLC0415
            PagecompPostingReader,
        )
        return PagecompPostingReader()
    except Exception as exc:
        logger.warning("composition_root: posting reader unavailable: %s", exc)
        return None


def _build_ats_registry():
    """Load the ATS descriptor registry once per build site.

    Called by build_orchestrator (for the workflows) and by
    build_session_controller (for the query builder), so platform identity
    stays single-sourced in resources/ats/*.yaml and neither site constructs
    its own list. Returns None when the descriptors cannot be loaded — every
    consumer degrades on None already.
    """
    try:
        from auto_apply.adapters.secondary.discovery.ats_registry import (  # noqa: PLC0415
            ATSRegistry,
        )
        return ATSRegistry()
    except Exception as _exc:
        logger.debug("composition_root: ATSRegistry unavailable: %s", _exc)
        return None


def _build_search_planner(plan, ats_registry):
    """Build the site-restricted search planner — one builder, shared by the
    session (build_orchestrator) and the plan preview.

    Plain data in, nothing else: engine specs come from the bundled catalog
    (a user override must never change automated bytes), platform data comes
    from the ATS registry. Any failure degrades to no planner, which leaves
    the default query path untouched.
    """
    try:
        from auto_apply.adapters.secondary.discovery.search_surface_registry import (  # noqa: PLC0415
            list_surface_names,
            load_surface_bundled,
        )
        from auto_apply.domain.services.search_planner import (  # noqa: PLC0415
            PlatformTarget,
            SearchPlanner,
        )

        engine_specs = {}
        for surface_name in list_surface_names():
            try:
                spec = load_surface_bundled(surface_name)
            except Exception:
                continue
            if spec.automation_url is not None:
                engine_specs[surface_name] = spec

        platform_targets = {}
        if ats_registry is not None:
            for descriptor in ats_registry.all_descriptors():
                platform_targets[descriptor.name] = PlatformTarget(
                    name=descriptor.name,
                    restriction=descriptor.search_restriction,
                    status=descriptor.search_restriction_status,
                    engines=tuple(
                        getattr(descriptor, "search_restriction_engines", ()) or ()
                    ),
                )

        return SearchPlanner(
            engine_specs=engine_specs,
            platform_targets=platform_targets,
            is_terminal=(
                ats_registry.is_terminal_page if ats_registry is not None else None
            ),
            strategy_name=plan.site_search_strategy,
        )
    except Exception as exc:
        logger.warning(
            "composition_root: search planner unavailable — ATS-targeted "
            "planning is disabled: %s",
            exc,
        )
        return None


def _warn_if_legacy_research_db() -> None:
    """Warn when a pre-relocation research database exists.

    The collector used to write USER_DATA_DIR / <filename>; the one home is
    now RESEARCH_DB_PATH (research/ under the data directory). No real user
    can have research data (consent has no production caller), so this is a
    signpost for developer machines, not a migration: AA never moves or
    deletes the old file — its -wal sidecar may hold the only copy of its
    last rows. The path is derived from RESEARCH_DB_PATH's parts so the
    filename literal stays spelled in exactly one src file (domain/config).
    """
    res_db = _cfg_path("RESEARCH_DB_PATH")
    legacy = res_db.parent.parent / res_db.name
    if legacy == res_db or not legacy.exists():
        return
    logger.warning(
        "Legacy research database found at %s — it is no longer read or "
        "written. Research data now lives at %s. AA will not move or delete "
        "the old file; move it yourself if you want the rows, delete it if "
        "not.",
        legacy,
        res_db,
    )


def build_research_consent(
    registry: CapabilitiesRegistry | None = None,
) -> "ResearchConsentManager":
    """Build the research-consent service — the one answer to "is research on?".

    Two call sites:
      * build_orchestrator / build_session_controller, which pass the session
        registry so the offered flag and the admin policy come from the
        enforced three-tier merge (PolicyEnforcement has already run inside
        registry.build());
      * the user surfaces (GUI settings, CLI) BEFORE any session exists,
        which pass nothing — the offered flag is the runtime default and the
        admin policy is read from disk directly.

    The returned service records grant()/withdraw() in the consent database;
    grants take effect at the next session build. A service a session was
    built with also stops the running observer on withdrawal, and the
    controller stops it at shutdown (FORK 3).

    Args:
        registry: The session registry, or None for pre-session use.
    """
    from auto_apply.adapters.secondary.research.sqlite_consent_repository import (  # noqa: PLC0415
        SqliteConsentRepository,
    )
    from auto_apply.application.services.research_consent import (  # noqa: PLC0415
        ResearchConsentManager,
    )

    if registry is not None:
        is_offered = bool(registry.is_research_offered())
        policy = registry.get_admin_policy()
    else:
        from auto_apply.adapters.secondary.persistence.policy_manager import (  # noqa: PLC0415
            PolicyManager,
        )
        from auto_apply.infrastructure.registry import _RUNTIME_DEFAULTS  # noqa: PLC0415

        is_offered = bool(_RUNTIME_DEFAULTS.get("enable_research_collection", True))
        policy = PolicyManager.load_admin_policy()

    from auto_apply.adapters.secondary.security.data_protection import (  # noqa: PLC0415
        provision_research_salt,
        read_research_salt,
    )
    from auto_apply.domain.services.research_identity import (  # noqa: PLC0415
        configure_salt_file_reader,
    )

    # Wire the ONE salt-file seam (V1): the domain resolves through this
    # reader; the manager provisions through this callable. Both point at
    # the secondary adapter where the salt lives, beside the key.
    configure_salt_file_reader(
        lambda: read_research_salt(_cfg_path("RESEARCH_SALT_PATH"))
    )

    RESEARCH_DB_PATH = _cfg_path("RESEARCH_DB_PATH")
    repo = SqliteConsentRepository(
        consent_db_path=_cfg_path("USER_DATA_DIR") / "research_consent.db",
        research_db_path=RESEARCH_DB_PATH,
        provenance_key_path=_cfg_path("PROVENANCE_KEY_PATH"),
        page_copies_dir=_cfg_path("PAGE_COPIES_DIR"),
        research_salt_path=_cfg_path("RESEARCH_SALT_PATH"),
    )
    admin_prohibited = (
        policy is not None
        and getattr(policy, "is_mandatory", True) is True
        and getattr(policy, "disable_research_collection", None) is True
    )
    return ResearchConsentManager(
        repo,
        is_offered=is_offered,
        admin_prohibited=admin_prohibited,
        provision_salt=lambda: provision_research_salt(
            _cfg_path("RESEARCH_SALT_PATH")
        ),
    )


def _positive_int_setting(registry: CapabilitiesRegistry, key: str) -> int:
    """A positive int setting from the effective config; anything else falls
    back to runtime_defaults.yaml's value (via the parity-pinned
    _RUNTIME_DEFAULTS), never to a second literal here (Absolute Rule 2)."""
    from auto_apply.infrastructure.registry import _RUNTIME_DEFAULTS  # noqa: PLC0415

    value = registry.get_effective_config(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return int(_RUNTIME_DEFAULTS[key])
    return value


def build_page_copier(
    registry: CapabilitiesRegistry,
    consent_service: "ResearchConsentManager",
    profile: object,
    research_active: bool,
) -> "PageCopierPort":
    """Expire old page copies, then build the session's page copier (item 6).

    Expiry runs on EVERY build, whatever the consent state: copies kept
    before the person turned page copies off (choosing to keep them) still
    reach their deletion date. A copier that keeps pages is built only when
    research is actually recording this session AND the person agreed to
    page copies; it re-reads that agreement before every copy, and the
    background writer re-reads it before every write, so turning copies off
    mid-session stops the next one. Anything else gets NullPageCopier,
    which reads and keeps nothing.

    Writes go through QueuedPageCopyStore: vetting reads and cleans the
    page, the disk work happens on a background writer ("Non-Blocking by
    Design", docs/research_module/index.md).
    """
    from datetime import date  # noqa: PLC0415

    from auto_apply.adapters.secondary.research.queued_page_store import (  # noqa: PLC0415
        QueuedPageCopyStore,
    )
    from auto_apply.adapters.secondary.research.warc_page_store import (  # noqa: PLC0415
        WarcPageStore,
    )
    from auto_apply.application.services.page_copier import (  # noqa: PLC0415
        NullPageCopier,
        PageCopier,
        own_details,
    )
    from auto_apply.domain.models.page_copy import derive_nonce  # noqa: PLC0415
    from auto_apply.domain.services.research_identity import (  # noqa: PLC0415
        ResearchSaltError,
        resolve_research_salt,
    )

    keep_days = _positive_int_setting(registry, "page_copy_keep_days")
    max_mb = _positive_int_setting(registry, "page_copy_max_mb")
    store = WarcPageStore(_cfg_path("PAGE_COPIES_DIR"), max_bytes=max_mb * 1024 * 1024)
    try:
        expired = store.expire(date.today(), keep_days)
        if expired:
            logger.info("Page copies | deleted %d copies older than %d days", expired, keep_days)
    except Exception as exc:  # noqa: BLE001 — expiry retries at the next build
        logger.warning("Page copies | expiry failed (%s); retried next session", type(exc).__name__)

    if not research_active or not consent_service.should_copy_pages():
        return NullPageCopier()
    try:
        key = resolve_research_salt().encode("utf-8")
    except ResearchSaltError:
        # should_collect() checked the key; one that vanished since means no
        # copies, not copies under a weaker nonce.
        logger.warning("Page copies | research key unavailable; no copies this session")
        return NullPageCopier()
    values, names = own_details(getattr(profile, "personal_info", None))
    logger.info("Page copies | on: cleaned job pages are kept on this device")
    return PageCopier(
        QueuedPageCopyStore(store, allowed=consent_service.should_copy_pages),
        own_values=values,
        own_names=names,
        allowed=consent_service.should_copy_pages,
        nonce=lambda content: derive_nonce(key, content),
    )


def export_research_bundle(fmt: str = "csv", export_root: Path | None = None) -> "ExportResult":
    """Export the research database as one verifiable bundle — the consent
    screens' route to the exporter (FORK 5).

    Primary adapters may not import the secondary exporter
    (tests/architecture/test_safety_pins.py EXPECTED_REACHES), so the CLI
    research screen and the GUI research window call this helper instead.
    main.py's --export-research keeps its own inline path; both construct
    the same ResearchExporter over the same two paths.

    Callers check domain.config.RESEARCH_DB_PATH.exists() first for the
    nothing-to-export case — the exporter opens the database read-only and
    raises for a missing file, which a screen should never have to render.

    Args:
        fmt: 'csv', 'ndjson', or 'parquet'. A plain str, validated here,
            because the ExportFormat Literal lives in the secondary adapter
            the screens may not import.
        export_root: Where the bundle directory is written. Defaults to
            REPORTS_DIR (inside the data home). The uninstaller passes the
            user's chosen folder — a bundle written inside the data home
            would be deleted moments later.

    Raises:
        ValueError: For an unknown format.
        ExportError: For any database or filesystem failure (a missing
            optional dependency degrades to CSV instead — that is not an
            error here, exactly as in main.py's --export-research).
    """
    from auto_apply.adapters.secondary.research.research_exporter import (  # noqa: PLC0415
        ExportFormat,
        ResearchExporter,
    )

    # A typed lookup narrows the plain str to the exporter's Literal without
    # a cast or a type: ignore.
    formats: dict[str, ExportFormat] = {"csv": "csv", "ndjson": "ndjson", "parquet": "parquet"}
    if fmt not in formats:
        raise ValueError(
            f"Unsupported format {fmt!r}. Accepted values: csv, ndjson, parquet"
        )
    exporter = ResearchExporter(
        db_path=_cfg_path("RESEARCH_DB_PATH"),
        export_root=export_root or _cfg_path("REPORTS_DIR"),
        provenance_key_path=_cfg_path("PROVENANCE_KEY_PATH"),
    )
    return exporter.export(formats[fmt])


def research_public_key_fingerprint() -> str | None:
    """The installation's research public-key fingerprint, for both consent
    surfaces to show (F5): SHA-256 of the raw public key bytes, hex.

    Read-only — opening a consent screen must never mint a key, so this
    returns None when no key exists yet (one is generated the first time
    research data is recorded or a bundle is exported).
    """
    from auto_apply.adapters.secondary.security.data_protection import (  # noqa: PLC0415
        read_public_key_fingerprint,
    )

    return read_public_key_fingerprint(_cfg_path("PROVENANCE_KEY_PATH"))


def verify_research_bundle(bundle_dir: Path) -> "VerifyResult":
    """Verify a research export bundle offline — the CLI's route to the
    verifier, mirroring export_research_bundle (primary adapters may not
    import the secondary adapters directly)."""
    from auto_apply.adapters.secondary.research.research_verifier import (  # noqa: PLC0415
        verify_bundle,
    )

    return verify_bundle(bundle_dir)


def run_replay(corpus_dir: Path, out_dir: Path | None = None) -> "ReplayReport":
    """Replay a corpus of kept page copies and write the artifact (item 7).

    No browser, no network, no research database and no research key: the
    replay is a pure function of the corpus and this AA version
    (domain/services/replay.py). Composition only — the corpus reader, the
    byte-exact writer and the version are chosen here.

    Args:
        corpus_dir: A folder of ``*.warc.gz`` page copies (for example
            AA's own ``research/page_copies``, or a corpus someone shared).
        out_dir: Where to write; default ``reports/replay_<corpus digest
            prefix>`` in AA's data folder, so the same corpus always lands
            in the same place.

    Raises:
        FileNotFoundError: corpus_dir is not a folder.
    """
    import platform  # noqa: PLC0415
    from importlib import metadata  # noqa: PLC0415

    from auto_apply.adapters.secondary.research.replay_artifact_dir import (  # noqa: PLC0415
        ReplayArtifactDir,
    )
    from auto_apply.adapters.secondary.research.warc_replay_corpus import (  # noqa: PLC0415
        WarcReplayCorpus,
    )
    from auto_apply.application.services.replay_service import (  # noqa: PLC0415
        ReplayService,
    )

    try:
        aa_version = metadata.version("auto_apply")
    except metadata.PackageNotFoundError:
        aa_version = "unknown"

    def sink_for(corpus_digest: str) -> ReplayArtifactDir:
        return ReplayArtifactDir(
            out_dir or _cfg_path("REPORTS_DIR") / f"replay_{corpus_digest[:12]}"
        )

    return ReplayService(
        WarcReplayCorpus(corpus_dir),
        sink_for,
        aa_version=aa_version,
        environment={
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "os": platform.system(),
        },
    ).run()


# --------------------------------------------------------------------------
# MAIN WIRING FUNCTION
# --------------------------------------------------------------------------

def _profile_slug(name: str) -> str:
    """A file-name-safe form of a profile name (journal and lock files)."""
    import re  # noqa: PLC0415

    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(name or "")).strip("._")[:64]
    return slug or "default"


def build_submit_journal(profile_name: str, effective_config: Any) -> "SubmitIntentJournal":
    """The profile's submission journal and lock (Phase 0, P0-3).

    One journal per profile in ``JOURNALS_DIR``. When AA's data folder lies in
    a documented sync root (OneDrive, Dropbox, Google Drive), the journal
    refuses to arm — so nothing is submitted — unless the person opted in
    (``storage.allow_synced_profile: true`` or ``AA_ALLOW_SYNCED_PROFILE=1``);
    a warning is logged either way. Startup, discovery and vetting are never
    blocked by it.
    """
    from auto_apply.application.services.data_processing.submit_intent_journal import (  # noqa: PLC0415
        SubmitIntentJournal,
    )
    from auto_apply.application.services.profile_lock import (  # noqa: PLC0415
        ProfileLock,
        detect_sync_root,
        synced_override,
    )

    slug = _profile_slug(profile_name)
    storage = effective_config.get("storage") if isinstance(effective_config, dict) else None
    policy_cfg = effective_config.get("policy") if isinstance(effective_config, dict) else None
    allow_env = (
        bool(policy_cfg.get("allow_environment_overrides", True))
        if isinstance(policy_cfg, dict)
        else True
    )
    journals_dir = _cfg_path("JOURNALS_DIR")
    synced = detect_sync_root(journals_dir)
    refusal = None
    if synced:
        if synced_override(storage, allow_env_overrides=allow_env):
            logger.warning(
                "build_submit_journal: AA's data folder is inside a synced folder (%s); "
                "submitting is allowed because the person opted in. Two machines on "
                "one synced profile can still submit twice.", synced,
            )
        else:
            refusal = synced
            logger.warning(
                "build_submit_journal: AA's data folder is inside a synced folder (%s); "
                "AA will not submit from it (storage.allow_synced_profile or "
                "AA_ALLOW_SYNCED_PROFILE=1 allows it).", synced,
            )
    return SubmitIntentJournal(
        journals_dir / f"{slug}.journal",
        str(profile_name or ""),
        ProfileLock(journals_dir / f"{slug}.lock"),
        synced_root=refusal,
    )


def build_orchestrator(  # noqa: PLR0914
    registry: CapabilitiesRegistry,
    driver: "BrowserInterface | None" = ...,  # type: ignore[assignment]
    research_consent: "ResearchConsentManager | None" = None,
    submit_journal: "SubmitIntentJournal | None" = None,
) -> "AgentOrchestrator":
    """Assembles and returns a fully wired AgentOrchestrator.

    This is the single authorised place in the codebase that may import from
    both ``adapters/`` and ``domain/`` simultaneously. Every concrete adapter,
    filter, engine, and port dependency is constructed here and injected into
    the components that need them. Callers receive an orchestrator that is
    ready to call ``.run()``.

    Wiring order:
        0. Browser cascade → driver or None
        1. Persistence adapters — DatabaseManager, JobRepository, GeoDatabaseRepository
        2. Domain filters       — ThrottlingFilter, SpatialLocationFilter, logic filters
        3. Shared ports         — perception, interaction, reasoning, interrupt policy
        4. Discovery providers  — GoogleProvider, BingProvider, IndeedProvider
        4b. Workflows           — DiscoveryWorkflow, VettingWorkflow, ApplicationsWorkflow
        5. Capability profile   — built from registry + driver status, injected into DB
        6. AgentOrchestrator    — dispatches each TaskType to its workflow

    Args:
        registry: A fully initialised CapabilitiesRegistry for this environment.
        driver: Pre-acquired browser driver. Pass ``None`` to skip the cascade
            entirely (construction-only callers and tests — no perception or
            interaction adapters are built then). Omit to run the cascade.
        research_consent: The session's consent service, built by the caller
            via :func:`build_research_consent` so the SAME instance can be
            injected into the SessionController (mid-session withdrawal and
            shutdown reach the running observer through it). None builds an
            internal one — fine for construction-only callers, but nothing
            outside this function can then stop the observer.

    Ownership:
        The returned orchestrator owns the acquired driver's lifetime from
        this point. It is released exactly once, by
        ``AgentOrchestrator.shutdown()`` — reached from run()'s own exit and
        from ``SessionController.shutdown()``. Callers must not close the
        driver themselves.

    Returns:
        A fully wired AgentOrchestrator ready to call ``.run()``.

    Raises:
        BrowserSetupError: When the browser cascade ran and no driver could be
            acquired. STATIC_ASSISTED and the static-fetch discovery strategy
            are deleted (ruled 2026-09-08): a degraded session that can only
            idle and fail is worse for the user than an accurate refusal up
            front. Callers that pass ``driver=None`` explicitly (construction-
            only paths and tests) bypass this refusal by sentinel.
    """
    # ── 0. Browser cascade → driver or None ──────────────────────────────────
    from auto_apply.adapters.secondary.browser.playwright_adapter import (  # noqa: PLC0415
        PlaywrightAdapter,
    )
    from auto_apply.adapters.secondary.browser.selenium_adapter import (  # noqa: PLC0415
        SeleniumAdapter,
    )

    # Build BehaviorParameters early so we can seed randomness for providers
    # and adapters — must happen before any browser instance is created.
    _effective_config = registry.get_all_effective_config()
    # Every database's durability for its medium (Phase 0): storage.medium.
    from auto_apply.adapters.secondary.persistence.durable_sqlite import (  # noqa: PLC0415
        configure_durability,
    )

    _storage_cfg = _effective_config.get("storage")
    configure_durability(
        _storage_cfg.get("medium", "auto") if isinstance(_storage_cfg, dict) else "auto"
    )
    behavior_params = BehaviorParameters.from_config(_effective_config)

    from auto_apply.application.services.policy_guard import (  # noqa: PLC0415
        RuntimePolicyGuard,
    )
    from auto_apply.application.services.preflight import (  # noqa: PLC0415
        SessionPreFlight,
    )
    from auto_apply.infrastructure.resilient_driver import (  # noqa: PLC0415
        ResilientDriver,
    )

    plan = registry.get_session_plan()
    _preflight_summary = SessionPreFlight.summarize_provenance(
        registry.get_all_option_provenance()
    )
    if _preflight_summary.clamped_keys:
        logger.debug(
            "Session pre-flight clamped keys | keys=%s sources=%s",
            _preflight_summary.clamped_keys,
            _preflight_summary.policy_sources,
        )
    policy_guard = RuntimePolicyGuard(
        admin_policy=registry.get_admin_policy(),
        effective_config=_effective_config,
        execution_mode=plan.execution_mode,
    )

    _cascade_skipped = driver is not ...
    if _cascade_skipped:
        # Caller supplied a driver (or explicit None) — skip the cascade.
        if isinstance(driver, ResilientDriver):
            driver.set_policy_guard(policy_guard)
    else:
        driver_registry = DriverRegistry()
        try:
            driver_registry.register(SeleniumProvider())
        except Exception as _exc:
            logger.warning("build_orchestrator: SeleniumProvider registration failed: %s", _exc)
        try:
            driver_registry.register(PlaywrightProvider())
        except Exception as _exc:
            logger.warning("build_orchestrator: PlaywrightProvider registration failed: %s", _exc)

        adapter_map = {
            "selenium": lambda raw: SeleniumAdapter(
                raw,
                rng=behavior_params.make_rng("selenium.adapter"),
            ),
            "playwright": lambda raw: PlaywrightAdapter(
                page=raw,
                browser=raw._pw_browser,
                playwright=raw._pw_playwright,
                rng=behavior_params.make_rng("playwright.adapter"),
                handle_timeout_ms=_positive_int_setting(
                    registry, "js_handle_timeout_ms"
                ),
            ),
        }

        # Re-register providers with seeded RNG instances
        try:
            driver_registry.register(
                SeleniumProvider(rng=behavior_params.make_rng("selenium.provider"))
            )
        except Exception as _exc:
            logger.warning("build_orchestrator: SeleniumProvider registration failed: %s", _exc)
        try:
            driver_registry.register(
                PlaywrightProvider()  # PlaywrightProvider does not use randomness yet
            )
        except Exception as _exc:
            logger.warning("build_orchestrator: PlaywrightProvider registration failed: %s", _exc)

        cascade = BrowserCascade(
            registry,
            driver_registry=driver_registry,
            adapter_map=adapter_map,
            policy_guard=policy_guard,
        )
        driver = cascade.acquire_driver()

    if driver is None and not _cascade_skipped:
        # The cascade ran and could not produce a driver. STATIC_ASSISTED and
        # the static-fetch discovery strategy are deleted (ruled 2026-09-08):
        # a degraded session that can only idle and fail is worse for the user
        # than an accurate refusal up front. Refuse here, before any session
        # machinery is constructed.
        _refuse_no_browser(registry, cascade)

    # ── Audit observer (defined before its first use) ─────────────────────
    # Observation only: records what extraction saw, never changes it.
    from auto_apply.application.services.auditing.discovery_math_auditor import (  # noqa: PLC0415
        DiscoveryMathAuditor,
    )

    _dev_cfg = _effective_config.get("developer")
    _audit_disc = (
        bool(_dev_cfg.get("audit_discovery", False))
        if isinstance(_dev_cfg, dict)
        else False
    )
    DiscoveryMathAuditor.configure(enabled=_audit_disc)
    _extraction_observer = DiscoveryMathAuditor()

    # ── Build the mathematical perception adapter (only when a live browser exists) ──
    math_perception_port = None
    if driver is not None:
        try:
            from auto_apply.adapters.secondary.perception.math_dom_adapter import MathDOMAdapter  # noqa: PLC0415
            math_perception_port = MathDOMAdapter(browser=driver, observer=_extraction_observer)
        except Exception as _exc:
            logger.debug("build_orchestrator: MathDOMAdapter unavailable: %s", _exc)

    # ── Shared MathematicalWebAnalyzer (injected into engines) ─────────────────
    math_analyzer = MathematicalWebAnalyzer(perception_port=math_perception_port) if math_perception_port is not None else None

    # ── 1. Persistence adapters ───────────────────────────────────────────────
    from auto_apply.adapters.secondary.persistence.database import (  # noqa: PLC0415
        DatabaseManager,
    )
    from auto_apply.adapters.secondary.persistence.geodatabase import (  # noqa: PLC0415
        GeoDatabaseRepository,
    )
    from auto_apply.adapters.secondary.persistence.job_repository import (  # noqa: PLC0415
        JobRepository,
    )

    db_manager = DatabaseManager()
    job_repo = JobRepository(db_manager)
    geo_db = GeoDatabaseRepository(_cfg_path("_GEO_DB_PATH"))

    # ── 2. Domain filters — injected with their port dependencies ─────────────
    from auto_apply.domain.vetting.logic_filters import (  # noqa: PLC0415
        CompanyBlacklistFilter,
        LocationLogicFilter,
        TitleLogicFilter,
    )
    from auto_apply.domain.vetting.spatial_filter import (  # noqa: PLC0415
        SpatialLocationFilter,
    )
    from auto_apply.domain.vetting.throttling_filter import (  # noqa: PLC0415
        ThrottlingFilter,
    )

    profile = registry.get_active_profile()

    # ── Activate the session locale ──────────────────────────────────────────
    # The i18n subsystem defaults to en/US/USD until configured. The GUI wires
    # this for its own labels, but a headless or CLI session never does, so
    # every non-GUI run ignored ApplicationConfig.locale and es.json was never
    # loaded. Read the profile's locale here and let None fall through to
    # detect_locale() -- which is exactly what configure_locale already does.
    # This keeps the user's reading language separate from any job jurisdiction:
    # only the interface language is set here.
    _app_config = getattr(profile, "app_config", None)
    _profile_locale = getattr(_app_config, "locale", None)
    configure_locale(language=_profile_locale)
    configure_accessibility_presentation(registry)
    resources = registry.get_runtime_profile()

    filter_pipeline = [
        ThrottlingFilter(
            profile,
            job_repo,
            cooldown_days_default=registry.get_effective_config(
                "cooldown_days_default", 180
            ),
            # Both caps read through the typed EffectiveConfig — the first
            # two live callers of get_effective_settings().
            # daily_application_limit: the per-local-day cap, counted across
            # sessions since local midnight (converted to UTC). Sourced from
            # the daily knob, NOT from max_applications_per_session — those are different windows, and
            # feeding the session number in here made a user's configured
            # daily limit a dead write while silently capping every day at the
            # session number. The session cap is enforced separately by
            # AgentOrchestrator._session_cap_reached, so both still apply.
            # max_applications_per_company: YAML default 3; AdminPolicy has
            # no per-company field, so no policy clamp applies to this knob.
            daily_application_limit=(
                registry.get_effective_settings().daily_application_limit
            ),
            max_applications_per_company=(
                registry.get_effective_settings().max_applications_per_company
            ),
        ),
        SpatialLocationFilter(profile, geo_db),
        LocationLogicFilter(profile),
        CompanyBlacklistFilter(profile),
        TitleLogicFilter(profile),
    ]

    # ── 2b. NLP text matching — one shared instance across all workflows ───────
    from auto_apply.application.services.text_matching import TextMatcher  # noqa: PLC0415

    _active_policy = registry.get_admin_policy()
    if _active_policy is not None and _active_policy.is_tool_blocked("spacy"):
        from auto_apply.adapters.secondary.nlp.spacy_nlp_adapter import (  # noqa: PLC0415
            RuleBasedNLPAdapter,
        )

        text_matcher = TextMatcher(
            prefer_small=registry.is_low_resource_environment(),
            nlp_engine=RuleBasedNLPAdapter(),
        )
    else:
        text_matcher = TextMatcher(prefer_small=registry.is_low_resource_environment())
    _search_prefs = getattr(profile, "search_preferences", None)
    _profile_skills = getattr(_search_prefs, "skills", []) or []
    if _profile_skills:
        text_matcher.load_skills_vocabulary(_profile_skills)

    # ── 2c. GPT4All text generation adapter (lazy-loaded on first call) ────────
    from auto_apply.adapters.secondary.reasoning.gpt4all_adapter import (  # noqa: PLC0415
        GPT4AllAdapter,
    )

    from auto_apply.domain.models.effective_config import EffectiveConfig  # noqa: PLC0415

    _filter_config = registry.get_all_effective_config()
    _gpt4all_blocked = (
        _active_policy is not None and _active_policy.is_tool_blocked("gpt4all")
    )
    if registry.is_low_resource_environment() or _gpt4all_blocked:
        gpt4all_adapter = None
    else:
        _gpt_settings = EffectiveConfig.from_mapping(_filter_config).gpt4all
        _gpt_model_dir = (
            Path(_gpt_settings.models_dir)
            if _gpt_settings.models_dir.strip()
            else _cfg_path("GPT4ALL_MODELS_DIR")
        )
        gpt4all_adapter = GPT4AllAdapter(
            model_name=_gpt_settings.model,
            max_tokens=_gpt_settings.max_tokens,
            temp=_gpt_settings.temperature,
            device=_gpt_settings.device,
            model_path=str(_gpt_model_dir),
        )

    # ── 2d. NLP-powered vetting filters (ordered cheapest→most expensive) ──────
    from auto_apply.domain.vetting.experience_filter import ExperienceFilter  # noqa: PLC0415
    from auto_apply.domain.vetting.hard_skills_filter import HardSkillsFilter  # noqa: PLC0415
    from auto_apply.domain.vetting.role_alignment_filter import RoleAlignmentFilter  # noqa: PLC0415

    filter_pipeline.extend([
        ExperienceFilter(profile),
        HardSkillsFilter(profile, config=_filter_config),
        RoleAlignmentFilter(profile, similarity_port=text_matcher, config=_filter_config),
    ])

    # ── 3. Shared ports for the workflow layer ────────────────────────────────
    from auto_apply.application.agent.event_bus import EventBus  # noqa: PLC0415

    event_bus = EventBus()

    from auto_apply.adapters.secondary.interaction.human_like_adapter import (  # noqa: PLC0415
        InteractionExecutor,
    )
    from auto_apply.adapters.secondary.perception.dom_adapter import (  # noqa: PLC0415
        DOMScanner,
    )
    from auto_apply.adapters.secondary.reasoning.rule_based_adapter import (  # noqa: PLC0415
        FormSolver,
    )

    from auto_apply.domain.ports.perception_port import PerceptionPort  # noqa: PLC0415

    perception_port: PerceptionPort | None

    if driver is not None:
        perception_strategy = registry.get_effective_config("perception_strategy", "math")
        use_math = (
            perception_strategy == "math"
            or (not registry.is_low_resource_environment() and perception_strategy == "auto")
        )
        if use_math:
            from auto_apply.adapters.secondary.perception.math_perception_adapter import (  # noqa: PLC0415
                MathPerceptionAdapter,
            )
            perception_port = MathPerceptionAdapter(driver)
        else:
            perception_port = DOMScanner(driver)
    else:
        # Explicit driver=None (construction-only callers and tests): no
        # perception adapter is constructed. BS4PerceptionAdapter's only
        # consumer was this branch; it is retired with the static mode.
        # Both workflows already degrade correctly on a None perception port
        # (VettingWorkflow returns the job title; ApplicationsWorkflow guards
        # every scan_page call).
        perception_port = None

    # ── DOM readiness ─────────────────────────────────────────────────────
    # Built BEFORE the interaction tool so the tool's feed settles are
    # MEASURED (DomReadinessPort) rather than slept: one observer instance is
    # shared by the tool, the Applications engine and every form handler.
    # Budgets come from config, never from literals.
    dom_readiness = None
    if driver is not None:
        try:
            from auto_apply.adapters.secondary.interaction.dom_observer import (  # noqa: PLC0415
                DOMObserver,
            )
            _readiness_cfg = registry.get_all_effective_config()
            dom_readiness = DOMObserver(
                browser=driver,
                stability_timeout_s=_readiness_cfg.get(
                    "dom_stabilization_timeout_s", 3.0
                ),
                poll_interval_s=_readiness_cfg.get(
                    "dom_stabilization_poll_interval_s", 0.25
                ),
            )
        except Exception as _exc:
            logger.debug("build_orchestrator: DOMObserver unavailable: %s", _exc)

    # ── The shared element-interaction tool ───────────────────────────────────
    # PageActionService owns every click, all pacing, and the seeded RNG; the
    # InteractionExecutor injected into the engines delegates to it. The RNG
    # namespace is allocated unconditionally so seeded stream allocation does
    # not depend on whether a driver was acquired.
    from auto_apply.application.services.page_action.service import (  # noqa: PLC0415
        PageActionService,
    )

    interaction_pacing_rng = behavior_params.make_rng("interaction.pacing")
    motion_pointer_rng = behavior_params.make_rng("motion.pointer")
    motion_wheel_rng = behavior_params.make_rng("motion.wheel")
    host_pacing_rng = behavior_params.make_rng("discovery.host_pacing")

    # The one per-host pacing owner, shared by discovery, vetting and
    # application navigation. Its floor is the (previously unread) config
    # pair discovery.between_provider_pause_min/max; jitter is seeded.
    _host_pacer = None
    try:
        from auto_apply.application.services.host_pacing import HostPacer  # noqa: PLC0415

        _discovery_settings = registry.get_effective_settings().discovery
        _host_pacer = HostPacer(
            min_interval_s=_discovery_settings.between_provider_pause_min,
            max_interval_s=_discovery_settings.between_provider_pause_max,
            rng=host_pacing_rng,
        )
    except Exception as _exc:
        logger.warning(
            "build_orchestrator: host pacing unavailable — navigations are "
            "not per-host paced this session | %s",
            _exc,
        )

    page_action_tool = (
        PageActionService(
            browser=driver,
            registry=registry,
            rng=interaction_pacing_rng,
            pointer_rng=motion_pointer_rng,
            wheel_rng=motion_wheel_rng,
            readiness=dom_readiness,
            host_pacer=_host_pacer,
        )
        if driver is not None
        else None
    )

    interaction_port = (
        InteractionExecutor(
            driver,
            text_matcher=text_matcher,
            page_action=page_action_tool,
            readiness=dom_readiness,
        )
        if driver is not None
        else None
    )
    # ── Page-advance collaborators ────────────────────────────────────────
    # Built once and shared. Discovery adapters receive them instead of
    # importing scrolling and pagination across the layer boundary.
    _page_scroller = None
    _advancer_factory = None
    _max_pages_per_query = 1

    # ── Audit observers ───────────────────────────────────────────────────
    # Observation only: these record what extraction saw and never change
    # what it produces. Adapters receive them instead of importing the
    # auditing services across the layer boundary.
    _audit_reporter = None

    # ── Forced extraction tier (opt-in capability, off by default) ────────
    # Empty/absent/unrecognised leaves tier selection exactly as it was.
    from auto_apply.domain.models.analysis_tier import PageAnalysisTier  # noqa: PLC0415

    _forced_tier = PageAnalysisTier.from_name(
        registry.get_all_effective_config().get("force_analysis_tier")
    )
    if _forced_tier is not None:
        logger.info(
            "build_orchestrator: extraction tier forced to %s for every page",
            _forced_tier.name,
        )

    reasoning_port = FormSolver(profile, text_matcher=text_matcher)

    from auto_apply.domain.ports.interrupt_policy_port import ProfileBasedInterruptPolicy  # noqa: PLC0415
    app_config = getattr(profile, "app_config", None)
    _configured_checkpoints = getattr(app_config, "human_review_checkpoints", None)
    interrupt_policy = ProfileBasedInterruptPolicy(_configured_checkpoints)

    _ats_registry = _build_ats_registry()

    from auto_apply.domain.ports.page_understanding_port import PageUnderstandingPort  # noqa: PLC0415

    page_understanding_port: PageUnderstandingPort | None = None

    if driver is not None:
        try:
            from auto_apply.adapters.secondary.perception.math_dom_adapter import (  # noqa: PLC0415
                MathDOMAdapter,
                MathPageUnderstandingAdapter,
            )
            from auto_apply.domain.services.dom_segmentation import (  # noqa: PLC0415
                MathFormUnderstandingService,
            )
            # Reuse the same MathDOMAdapter instance we already created for
            # math_perception_port, or build a new one if we didn't create it
            # above (should not happen, but be safe).
            math_dom = math_perception_port if math_perception_port is not None else MathDOMAdapter(browser=driver, observer=_extraction_observer)
            form_svc = MathFormUnderstandingService()
            page_understanding_port = MathPageUnderstandingAdapter(math_dom, form_svc)
            # Search-results pages read by pagecomp (S6 step 1), the math
            # adapter answering everything else and any page pagecomp cannot
            # read. "legacy" in serp_reader turns it off.
            _effective = registry.get_all_effective_config()
            if str(_effective.get("serp_reader", "pagecomp")).strip().lower() == "pagecomp":
                from auto_apply.adapters.secondary.perception.pagecomp_serp import (  # noqa: PLC0415
                    PagecompSerpAdapter,
                )
                _posting_hosts = [h for d in (_ats_registry.all_descriptors() if _ats_registry else ())
                          for h in (getattr(d, "hosts", ()) or ())]
                page_understanding_port = PagecompSerpAdapter(
                    page_understanding_port, driver,
                    access=_effective.get("comprehension_access") or {},
                    posting_hosts=_posting_hosts,
                    engine_hosts=_search_engine_hosts() or (),
                )
                logger.info("build_orchestrator: search pages are read by pagecomp "
                            "(serp_reader: pagecomp; %d posting hosts)", len(set(_posting_hosts)))
        except Exception as _exc:
            # WARNING, not debug. Substituting the Null adapter silently
            # disables single-script SERP extraction for the whole session and
            # discovery falls back to the slow DOM miner with no console trace
            # of why. This exact except-swallow already hid a NameError that
            # disabled the math perception adapter on every real browser run.
            logger.warning(
                "build_orchestrator: MathPageUnderstandingAdapter could not be "
                "built (%s) — using NullPageUnderstandingAdapter. Fast SERP "
                "extraction is DISABLED for this session; discovery will use "
                "the DOM miner.", _exc,
            )
            from auto_apply.domain.ports.page_understanding_port import NullPageUnderstandingAdapter
            page_understanding_port = NullPageUnderstandingAdapter()

    # Always provide a valid port — never None.
    if page_understanding_port is None:
        from auto_apply.domain.ports.page_understanding_port import NullPageUnderstandingAdapter
        page_understanding_port = NullPageUnderstandingAdapter()

    # ── Research consent + observer ───────────────────────────────────────────
    # The consent service is built ALWAYS — it is the one answer to "is
    # research on?", for this build and (via the controller) for the user
    # surfaces. Only the AGGREGATOR is conditional, on
    # consent_service.should_collect(): consent granted and current, research
    # offered, no admin prohibition, and a salt available (FORK 1). Built
    # BEFORE the discovery providers so it can be injected into them:
    # providers hand it to the fast extractor and the SERP strategy, which
    # emit discovery-surface observations (§4b).
    from auto_apply.domain.ports.research_consent_port import (  # noqa: PLC0415
        ResearchConsentState,
    )
    from auto_apply.domain.ports.research_port import (  # noqa: PLC0415
        NullResearchObserver,
        ResearchObserverPort,
        ResearchSessionPort,
    )

    research_observer: ResearchObserverPort = NullResearchObserver()
    # The same object seen through its session-lifetime port (item 3): the
    # orchestrator stops it at teardown and reports its accounting.
    research_session: ResearchSessionPort = NullResearchObserver()

    consent_service = (
        research_consent
        if research_consent is not None
        else build_research_consent(registry)
    )
    _warn_if_legacy_research_db()

    if consent_service.is_active():
        # The salt is provisioned at grant; retry creation here so a grant
        # made when creation failed (read-only folder, transient error)
        # heals at the next session build instead of staying INACTIVE.
        consent_service.ensure_salt()

    if consent_service.should_collect():
        # Imported BEFORE the try so the `except ResearchSaltError` clause below
        # can never evaluate an unbound name: an early failure inside the try
        # would otherwise raise NameError from the handler itself.
        from auto_apply.domain.services.research_identity import (  # noqa: PLC0415
            ResearchSaltError,
        )

        try:
            from auto_apply.adapters.secondary.research.signal_aggregator import (  # noqa: PLC0415
                ResearchSignalAggregator,
            )
            RESEARCH_DB_PATH = _cfg_path("RESEARCH_DB_PATH")
            _aggregator = ResearchSignalAggregator(
                db_path=RESEARCH_DB_PATH,
                consent_version=consent_service.consent_version,
                provenance_key_path=_cfg_path("PROVENANCE_KEY_PATH"),
            )
            _aggregator.start()
            # Registered BEFORE any workflow can observe: this registration is
            # the channel that lets a mid-session withdrawal — and session
            # shutdown — stop the running aggregator (FORK 3).
            consent_service.register_observer(_aggregator)
            research_observer = _aggregator
            research_session = _aggregator
            logger.info(
                "Research pipeline active (consent granted, version=%s)",
                consent_service.consent_version,
            )
        except ResearchSaltError as _exc:
            # A granted consent must never stop AA from starting (FORK 4 —
            # Option A, ruled 2026-10-01). should_collect() already checked
            # the salt; this catch covers a salt that vanished between the
            # check and the constructor. Research stays OFF, loudly, and the
            # session continues. Rows are never written without a private
            # salt because no aggregator exists to write them.
            logger.error(
                "build_orchestrator: research consent is granted but the "
                "research salt is unavailable (%s) — research is OFF for "
                "this session. The session is not affected.",
                _exc,
            )
        except Exception as _exc:
            logger.warning(
                "Research observer failed to initialize — using NullResearchObserver: %s",
                _exc,
            )
    else:
        _consent_status = consent_service.status()
        if _consent_status.state is ResearchConsentState.INACTIVE:
            # The user granted consent and expects collection — say plainly
            # why it is not happening (the surfaces show the same reason via
            # status()).
            logger.warning(
                "Research consent granted but collection is inactive | reason=%s",
                _consent_status.reason.value,
            )
        else:
            logger.info(
                "Research collection not active | state=%s",
                _consent_status.state.value,
            )

    # ── 4. Discovery providers ────────────────────────────────────────────────
    providers = []

    if driver is not None:
        from auto_apply.adapters.secondary.discovery.providers.bing import (  # noqa: PLC0415
            BingProvider,
        )
        from auto_apply.adapters.secondary.discovery.providers.google import (  # noqa: PLC0415
            GoogleProvider,
        )
        from auto_apply.adapters.secondary.discovery.providers.indeed import (  # noqa: PLC0415
            IndeedProvider,
        )
        from auto_apply.adapters.secondary.navigation.pagination import (  # noqa: PLC0415
            InfiniteScrollStrategy,
        )

        _nav_cfg = registry.get_all_effective_config()
        _discovery_cfg = _nav_cfg.get("discovery") or {}
        _max_pages_per_query = max(
            1,
            int(
                _discovery_cfg.get(
                    "max_pages_per_query",
                    _nav_cfg.get("max_pages_per_query", 1),
                )
            ),
        )
        _page_scroller = InfiniteScrollStrategy(
            driver,
            scroller=page_action_tool,
        )

        # ── Verified page advance: one STATELESS advancer per query ─────
        # Built by a per-provider factory (the shared, stateful
        # pagination handler is retired). The URL-template rung comes from
        # the engine YAML through the existing SelectorLoader — this wires
        # that previously WIRE-LATER module. Unknown engines get no
        # template and fall through to the structural rungs.
        from auto_apply.adapters.secondary.navigation.page_advancer import (  # noqa: PLC0415
            VerifiedPageAdvancer,
        )
        from auto_apply.adapters.secondary.discovery.strategies.selector_loader import (  # noqa: PLC0415
            SelectorLoader,
        )
        from auto_apply.domain.services.url_templating import (  # noqa: PLC0415
            url_template_from_config,
        )

        _selector_loader = SelectorLoader()
        _pagination_change_timeout_s = float(
            _discovery_cfg.get("pagination_change_timeout_s", 4.0)
        )

        def _advancer_factory(engine: str):
            url_template = (
                url_template_from_config(
                    (_selector_loader.load(engine) or {}).get("pagination")
                )
                if engine
                else None
            )

            def _build() -> VerifiedPageAdvancer:
                return VerifiedPageAdvancer(
                    browser=driver,
                    page_action=page_action_tool,
                    readiness=dom_readiness,
                    url_template=url_template,
                    scroll=(
                        page_action_tool.scroll_to_bottom
                        if page_action_tool is not None
                        else None
                    ),
                    change_timeout_s=_pagination_change_timeout_s,
                    engine=engine,
                )

            return _build

        from auto_apply.application.services.auditing.reporter import (  # noqa: PLC0415
            AuditReporter,
        )

        _audit_reporter = AuditReporter(driver)

        # ── Silent-degradation detector (S8k) ─────────────────────────────
        _degradation_detector = None
        try:
            from auto_apply.adapters.secondary.persistence.harvest_baseline_repository import (  # noqa: PLC0415
                HarvestBaselineRepository,
            )
            from auto_apply.application.services.auditing.degradation_detector import (  # noqa: PLC0415
                SilentDegradationDetector,
            )

            _baseline_repo = HarvestBaselineRepository(
                _cfg_path("USER_DATA_DIR") / "harvest_baselines.db"
            )
            _degradation_detector = SilentDegradationDetector(
                baseline_store=_baseline_repo,
                config=_effective_config.get("discovery", {}),
                event_bus=event_bus,
                deterministic=plan.is_deterministic,
            )
        except Exception as _exc:
            logger.warning(
                "build_orchestrator: degradation detector unavailable — "
                "providers run without the silent-degradation guard: %s",
                _exc,
            )

        providers = [
            GoogleProvider(
                browser=driver,
                ats_registry=_ats_registry,
                page_understanding_port=page_understanding_port,
                scroller=_page_scroller,
                advancer_factory=_advancer_factory("google"),
                max_pages=_max_pages_per_query,
                observer=_extraction_observer,
                reporter=_audit_reporter,
                forced_tier=_forced_tier,
                degradation_detector=_degradation_detector,
                research_observer=research_observer,
                readiness=dom_readiness,
                page_action=page_action_tool,
                host_pacer=_host_pacer,
            ),
            BingProvider(
                browser=driver,
                page_understanding_port=page_understanding_port,
                scroller=_page_scroller,
                advancer_factory=_advancer_factory("bing"),
                max_pages=_max_pages_per_query,
                observer=_extraction_observer,
                reporter=_audit_reporter,
                forced_tier=_forced_tier,
                degradation_detector=_degradation_detector,
                research_observer=research_observer,
                readiness=dom_readiness,
                page_action=page_action_tool,
                host_pacer=_host_pacer,
            ),
            IndeedProvider(
                browser=driver,
                page_understanding_port=page_understanding_port,
                scroller=_page_scroller,
                advancer_factory=_advancer_factory("indeed"),
                max_pages=_max_pages_per_query,
                observer=_extraction_observer,
                reporter=_audit_reporter,
                forced_tier=_forced_tier,
                degradation_detector=_degradation_detector,
                research_observer=research_observer,
                readiness=dom_readiness,
                page_action=page_action_tool,
                host_pacer=_host_pacer,
            ),
        ]

    # Single-URL careers-page scraper for DISCOVER_COMPANY tasks: navigate the
    # live browser to the URL and extract listings via the math subsystem.
    # Omitted (None) without a browser — DiscoveryWorkflow degrades gracefully.
    _company_page_scraper = None
    if driver is not None and math_analyzer is not None:
        def _company_page_scraper(careers_url: str) -> list:  # noqa: F811
            driver.get(careers_url)
            return math_analyzer.extract_job_listings()

    # ── Browser lease for single shared driver ────────────────────────────────
    # Must use a hardcoded capacity of 1, never derived from any config or
    # session-plan value — see the constant definition at the top of this file.
    browser_lease = None
    if driver is not None:
        browser_lease = BrowserLeaseManager(driver, max_concurrent=_MAX_LEASES_PER_SHARED_DRIVER)

    # ── 5. Capability profile — gates task types based on driver availability ──
    _capability_profile = registry.build_capability_profile(
        driver is not None,
        research_consent=consent_service.is_active(),
        research_signals_active=research_observer.is_enabled,
    )
    db_manager.set_capability_profile(_capability_profile)
    logger.info(
        "Capability profile active | mode=%s browser=%s workers=%d",
        _capability_profile.mode_name,
        _capability_profile.browser_framework or "none",
        _capability_profile.max_browser_workers,
    )

    # ── 4b. Workflow orchestrators ────────────────────────────────────────────
    from auto_apply.application.services.data_processing.deduplication_manager import (  # noqa: PLC0415
        DeduplicationManager,
    )
    from auto_apply.application.workflows import (  # noqa: PLC0415
        ApplicationsWorkflow,
        DiscoveryWorkflow,
        VettingWorkflow,
    )

    dedup = DeduplicationManager()

    # ── Site-restricted search planner (ATS-targeted automated search) ──────
    # One builder, shared with the plan preview: engine specs come from the
    # bundled catalog (a user override must never change automated bytes),
    # platform data from the ATS registry. Any failure degrades to no
    # planner, which leaves the default query path untouched.
    _search_planner = _build_search_planner(plan, _ats_registry)

    # The discovery verifier's engine-host set, derived from the bundled
    # catalog (job boards are not engines). When unavailable, the verifier's
    # pinned fallback applies.
    _engine_hosts = _search_engine_hosts()

    # ── Deterministic RNG streams ──────────────────────────────────────────────
    # BehaviorParameters is already constructed above (see cascade section).
    apps_workflow_rng = behavior_params.make_rng("applications_workflow")

    # ── Page feedback service (learning loop) ────────────────────────────────
    from auto_apply.application.services.page_analysis_router import PageAnalysisRouter

    page_feedback_repo = None
    page_feedback_service = None
    try:
        from auto_apply.adapters.secondary.persistence.page_feedback_repository import (
            PageFeedbackRepository,
        )
        from auto_apply.application.services.page_feedback_service import (
            PageFeedbackService,
        )

        _feedback_db_path = _cfg_path("USER_DATA_DIR") / "page_feedback.db"
        page_feedback_repo = PageFeedbackRepository(_feedback_db_path)
        page_feedback_service = PageFeedbackService(page_feedback_repo)
        logger.info("build_orchestrator: page feedback service initialized")
    except Exception as _exc:
        logger.debug(
            "build_orchestrator: page feedback service unavailable — "
            "PageAnalysisRouter will use static rules only (error: %s)",
            _exc,
        )

    # ── PageAnalysisRouter with optional feedback ───────────────────────────
    page_analysis_router = PageAnalysisRouter(
        ats_registry=_ats_registry,
        feedback_service=page_feedback_service,
        forced_tier=_forced_tier,
    )

    discovery_workflow = DiscoveryWorkflow(
        profile=profile,
        providers=providers,
        task_queue=db_manager,
        event_bus=event_bus,
        dedup=dedup,
        text_matcher=text_matcher,
        ats_registry=_ats_registry,
        company_page_scraper=_company_page_scraper,
        plan=plan,
        browser_lease=browser_lease,
        research_observer=research_observer,
        provider_order_rng=behavior_params.make_rng("discovery.provider_order"),
        search_planner=_search_planner,
        engine_hosts=_engine_hosts,
        policy_guard=policy_guard,
    )

    vetting_workflow = VettingWorkflow(
        profile=profile,
        filters=filter_pipeline,
        job_repo=job_repo,
        task_queue=db_manager,
        event_bus=event_bus,
        text_matcher=text_matcher,
        text_generation_port=gpt4all_adapter,
        perception_port=perception_port,
        config=_effective_config,
        research_observer=research_observer,
        page_copier=build_page_copier(
            registry,
            consent_service,
            profile,
            research_active=not isinstance(research_observer, NullResearchObserver),
        ),
        host_pacer=_host_pacer,
        ats_registry=_ats_registry,
        posting_reader=_posting_reader(),
        policy_guard=policy_guard,
    )

    # ── Context manager — tab/window switching for offsite apply clicks ────
    # Measured 2026-09-10: this class existed (and was constructed inside
    # other adapters) but was NEVER passed to ApplicationsWorkflow, so an
    # Apply control that opened a new tab stranded AA on the posting. Built
    # here for the same reason as the lease: the composition root is the
    # only layer that may construct adapters.
    _context_manager = None
    if driver is not None:
        try:
            from auto_apply.adapters.secondary.browser.context_manager import (  # noqa: PLC0415
                ContextManager,
            )
            _context_manager = ContextManager(driver, policy_guard=policy_guard)
        except Exception as _exc:
            logger.warning(
                "build_orchestrator: ContextManager unavailable — apply "
                "clicks that open a new tab cannot be followed: %s",
                _exc,
            )

    # ApplicationsWorkflow — try to construct each optional component.
    _field_classifier = None
    _semantic_filler = None
    _webpage_analyzer = None
    _interruption_handler: InterruptionHandlerPort = NullInterruptionHandler()
    _dom_observer = None

    try:
        from auto_apply.domain.applications.field_classifier import (  # noqa: PLC0415
            FieldClassifier,
        )
        _field_classifier = FieldClassifier()
    except Exception as _exc:
        logger.debug("build_orchestrator: FieldClassifier unavailable: %s", _exc)

    try:
        from auto_apply.domain.applications.semantic_filler import (  # noqa: PLC0415
            SemanticFiller,
        )
        _semantic_filler = SemanticFiller(profile)
    except Exception as _exc:
        logger.debug("build_orchestrator: SemanticFiller unavailable: %s", _exc)

    if driver is not None:
        try:
            from auto_apply.adapters.secondary.perception.math_dom_adapter import (  # noqa: PLC0415
                MathDOMAdapter,
            )
            from auto_apply.application.services.webpage_analyzer import (  # noqa: PLC0415
                WebpageAnalyzer,
            )
            from auto_apply.domain.services.dom_segmentation import (  # noqa: PLC0415
                MathFormUnderstandingService,
            )
            _webpage_analyzer = WebpageAnalyzer(
                perception_port=MathDOMAdapter(browser=driver, observer=_extraction_observer),
                reasoning_port=MathFormUnderstandingService(),
            )
        except Exception as _exc:
            logger.debug("build_orchestrator: WebpageAnalyzer unavailable: %s", _exc)

        try:
            from auto_apply.adapters.secondary.navigation.interruption import (  # noqa: PLC0415
                InterruptionHandler,
            )
            _interruption_handler = InterruptionHandler(
                browser=driver, page_action=page_action_tool
            )
        except Exception as _exc:
            logger.warning(
                "build_orchestrator: InterruptionHandler unavailable: %s", _exc
            )

        # Reuse the single observer built above — one instance, one config
        # source, shared by the workflow and the handlers.
        _dom_observer = dom_readiness

    # ── The application step engine (read, decide, act, verify, advance) ──
    # pagecomp reads each form step through the form page adapter; the
    # shared interaction tool acts; every value is read back. Answers come
    # only from what the person declared (profile, saved answers, their
    # in-place answers this session) unless they turn on generated drafts.
    # applications.form_engine: legacy keeps the pre-2026-11 page loop.
    _form_engine = None
    _form_engine_build_error = ""
    _apps_cfg = _effective_config.get("applications")
    _apps_cfg = _apps_cfg if isinstance(_apps_cfg, dict) else {}
    if (
        driver is not None
        and page_action_tool is not None
        and str(_apps_cfg.get("form_engine", "steps")).strip().lower() != "legacy"
    ):
        try:
            from auto_apply.adapters.secondary.perception.pagecomp_form import (  # noqa: PLC0415
                PagecompFormPage,
            )
            from auto_apply.application.services.form_engine import (  # noqa: PLC0415
                FormEngineSettings,
                FormStepEngine,
                GeneratedAnswerSource,
            )
            from auto_apply.domain.applications.answers import (  # noqa: PLC0415
                ProfileAnswerSource,
                SessionAnswerMemory,
                TemplateAnswerSource,
            )

            _memory = SessionAnswerMemory()
            _known_sources: dict[str, Any] = {
                "session": _memory,
                "profile": ProfileAnswerSource(
                    profile,
                    legal_from_profile=str(
                        _apps_cfg.get("legal_answers", "profile")
                    ).strip().lower() != "ask",
                ),
                "saved": TemplateAnswerSource(profile),
            }
            if _apps_cfg.get("generated_answers") is True and gpt4all_adapter is not None:
                _known_sources["generated"] = GeneratedAnswerSource(
                    gpt4all_adapter, profile,
                    max_tokens=int(_apps_cfg.get("custom_answer_max_tokens", 150) or 150),
                )
            _order = _apps_cfg.get("answer_sources") or ["session", "profile", "saved", "generated"]
            _sources = []
            for _name in _order:
                _src = _known_sources.get(str(_name).strip().lower())
                if _src is None:
                    if str(_name).strip().lower() not in ("generated",):
                        logger.warning(
                            "build_orchestrator: unknown answer source %r in "
                            "applications.answer_sources — ignored", _name,
                        )
                    continue
                if _src not in _sources:
                    _sources.append(_src)

            def _wait_ready(seconds: float) -> object:
                if dom_readiness is None:
                    return None
                return dom_readiness.wait_for_dom_stable(timeout=seconds)

            _form_engine = FormStepEngine(
                PagecompFormPage(
                    driver, access=_effective_config.get("comprehension_access") or {},
                ),
                page_action_tool,
                _sources,
                FormEngineSettings.from_config(_effective_config),
                memory=_memory,
                wait_ready=_wait_ready,
            )
            logger.info(
                "build_orchestrator: application forms are filled by the step "
                "engine (answer sources: %s)",
                ", ".join(getattr(x, "name", "?") for x in _sources),
            )
        except Exception as _exc:
            # Fail closed (Phase 0, P0-4): the old form filler skips the
            # pre-write review, so it never stands in silently. It runs only
            # when applications.legacy_fallback is on.
            _form_engine_build_error = type(_exc).__name__
            logger.error(
                "build_orchestrator: the application step engine could not be "
                "built (%s) — applications will not be filled this session "
                "unless applications.legacy_fallback is on", _exc,
            )
            _form_engine = None

    applications_workflow = ApplicationsWorkflow(
        profile=profile,
        browser=driver,
        perception_port=perception_port,
        interaction_port=interaction_port,
        webpage_analyzer=_webpage_analyzer,
        field_classifier=_field_classifier,
        semantic_filler=_semantic_filler,
        text_matcher=text_matcher,
        file_handler=None,
        interruption_handler=_interruption_handler,
        dom_observer=_dom_observer,
        ats_registry=_ats_registry,
        job_repo=job_repo,
        task_queue=db_manager,
        event_bus=event_bus,
        interrupt_policy=interrupt_policy,
        navigation=page_action_tool,
        reasoning_port=reasoning_port,
        text_generation_port=gpt4all_adapter,
        config=_effective_config,
        research_observer=research_observer,
        browser_lease=browser_lease,       # enforce concurrency safety
        context_manager=_context_manager,  # follow new tabs after apply clicks
        rng=apps_workflow_rng,
        page_analysis_router=page_analysis_router,  # <<< NEW
        plan=plan,
        form_engine=_form_engine,
        submit_journal=(
            submit_journal if submit_journal is not None
            else build_submit_journal(getattr(profile, "profile_name", ""), _effective_config)
        ),
        form_engine_build_error=_form_engine_build_error,
        policy_guard=policy_guard,
    )

    # ── 6. Orchestrator — all dependencies injected ───────────────────────────
    from auto_apply.application.agent.orchestrator import AgentOrchestrator  # noqa: PLC0415
    from auto_apply.domain.config import CHECKPOINTS_DIR  # noqa: PLC0415
    from auto_apply.adapters.secondary.resolution.captcha_adapter import (  # noqa: PLC0415
        CaptchaResolutionService,
    )
    from auto_apply.adapters.secondary.network.network_monitor import (  # noqa: PLC0415
        NetworkHealthMonitor,
    )

    captcha_resolver = CaptchaResolutionService(registry=registry)

    # Network monitor is always created; browser monitor only when driver exists.
    network_monitor = NetworkHealthMonitor(event_bus=event_bus)
    browser_monitor = None
    if driver is not None and not registry.is_low_resource_environment():
        try:
            from auto_apply.adapters.secondary.browser.browser_monitor import (  # noqa: PLC0415
                BrowserHealthMonitor,
            )
            from auto_apply.domain.ports.liveness_port import LivenessPort  # noqa: PLC0415
            if isinstance(driver, LivenessPort):
                browser_monitor = BrowserHealthMonitor(driver=driver, event_bus=event_bus)
            else:
                logger.info(
                    "build_orchestrator: driver does not support liveness probing — "
                    "browser health monitor disabled"
                )
        except ImportError:
            logger.debug("BrowserHealthMonitor not available — skipping")
    elif driver is not None:
        logger.info(
            "build_orchestrator: low-resource environment — BrowserHealthMonitor disabled"
        )

    CHECKPOINTS_DIR.mkdir(parents=True, exist_ok=True)

    # ── Job posting resolver (RESOLVE_JOB_URL) ────────────────────────────────
    from auto_apply.application.services.job_posting_resolver import (  # noqa: PLC0415
        JobPostingResolver,
    )

    # The resolver's post-navigation idle pause is the tool's seeded macro
    # pause (the evasion behaviour module's simulate_idle_time is superseded).
    # None without a tool (no driver) degrades to no pause, which the
    # resolver already tolerates.
    job_posting_resolver = JobPostingResolver(
        idle_simulator=(
            lambda _driver, min_seconds, max_seconds: page_action_tool.macro_pause(
                min_seconds, max_seconds
            )
        )
        if page_action_tool is not None
        else None
    )

    # ── Optional CLI progress display (Wave M — Session Observability) ────────
    # Constructed here, not by the orchestrator itself, since composition_root
    # is the only layer allowed to import the concrete CLI adapter. Missing
    # TTY / piped output / library computer all degrade gracefully to None —
    # progress display is a convenience, not a requirement.
    try:
        from auto_apply.adapters.primary.cli.progress import (  # noqa: PLC0415
            SessionProgressDisplay,
        )
        progress_display = SessionProgressDisplay()
    except ImportError:
        progress_display = None

    orchestrator = AgentOrchestrator(
        profile=profile,
        resources=resources,
        registry=registry,
        task_queue=db_manager,
        db=job_repo,
        event_bus=event_bus,
        session_plan=plan,
        driver=driver,
        captcha_resolver=captcha_resolver,
        browser_monitor=browser_monitor,
        network_monitor=network_monitor,
        job_posting_resolver=job_posting_resolver,
        progress=progress_display,
        workflows={
            "DiscoveryWorkflow": discovery_workflow,
            "VettingWorkflow": vetting_workflow,
            "ApplicationsWorkflow": applications_workflow,
        },
        behavior_parameters=behavior_params,
        # The same instance the workflows observe through — aggregator or
        # Null — seen through its session-lifetime port (item 3).
        research_session=research_session,
        # The shared interaction tool, for the session tally the teardown
        # writes into the session report. None without a driver.
        page_action=page_action_tool,
        policy_guard=policy_guard,
    )

    logger.info(
        "build_orchestrator complete | providers=%d driver=%s",
        len(providers),
        "yes" if driver is not None else "no",
    )

    return orchestrator


def _refuse_no_browser(registry: CapabilitiesRegistry, cascade: BrowserCascade) -> None:
    """Refuse to build a session when no browser can be launched.

    Prints an actionable refusal to the user's terminal and raises
    BrowserSetupError so entry points exit non-zero. Detects and informs only —
    it downloads, installs, and modifies nothing on the user's machine.

    A 3-second accurate refusal is better for the worst-case user than a
    22-second session that idles and reports a failure they have to read a
    traceback to understand.
    """
    message_lines = [
        "",
        "AutoApply could not start: no usable browser was found on this machine.",
        "",
    ]

    attempt_log = cascade.get_attempt_log()
    if attempt_log:
        message_lines.append("Browsers tried:")
        for browser_name, succeeded, error in attempt_log:
            detail = f" — {error}" if error else ""
            message_lines.append(f"    [FAILED] {browser_name}{detail}")
    else:
        message_lines.append(
            "No browser or browser framework was detected on this machine, "
            "so nothing could be tried."
        )

    message_lines += [
        "",
        "AutoApply automates real websites and cannot run without a browser.",
        "What you can do:",
        "  1. Install Chrome, Firefox, or Edge (Safari on macOS), then run again.",
        "  2. Point AA at a portable browser binary instead:",
        "       AA_BROWSER_BINARY_PATH=/path/to/chrome-or-chromium",
        "       AA_FIREFOX_BINARY_PATH=/path/to/firefox",
        "     Snap-installed Firefox: point AA_FIREFOX_BINARY_PATH at the real",
        "     in-snap executable, e.g. /snap/firefox/current/usr/lib/firefox/firefox",
    ]

    policy = registry.get_admin_policy()
    # Bound to a typed local and tested with `is not None`: a getattr-with-
    # default guard was opaque to mypy here (list[str] | None reaching join).
    # Semantics: None is the ONLY "no restriction" state per AdminPolicy's own
    # contract ("None = all permitted"). An empty list is NOT "no restriction"
    # — it is the most restrictive policy there is, an administrator allowing
    # nothing, and silencing it would hide the reason AA cannot start from the
    # exact managed-machine user this refusal exists to inform.
    allowed_browsers: list[str] | None = (
        policy.allowed_browsers if policy is not None else None
    )
    if allowed_browsers is not None:
        if allowed_browsers:
            message_lines += [
                "",
                "Note: an admin policy on this machine restricts browsers to: "
                + ", ".join(allowed_browsers)
                + ". Only those will be tried.",
            ]
        else:
            message_lines += [
                "",
                "Note: an admin policy on this machine allows NO browsers. "
                "The policy must be corrected or removed before AutoApply "
                "can start.",
            ]
    message_lines.append("")

    message = "\n".join(message_lines)
    logger.error(
        "build_orchestrator: refusing startup — no browser available"
    )
    print(message, file=sys.stderr)
    raise BrowserSetupError(message)


def configure_accessibility_presentation(registry: Any = None) -> None:
    """Configure how AA's own windows present themselves to the person
    (``domain/presentation/accessibility.py``), from the one resolved
    ``accessibility`` section plus the run's signals (``AA_SCREEN_READER``,
    the OS screen-reader hint — ``infrastructure/os_accessibility.py``).

    Called with no registry before any profile exists (the CLI's first
    question), and again when the session's registry is built.
    """
    from auto_apply.domain.presentation.accessibility import (  # noqa: PLC0415
        configure_accessibility,
    )
    from auto_apply.domain.presentation.i18n import (  # noqa: PLC0415
        RTL_LANGUAGES,
        current_language,
    )
    from auto_apply.infrastructure.os_accessibility import (  # noqa: PLC0415
        presentation_settings,
    )

    section: Any = {}
    explicit: bool | None = None
    if registry is not None:
        try:
            section = registry.get_effective_config("accessibility", {}) or {}
            prefs = getattr(registry.get_active_profile(), "accessibility_preferences", None)
            explicit = getattr(prefs, "screen_reader_mode", None)
        except Exception:
            section = {}
    if not isinstance(section, dict):
        section = {}
    settings = presentation_settings(section, explicit_screen_reader=explicit)
    configure_accessibility(settings, is_rtl=current_language() in RTL_LANGUAGES)


def build_query_builder(profile: "UserProfile | None" = None) -> "QueryBuilderService":
    """Build the query-builder service — the surfaces' one route to it.

    Session path: build_session_controller passes the session's profile.
    Pre-session path (the CLI search screen): called with profile=None.

    configure_locale(language=None) auto-detects the OS locale and is a
    no-op once any caller configured one, so the builder's labels render as
    text, never as raw keys, whether or not a session is running. It logs
    one INFO line ("Locale configured") the first time it runs.
    """
    from auto_apply.domain.presentation.i18n import configure_locale  # noqa: PLC0415
    from auto_apply.application.services.query_builder import QueryBuilderService  # noqa: PLC0415
    from auto_apply.adapters.secondary.discovery.search_surface_registry import (  # noqa: PLC0415
        list_surface_names,
        load_surface,
    )

    configure_locale(language=None)
    return QueryBuilderService(
        profile=profile,
        load_spec=load_surface,
        list_names=list_surface_names,
        ats_registry=_build_ats_registry(),
    )


def build_search_plan_preview(
    profile: "UserProfile",
    request: "SessionRequest",
    registry: "CapabilitiesRegistry | RegistryPort | None" = None,
) -> "SearchPlanPreview":
    """Build the pre-session plan preview for both surfaces.

    Builds (or reuses) the capabilities registry so the preview reflects the
    same three-tier config merge and any admin lock the session would get,
    then plans with the same planner build_orchestrator uses. Offline: no
    browser is launched and no network is touched. A registry or catalog
    failure degrades to a generic preview with the reason named — it never
    raises into a surface.
    """
    from auto_apply.application.services.preflight import (  # noqa: PLC0415
        SessionPreFlight,
    )
    from auto_apply.application.services.search_preview import (  # noqa: PLC0415
        preview_search_plan,
    )

    if registry is None:
        registry = CapabilitiesRegistry.build(user_profile=profile)
    if isinstance(registry, CapabilitiesRegistry):
        SessionPreFlight.summarize_provenance(registry.get_all_option_provenance())
    plan = registry.get_session_plan()
    planner = _build_search_planner(plan, _build_ats_registry())
    return preview_search_plan(
        profile,
        plan,
        planner,
        request,
        admin_policy=registry.get_admin_policy(),
    )


def _register_exit_shutdown(
    controller: "SessionController",
    instances: "InstanceRegistry | None" = None,
) -> None:
    """Registers a WEAK atexit hook that shuts *controller* down at interpreter exit.

    This is the last-resort release net for exits nobody named: a sys.exit
    on a path without a finally, an unhandled exception, a signal handler
    that exits the process. The explicit paths — run()'s own exit and
    SessionController.shutdown() from the GUI close, the CLI finally, or the
    next Start — run first and make this a no-op.

    The reference is deliberately weak. A strong one would pin every
    controller — and its live browser, against the shared --user-data-dir —
    until process exit, turning "controller dropped without shutdown" from a
    case garbage collection currently rescues into a guaranteed refusal of
    the next build. With the weak form, a controller still reachable at exit
    is shut down explicitly; one already collected is left to the GC rescue
    that works today. A killed process (SIGKILL, Task Manager, power loss)
    runs no atexit hooks; nothing in-process can cover that.
    """
    import atexit  # noqa: PLC0415
    import weakref  # noqa: PLC0415

    controller_ref = weakref.ref(controller)

    def _shutdown_if_alive() -> None:
        instance = controller_ref()
        try:
            if instance is not None:
                try:
                    instance.shutdown()
                except Exception:  # noqa: BLE001 — an atexit hook must never raise
                    pass
        finally:
            # The instance record must go even when the controller was
            # already collected — otherwise the registry reports a dead
            # process as live until the next liveness sweep.
            if instances is not None:
                try:
                    instances.unregister()
                except Exception:  # noqa: BLE001 — an atexit hook must never raise
                    pass

    atexit.register(_shutdown_if_alive)


def build_session_controller(
    profile: "UserProfile",
    profile_repo: "ProfileRepositoryPort | None" = None,
) -> "SessionController":
    """Factory that builds a fully‑wired SessionController for *profile*.

    This is the single entry point used by the GUI and CLI launch sequences.
    It runs the full boot sequence (registry → orchestrator → controller)
    and performs the post‑construction initialisation that was previously
    buried inside the now‑removed ``from_profile`` classmethod.

    Args:
        profile: A loaded and validated UserProfile.
        profile_repo: Optional ProfileRepositoryPort for custody operations
            (export_profile). The CLI and GUI pass the repository they already
            own; without it, controller.export_profile raises a clear error.

    Returns:
        A SessionController instance ready to call ``.initialize_session()``.

    Lifecycle:
        The caller owns ending the session: call ``controller.shutdown()``
        on every exit path (window close, CLI exit, the next Start). It
        releases the browser whether or not a run is active. The weak
        atexit hook registered below is the last resort for exits no caller
        named — it cannot help a killed process, and it deliberately does
        not pin the controller; see ``_register_exit_shutdown``.
    """
    from auto_apply.application.services.session_controller import SessionController  # noqa: PLC0415
    from auto_apply.domain.models.profile import UserProfile  # noqa: PLC0415

    # 1. Build authoritative configuration
    registry = CapabilitiesRegistry.build(user_profile=profile)

    # 2. Build the research-consent service, then the fully wired orchestrator.
    # The consent service comes first so the session's research observer can
    # register with it; the SAME instance is injected into the controller
    # below, so a mid-session withdrawal and shutdown both reach the running
    # observer (FORK 3). The pre-session surfaces use the same builder with
    # no registry.
    research_consent = build_research_consent(registry)
    # The profile's submission journal (Phase 0): the SAME instance reaches
    # the workflow (arming every submit) and the controller (startup recovery).
    submit_journal = build_submit_journal(
        getattr(profile, "profile_name", ""), registry.get_all_effective_config()
    )
    orchestrator = build_orchestrator(
        registry, research_consent=research_consent, submit_journal=submit_journal
    )

    # The query builder serves the user-facing surfaces; it reads the
    # profile only as one-click defaults and never writes to it.
    query_builder = build_query_builder(profile)

    # The in-session plan previewer: the same preview the wizards show,
    # computed against the session's own registry and the shared planner
    # builder, so the port's preview can never drift from the run.
    def _plan_previewer(request: "SessionRequest") -> "SearchPlanPreview":
        from auto_apply.application.services.search_preview import (  # noqa: PLC0415
            preview_search_plan,
        )

        return preview_search_plan(
            profile,
            registry.get_session_plan(),
            _build_search_planner(registry.get_session_plan(), _build_ats_registry()),
            request,
            admin_policy=registry.get_admin_policy(),
        )

    # 3. Assemble the controller (all deps injected). If assembly fails after
    # the orchestrator exists, its browser has no owner yet — release it here
    # rather than stranding it against the shared profile directory.
    try:
        controller = SessionController(
            registry=registry,
            db=orchestrator.task_queue,      # DatabaseManager implements WorkQueuePort
            orchestrator=orchestrator,
            profile_repo=profile_repo,
            research_consent=research_consent,
            query_builder=query_builder,
            plan_previewer=_plan_previewer,
            submit_journal=submit_journal,
            policy_guard=getattr(orchestrator, "_policy_guard", None),
        )
    except Exception:
        orchestrator.shutdown()
        raise

    # 4. Post‑construction initialisation (previously inside from_profile)
    controller._perform_startup_recovery()   # reset stuck IN_PROGRESS tasks
    controller._wire_approval_gate()         # bind HITL gate to workflow

    # 5. Instance registry — how a future uninstall tells this process is
    # alive. A DIRECTORY of per-process records, not a lock: a lock goes
    # stale on SIGKILL and forbids legitimate concurrent instances; liveness
    # is re-checked on read, PID-reuse included.
    from auto_apply.application.services.instance_registry import InstanceRegistry  # noqa: PLC0415

    instances = InstanceRegistry(_cfg_path("INSTANCES_DIR"))
    instances.register()

    # 6. Last-resort release net — see _register_exit_shutdown. Covers exits
    # no caller names (a stray sys.exit, an unhandled exception) by shutting
    # the controller down at interpreter exit IF it is still alive. Cannot
    # cover a killed process (SIGKILL, Task Manager, power loss); nothing
    # in-process can.
    _register_exit_shutdown(controller, instances=instances)
    logger.info("AppServices session controller ready")

    return controller


def build_session(master_password: str | None = None):
    """Initializes infrastructure and returns a ready ProfileRepository.

    This is the pre-session setup helper called by main.py before launching
    the GUI or CLI. It:
        1. Creates and initializes the DatabaseManager (ensures WAL mode, tables).
        2. Creates a ProfileRepository with the optional master password.

    Returns:
        ProfileRepository ready to list and load profiles.

    Raises:
        RuntimeError: If database initialization fails.
    """
    from auto_apply.adapters.secondary.persistence.database import (  # noqa: PLC0415
        DatabaseManager,
    )
    from auto_apply.adapters.secondary.persistence.profile_repository import (  # noqa: PLC0415
        ProfileRepository,
    )

    # Bootstrap creates the hierarchy explicitly; the import-time creation
    # in domain.config is suppressed on the uninstall path
    # (AA_NO_CREATE_DIRS), which never reaches this function.
    ensure_data_dirs()
    DatabaseManager()  # Initializes DB / creates tables if absent.
    # Record how this AA arrived — the uninstaller reads the ledger instead
    # of guessing the install route (last roots record wins).
    from auto_apply.application.services.footprint_ledger import (  # noqa: PLC0415
        FootprintLedger,
    )

    FootprintLedger(_cfg_path("FOOTPRINT_LEDGER_PATH")).record_roots(
        run_mode=get_run_mode(),
        data_root=_cfg_path("USER_DATA_DIR"),
        install_root=get_install_root(),
    )
    return ProfileRepository(master_password=master_password)


class ConcreteResearchServices:
    """Concrete implementation of `ResearchServicesPort` wired to secondary adapters."""

    def __init__(self, consent: "ResearchConsentPort | None" = None) -> None:
        self._consent = consent

    @property
    def consent(self) -> "ResearchConsentPort":
        """Return the active session consent port, or a pre-session consent manager."""
        if self._consent is not None:
            return self._consent
        return build_research_consent()

    def with_consent(self, consent: "ResearchConsentPort") -> "ResearchServicesPort":
        """Return a view bound to an active session's consent instance."""
        return ConcreteResearchServices(consent=consent)

    def export_bundle(self, fmt: str = "csv", export_root: Path | None = None) -> "ExportResult":
        """Export the research database into a verifiable bundle."""
        return export_research_bundle(fmt=fmt, export_root=export_root)

    def verify_bundle(self, bundle_dir: Path) -> "VerifyResult":
        """Verify an exported research bundle directory offline."""
        return verify_research_bundle(bundle_dir)

    def public_key_fingerprint(self) -> str | None:
        """Return the SHA-256 hex fingerprint of the provenance public key, or None."""
        return research_public_key_fingerprint()


class ConcreteAppServices:
    """Concrete implementation of `AppServices` injected into CLI and GUI entry points."""

    def __init__(
        self,
        profile_repo: "ProfileRepositoryPort | None" = None,
        research: "ResearchServicesPort | None" = None,
    ) -> None:
        self._profile_repo = profile_repo
        self._research: ResearchServicesPort = (
            research if research is not None else ConcreteResearchServices()
        )

    @property
    def profile_repo(self) -> "ProfileRepositoryPort":
        """Return the active profile repository, bootstrapping it lazily if needed."""
        if self._profile_repo is None:
            self._profile_repo = build_session()
        return self._profile_repo

    @property
    def research(self) -> "ResearchServicesPort":
        """Return pre-session research consent, export, and verification services."""
        return self._research

    def create_profile_repo(
        self,
        master_password: str | None = None,
    ) -> "ProfileRepositoryPort":
        """Build or re-open the profile repository with an optional master password."""
        self._profile_repo = build_session(master_password=master_password)
        return self._profile_repo

    def get_recommended_policy(self) -> "AdminPolicy | None":
        """Return the active recommended-tier policy suggestions, if any."""
        from auto_apply.adapters.secondary.persistence.policy_manager import (  # noqa: PLC0415
            get_active_policy_bundle,
        )

        bundle = get_active_policy_bundle()
        if bundle is not None:
            return bundle.recommended
        repo_rec = getattr(self._profile_repo, "_recommended_policy", None)
        return repo_rec if isinstance(repo_rec, AdminPolicy) else None

    def build_registry(self, profile: "UserProfile") -> "RegistryPort":
        """Build the capabilities and policy registry for *profile*."""
        return CapabilitiesRegistry.build(user_profile=profile)

    def build_session(
        self,
        profile: "UserProfile",
        profile_repo: "ProfileRepositoryPort | None" = None,
    ) -> "SessionHandlePort":
        """Build a fully wired session controller for *profile*."""
        repo = profile_repo if profile_repo is not None else self._profile_repo
        return build_session_controller(profile, profile_repo=repo)

    def build_query_builder(
        self,
        profile: "UserProfile | None" = None,
    ) -> "QueryBuilderPort":
        """Build the pre-session query builder service."""
        return build_query_builder(profile)

    def build_search_plan_preview(
        self,
        profile: "UserProfile",
        request: "SessionRequest",
        registry: "RegistryPort | None" = None,
    ) -> "SearchPlanPreview":
        """Compute an offline search-plan preview for *profile* and *request*."""
        return build_search_plan_preview(profile, request, registry=registry)

    def configure_accessibility(
        self,
        registry: "RegistryPort | None" = None,
    ) -> None:
        """Configure session accessibility presentation from resolved settings."""
        configure_accessibility_presentation(registry)

    def validate_cli_requests(
        self,
        cli_requests: Sequence[Any],
    ) -> None:
        """Validate explicit CLI option requests against active policy locks."""
        from auto_apply.adapters.secondary.persistence.policy_manager import (  # noqa: PLC0415
            PolicyManager,
        )
        from auto_apply.infrastructure.policy_resolver import (  # noqa: PLC0415
            PolicyResolver,
        )

        PolicyResolver.validate_cli_requests(
            cli_requests,
            PolicyManager.load_admin_policy(),
        )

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
    ) -> "InstallEnginePort":
        """Prepare a managed-install engine instance."""
        from auto_apply.application.services.install.bootstrap_pins import (  # noqa: PLC0415
            load_pins,
        )
        from auto_apply.application.services.install.engine import (  # noqa: PLC0415
            InstallEngine,
            InstallEnvironment,
        )

        pins = load_pins()
        env = InstallEnvironment(
            root=root if root is not None else InstallEnvironment.default_root(),
            pins=pins,
            source=source,
            project_origin=project_origin,
            offline=offline,
            shortcut=shortcut,
            extras=extras,
            python_request=python_request,
        )
        return InstallEngine(env)

    def build_uninstall_engine(
        self,
        *,
        is_session_running: bool = False,
    ) -> "UninstallEnginePort":
        """Prepare an uninstall engine instance over the resolved environment."""
        _ = is_session_running
        from auto_apply.application.services.uninstall.engine import (  # noqa: PLC0415
            UninstallEngine,
            UninstallEnvironment,
        )
        from auto_apply.domain import config as cfg  # noqa: PLC0415

        def _export_bundle(dest: Path, fmt: str = "csv") -> object:
            return export_research_bundle(fmt, dest)

        env = UninstallEnvironment.from_config(
            consent_factory=build_research_consent,
            export_bundle=_export_bundle,
            verify_bundle=verify_research_bundle,
        )
        active_user_data = _cfg_path("USER_DATA_DIR")
        if active_user_data != cfg.USER_DATA_DIR:
            env.data_root = active_user_data
            env.ledger_path = active_user_data / "footprint_ledger.jsonl"
            env.instances_dir = active_user_data / "instances"
            env.research_dir = active_user_data / "research"
            env.research_db = active_user_data / "research" / cfg.RESEARCH_DB_PATH.name
            env.consent_db = active_user_data / "research_consent.db"
            env.provenance_key = active_user_data / "provenance_key.pem"
            env.research_salt = active_user_data / "research_salt.txt"
            env.page_copies_dir = active_user_data / "research" / "page_copies"
            env.hold_path = active_user_data / "research_retention.json"
            env.browser_profile_dir = active_user_data / "cache" / "chromium_profile"
        return UninstallEngine(env)


def build_app_services(
    profile_repo: "ProfileRepositoryPort | None" = None,
) -> "AppServices":
    """Construct the top-level `AppServices` facade for CLI and GUI entry points."""
    return ConcreteAppServices(profile_repo=profile_repo)


_COMPOSITION_DYNAMIC_PATHS: frozenset[str] = frozenset(
    {
        "DB_PATH",
        "FOOTPRINT_LEDGER_PATH",
        "GPT4ALL_MODELS_DIR",
        "INSTANCES_DIR",
        "JOURNALS_DIR",
        "PAGE_COPIES_DIR",
        "PROVENANCE_KEY_PATH",
        "REPORTS_DIR",
        "RESEARCH_DB_PATH",
        "RESEARCH_SALT_PATH",
        "USER_DATA_DIR",
        "_GEO_DB_PATH",
    }
)


def _cfg_path(name: str) -> Path:
    override = globals().get(name)
    if isinstance(override, Path):
        return override
    if name == "_GEO_DB_PATH":
        return _cfg_path("DB_PATH").parent / "geo" / "cities.db"
    return getattr(_domain_config, name)


def __getattr__(name: str) -> Any:
    if name in _COMPOSITION_DYNAMIC_PATHS:
        return _cfg_path(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
