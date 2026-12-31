"""The entry point for the AutoApply application.

This script bootstraps the environment and launches the appropriate
user interface (GUI or CLI). It is the ONLY file that should be called
directly by the user or by __main__.py.

Startup Sequence:
    1. Parse command-line arguments via ``build_arg_parser()`` (zero disk or
       environment side effects at import time).
    2. Dispatch ``--finisher-payload`` and ``--uninstall`` immediately so a
       person can always uninstall AutoApply even when a policy store is broken.
    3. Dispatch ``--check-policy`` offline (zero directories, database, or
       profile loaded; prints broken-store diagnostics and exits 78 on error).
    4. Run ``PolicyBootstrapService.bootstrap()`` to validate mandatory OS
       policy stores fail-closed (exit 78), classify ``InstallTrustTier``,
       validate explicit CLI flags against active locks, and freeze
       ``RuntimePaths`` before logging or storage initialization.
    5. Dispatch ``--install``, configure structured logging with console-redaction
       locks active from line 1, initialize infrastructure, and run the
       requested subcommand or GUI/CLI surface.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from auto_apply.adapters.secondary.research.research_exporter import ExportFormat
    from auto_apply.domain.ports.execution_context_port import ExecutionContextProbePort
    from auto_apply.domain.ports.policy_source_port import PolicySourcePort


def _tk_install_hint() -> str:
    """Return the platform-specific command that installs tkinter.

    tkinter is a stdlib C extension, not a PyPI package, so neither pip nor
    uv can install it; it ships as an OS package (Debian/Ubuntu python3-tk,
    Fedora python3-tkinter, Homebrew python-tk) or inside the Windows
    python.org installer. The hint is derived from sys.platform. Linux names
    both common package managers because AA must not maintain a list of
    distributions it recognises.
    """
    if sys.platform == "darwin":
        return "Install it with:  brew install python-tk"
    if sys.platform.startswith("linux"):
        return (
            "Install it with:  sudo apt install python3-tk      (Debian/Ubuntu)\n"
            "                 sudo dnf install python3-tkinter (Fedora/RHEL)"
        )
    if sys.platform == "win32":
        return (
            "Windows python.org installers include tkinter — re-run the "
            "installer and tick 'tcl/tk and IDLE'."
        )
    return "Install your platform's Tk bindings for Python (often named python3-tk)."


def _is_tkinter_failure(exc: ImportError) -> bool:
    """True when the import failure is specifically about tkinter.

    Checked against ImportError.name first, then the message text, so a lazy
    import failing anywhere inside the GUI is not misdiagnosed as a missing
    Tk install.
    """
    name = (getattr(exc, "name", None) or "").lower()
    if name in ("tkinter", "_tkinter"):
        return True
    return "tkinter" in str(exc).lower()


def _missing_module_name(exc: ImportError) -> str:
    """Best-effort name of the module that failed to import."""
    name = getattr(exc, "name", None)
    if name:
        return str(name)
    text = str(exc)
    marker = "No module named "
    if marker in text:
        return text.split(marker, 1)[1].strip().strip("'\"")
    return ""


def _handle_missing_gui_dependencies(exc: ImportError, app_services, profile_override) -> None:
    """Route an ImportError from the GUI path honestly, then continue to the CLI.

    Principle 1: AA accommodates the user. The CLI is fully functional
    without Tk — a complete run has been measured end-to-end on a machine
    with no Tk at all — so the session continues either way. But the remedy
    printed must match the cause: a tkinter failure gets the OS-package hint;
    any other failing import is named plainly with no hint, because
    installing python3-tk would not fix it. A confidently wrong diagnosis is
    worse than none.
    """
    if _is_tkinter_failure(exc):
        message = (
            f"\nThe GUI could not start: {exc}\n"
            f"{_tk_install_hint()}\n\n"
            "Continuing in the command-line interface instead — same session,\n"
            "same profile, nothing else to type.\n"
            "Next time, run with --cli to skip the GUI attempt.\n"
        )
        print(message, file=sys.stderr)  # noqa: T201
        logging.error("GUI dependencies missing (tkinter): %s", exc)
    else:
        missing = _missing_module_name(exc)
        message = (
            f"\nA GUI dependency failed to import: {missing or exc}\n"
            "This is not a tkinter problem, so installing an OS Tk package\n"
            "will not fix it.\n"
            "Continuing in the command-line interface instead — same session,\n"
            "same profile, nothing else to type.\n"
            "Next time, run with --cli to skip the GUI attempt.\n"
        )
        print(message, file=sys.stderr)  # noqa: T201
        logging.critical(
            "GUI dependency import failed (not tkinter): %s", exc, exc_info=True
        )
    launch_cli(
        app_services=app_services,
        profile_override=profile_override,
    )


def launch_gui(app_services, profile_override=None) -> None:
    """Imports and launches the graphical interface.

    Tkinter is imported lazily here so that CLI-only users on headless
    systems don't need it installed. When tkinter is absent, the ImportError
    path prints an actionable remedy to stderr and falls through to the CLI
    rather than killing the session. Non-tkinter import failures are named
    plainly instead of being misdiagnosed as a missing Tk install.

    Args:
        app_services: Injected AppServices facade.
        profile_override: Optional profile name or path from ``--profile``.
    """
    try:
        from auto_apply.adapters.primary.gui.app import AutoApplyApp  # noqa: PLC0415

        app = AutoApplyApp(
            app_services=app_services,
            profile_override=profile_override,
        )
        app.mainloop()
    except ImportError as exc:
        _handle_missing_gui_dependencies(exc, app_services, profile_override)
    except Exception as exc:
        logging.critical("GUI crashed: %s", exc, exc_info=True)
        sys.exit(1)


def launch_cli(app_services, profile_override=None, platforms_override=None) -> None:
    """Launches the command-line interface.

    Args:
        app_services: Injected AppServices facade.
        profile_override: Optional profile name or path from ``--profile``.
        platforms_override: Optional platform tuple from ``--platforms``
            (() disables targeting; None leaves the question to the wizard).
    """
    try:
        from auto_apply.adapters.primary.cli.startup import CLIStartup  # noqa: PLC0415

        cli = CLIStartup(
            app_services=app_services,
            profile_override=profile_override,
            platforms_override=platforms_override,
        )
        cli.run()
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as exc:
        logging.critical("CLI crashed: %s", exc, exc_info=True)
        sys.exit(1)


def _print_check_config(profile_repo) -> None:
    """Prints the current runtime configuration summary and exits."""
    from auto_apply.infrastructure.registry import (  # noqa: PLC0415
        CapabilitiesRegistry,
    )
    from auto_apply.adapters.secondary.os.detectors import (  # noqa: PLC0415
        BrowserDetector,
        ToolDetector,
    )
    from auto_apply.adapters.secondary.os.hardware import (  # noqa: PLC0415
        HardwareInspector,
    )
    from auto_apply.adapters.secondary.os.platform_inspector import (  # noqa: PLC0415
        PlatformInspector,
    )

    # Load default profile if available, otherwise use a minimal placeholder.
    default_profile = profile_repo.load_profile("default_profile")
    if default_profile is None:
        print("No default profile found — using minimal profile for check.")
        # Create a minimal profile just for CapabilitiesRegistry build.
        from auto_apply.domain.models.profile import UserProfile  # noqa: PLC0415
        default_profile = UserProfile.model_validate({
            "profile_name": "minimal-check",
            "personal_info": {
                "first_name": "Check",
                "last_name": "User",
                "email": "check@example.com",
                "phone_number": "000-000-0000",
                "street_address": "",
                "city": "",
                "state": "",
                "zip_code": "",
            },
            "links": {},
            "career_summary": "Check profile for environment verification.",
            "search_preferences": {
                "desired_job_titles": ["Software Engineer"],
            },
            "politeness_settings": {},
        })

    registry = CapabilitiesRegistry.build(user_profile=default_profile)
    env = registry.get_environment_capabilities()
    admin = registry.get_admin_policy()

    import importlib.util  # noqa: PLC0415

    try:
        tk_status = (
            "available"
            if importlib.util.find_spec("tkinter") is not None
            and importlib.util.find_spec("_tkinter") is not None
            else "MISSING (GUI unavailable — CLI unaffected; see INSTALL.md)"
        )
    except Exception:
        tk_status = "unknown (could not probe)"

    from auto_apply.domain.config import LOG_DIR, USER_DATA_DIR  # noqa: PLC0415

    print("\nAutoApply — Environment Configuration Check\n")
    print(f" Platform          : {env.os_name} ({env.os_version})")
    print(f" Python version    : {PlatformInspector.inspect().python_version}")
    print(f" Data directory    : {USER_DATA_DIR.resolve()}")
    print(f" Log file          : {(LOG_DIR / 'app.log').resolve()}")
    print(f" CPU cores         : {env.cpu_cores}")
    print(f" RAM (MB)          : {env.ram_mb}")
    print(f" Free disk (MB)    : {env.disk_free_mb}")
    print(f" Low-resource mode : {env.is_low_resource}")
    print(f" Browsers detected : {env.available_browsers or 'none'}")
    print(f" Tools available   : {env.available_tools or 'none'}")
    print(f" Tkinter (GUI)     : {tk_status}")
    if admin and admin.has_any_constraint():
        _policy_state = "active" if admin.active_constraint_labels() else "planned-only"
        print(f" Admin policy      : {_policy_state} ({admin.policy_version}, {admin.policy_source})")
    else:
        print(" Admin policy      : none")

    from auto_apply.adapters.primary.cli.policy_screen import (  # noqa: PLC0415
        print_check_config_context_lines,
    )
    from auto_apply.adapters.secondary.persistence.policy_manager import (  # noqa: PLC0415
        get_active_policy_bundle,
    )
    from auto_apply.infrastructure.policy_bootstrap import (  # noqa: PLC0415
        get_active_execution_context,
    )

    print_check_config_context_lines(
        get_active_execution_context(),
        get_active_policy_bundle(),
    )

    # Resolved pointer/scroll behaviour — validated by the same MotionConfig
    # the session is validated with at registry build, printed so an engineer
    # can see the effective values (YAML default < user pick < admin lock)
    # without starting a run.
    from auto_apply.domain.models.motion_profile import MotionConfig  # noqa: PLC0415

    try:
        _motion = MotionConfig.from_mapping(registry.get_all_effective_config())
        _mp = _motion.profile
        motion_line = (
            f"{_mp.name} (pointer {_mp.fitts_a_ms}+{_mp.fitts_b_ms}*log2(D/W+1)ms, "
            f"wheel {_mp.wheel_tick_px_min}-{_mp.wheel_tick_px_max}px / "
            f"{_mp.wheel_tick_ms_min}-{_mp.wheel_tick_ms_max}ms, "
            f"js-click fallback {'allowed' if _motion.allow_js_click else 'off'})"
        )
    except Exception as exc:
        motion_line = f"INVALID — {exc}"
    print(f" Motion profile    : {motion_line}")
    print("")


def _parse_export_format(raw: str) -> "ExportFormat":
    """Validate an --export-format value against the exporter's Literal set.

    Returns one of the accepted literals (so no cast is needed downstream),
    or prints the accepted values and exits on a bad input. A user typing
    ``--export-format xml`` is told what IS accepted, not silently handed csv.
    """
    if raw == "csv":
        return "csv"
    if raw == "ndjson":
        return "ndjson"
    if raw == "parquet":
        return "parquet"
    print(
        f"Unsupported --export-format {raw!r}. Accepted values: csv, ndjson, parquet."
    )
    sys.exit(2)


def _handle_export_research(args) -> None:
    """Export the research database as one verifiable bundle and exit.

    The bundle is a single directory containing every research table, the
    provenance public key (when one is on record), and an index. Any read
    failure aborts the export and leaves no artifact behind. A missing
    optional dependency degrades the requested format to CSV; it never
    kills the export. Does not start a job search session.
    """
    from auto_apply.adapters.secondary.research.research_exporter import (
        ExportError,
        ResearchExporter,
    )
    from auto_apply.domain.config import (
        PROVENANCE_KEY_PATH,
        REPORTS_DIR,
        RESEARCH_DB_PATH,
    )

    fmt: ExportFormat = _parse_export_format(args.export_format or "csv")
    print(f"Exporting research data as {fmt.upper()}...")

    exporter = ResearchExporter(
        db_path=RESEARCH_DB_PATH,
        export_root=REPORTS_DIR,
        provenance_key_path=PROVENANCE_KEY_PATH,
    )
    try:
        result = exporter.export(fmt)
    except ExportError as exc:
        print(f"  ✗ Export failed: {exc}")
        sys.exit(1)

    if result.degraded:
        print(
            f"  ! {result.requested_format.upper()} unavailable — wrote "
            f"{result.format.upper()} instead (optional dependency not installed)"
        )
    for table in result.tables:
        print(f"  ✓ {table.table:<24} {table.rows:>6} rows")
    if result.verification_status == "ok":
        print("  ✓ verification.json       (provenance public key included)")
    else:
        print("  - verification.json       not written (no provenance key on record)")

    print(f"\n  Export directory: {result.directory}")
    print(f"  Bundle digest:    {result.bundle_digest}")
    sys.exit(0)


def _handle_replay(args) -> None:
    """Replay a corpus of kept page copies, then exit (item 7).

    Composition only: composition_root.run_replay reads the corpus, runs the
    pure replay and writes the artifact byte for byte; the CLI adapter
    renders the report. Exit code 0 on success, 2 when the corpus folder
    does not exist, 1 for any other failure.
    """
    from pathlib import Path

    from auto_apply.adapters.primary.cli.replay_report import (
        print_replay_error,
        print_replay_report,
    )
    from auto_apply.infrastructure.composition_root import run_replay

    corpus = Path(args.replay).expanduser()
    out = Path(args.replay_out).expanduser() if args.replay_out else None
    try:
        report = run_replay(corpus, out)
    except FileNotFoundError as exc:
        print_replay_error(str(exc))
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001 — the message is the user-facing contract
        print_replay_error(f"{type(exc).__name__}: {exc}")
        sys.exit(1)
    print_replay_report(report)
    sys.exit(0)


def _handle_research_summary() -> None:
    """Print what the discovery research tables hold, then exit.

    Composition only: reads the research database read-only (never creates,
    migrates or writes it), classifies destinations by hiring platform
    through the ATS descriptors' ``hosts`` lists so a platform counts once
    however it names its tenants (the ATS-host confound), and hands the
    summary to the CLI adapter to render. Does not start a session.
    """
    from auto_apply.adapters.primary.cli.research_summary import (
        print_discovery_summary,
        print_no_research_data,
        print_research_read_error,
    )
    from auto_apply.adapters.secondary.discovery.ats_registry import ATSRegistry
    from auto_apply.adapters.secondary.research.discovery_reader import (
        read_discovery_rows,
    )
    from auto_apply.domain.config import RESEARCH_DB_PATH
    from auto_apply.domain.services.discovery_taxonomy import summarize_discovery

    try:
        rows = read_discovery_rows(RESEARCH_DB_PATH)
    except FileNotFoundError:
        print_no_research_data()
        sys.exit(0)
    except Exception as exc:
        print_research_read_error(exc)
        sys.exit(1)

    registry = ATSRegistry()
    classifier = "; ".join(
        f"{d.name}={','.join(d.hosts)}" for d in registry.all_descriptors() if d.hosts
    ) or "none (no ATS descriptors loaded)"
    print_discovery_summary(
        summarize_discovery(
            rows.pages,
            rows.cards,
            rows.candidates,
            platform_for_host=registry.platform_for_host,
            classifier=classifier,
        )
    )
    sys.exit(0)


def _handle_research(app_services) -> None:
    """Run the interactive research-consent screen and exit.

    Composition only, mirroring --label and --research-summary: every print
    and every input lives in the CLI adapter, so this file's pinned
    print-site count does not move. The screen works with no profile and no
    session — consent is device-scoped and pre-profile by design.
    """
    from auto_apply.adapters.primary.cli.research_consent_screen import (  # noqa: PLC0415
        run,
    )

    sys.exit(run(app_services.research))


def _handle_verify_research(args, app_services) -> None:
    """Verify a research export bundle offline and exit (item 10, P6).

    Composition only, mirroring --label: every print lives in the CLI
    adapter, so this file's pinned print-site count does not move.
    """
    from auto_apply.adapters.primary.cli.research_verify import (  # noqa: PLC0415
        run_verify_research,
    )

    sys.exit(
        run_verify_research(
            Path(args.verify_research).expanduser(),
            verifier=app_services.research.verify_bundle,
        )
    )


def _handle_print_plan(args, app_services) -> None:
    """Print the session plan preview and exit (no session, no browser).

    Composition only — rendering lives in the CLI adapter, so this file's
    pinned print-site count does not move (the research-summary precedent).
    """
    from auto_apply.adapters.primary.cli.plan_screen import (  # noqa: PLC0415
        run_print_plan,
    )

    sys.exit(run_print_plan(args, app_services))


def _handle_search(args, app_services) -> None:
    """Build a search query (interactive or scripted), then exit.

    Composition only, mirroring --label: every print and every input lives
    in the CLI adapter, so this file's pinned print-site count does not
    move. Pre-session: no orchestrator and no browser. The builder reads the
    first user profile (else the template) for one-click defaults only, and
    never writes to it.
    """
    from auto_apply.adapters.primary.cli.search_builder_screen import (  # noqa: PLC0415
        run_search,
    )
    from auto_apply.domain.constants import TEMPLATE_PROFILE_NAME  # noqa: PLC0415

    profile = None
    profile_repo = app_services.profile_repo
    try:
        names = [n for n in profile_repo.list_profiles() if n != TEMPLATE_PROFILE_NAME]
        chosen = names[0] if names else TEMPLATE_PROFILE_NAME
        profile = profile_repo.load_profile(chosen)
    except Exception:
        profile = None
    builder = app_services.build_query_builder(profile)
    sys.exit(run_search(args, builder=builder))


def _handle_label() -> None:
    """Run the labelling tool (item 5), then exit.

    Composition only: labels live in USER_DATA_DIR/annotations as
    append-only JSON Lines; the block-pages study reads the pages AA saved
    in USER_DATA_DIR/detector_samples. Starts no session, opens no browser
    automation — only the person's own browser, on a safe copy.
    """
    from auto_apply.adapters.primary.cli.labeller import CliLabeller
    from auto_apply.adapters.secondary.annotation.detector_sample_source import (
        DetectorSampleSource,
    )
    from auto_apply.adapters.secondary.annotation.jsonl_store import (
        JsonlAnnotationStore,
    )
    from auto_apply.application.services.labelling import LabellingService
    from auto_apply.domain.config import USER_DATA_DIR
    from auto_apply.domain.services.annotation_studies import STUDIES

    annotations_dir = USER_DATA_DIR / "annotations"
    service = LabellingService(
        studies=STUDIES,
        store=JsonlAnnotationStore(annotations_dir),
        sources=(
            DetectorSampleSource(
                samples_dir=USER_DATA_DIR / "detector_samples",
                view_dir=annotations_dir / "_view",
            ),
        ),
    )
    sys.exit(CliLabeller(service).run())


def _handle_encrypt_profile(profile_repo) -> None:
    """Encrypt the current plaintext profile into a .vault file.

    The plaintext .json is deleted after successful encryption.
    """
    import getpass

    try:
        profile = profile_repo.load_profile("default_profile")
        if profile is None:
            # Try to list profiles and load the first one
            profiles = profile_repo.list_profiles()
            user_profiles = [p for p in profiles if p != "default_profile"]
            if not user_profiles:
                print("No profiles found to encrypt.")
                sys.exit(1)
            profile = profile_repo.load_profile(user_profiles[0])

        if profile is None:
            print("Could not load any profile for encryption.")
            sys.exit(1)

        print(f"\n  Encrypting profile: {profile.profile_name}")
        print("  Choose a master password to protect your profile.")
        print("  You will need this password every time you launch AA.\n")

        password = getpass.getpass("  Master password: ")
        if not password:
            print("  Password cannot be empty.")
            sys.exit(1)

        confirm = getpass.getpass("  Confirm password: ")
        if password != confirm:
            print("  Passwords do not match.")
            sys.exit(1)

        # Rebuild the repo with the vault password
        from auto_apply.adapters.secondary.persistence.profile_repository import (
            ProfileRepository,
        )
        vault_repo = ProfileRepository(master_password=password)
        vault_path = vault_repo.save_profile(profile)

        print(f"\n  ✓ Profile encrypted: {vault_path}\n")

    except KeyboardInterrupt:
        print("\n  Encryption cancelled.")
        sys.exit(0)
    except Exception as exc:
        print(f"  ✗ Encryption failed: {exc}")
        sys.exit(1)

    sys.exit(0)


def _expand(raw: str) -> Path:
    """Expand a user-supplied CLI path (the one expanduser site added here)."""
    return Path(raw).expanduser()


def _handle_uninstall(args) -> None:
    """Uninstall AA: stop, protect research data, remove, verify. Exits.

    Dispatched BEFORE setup_logging() and build_session() — this path must
    create nothing on its way in (AA_NO_CREATE_DIRS was set by
    _pre_import_parse before any auto_apply import), so it logs to the
    console only and never opens a database except an EXISTING consent db
    read through the consent manager.

    Composition only: every interactive line lives in the primary adapter
    (adapters/primary/cli/lifecycle_screen.py), which writes the
    conversation to STDERR so it survives `> log.txt` — measured defect:
    prompts printed to stdout (and input()'s own prompt) were invisible
    under redirection. Wording is single-source with the GUI
    (application/services/lifecycle_wording.py).

    Exit codes: 0 — AA is gone except what the user or a hold chose to
    keep; 1 — unexpected failures or leftovers; 2 — refused.
    """
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from auto_apply.adapters.primary.cli.lifecycle_screen import (  # noqa: PLC0415
        run_uninstall,
    )
    from auto_apply.infrastructure.composition_root import (  # noqa: PLC0415
        build_app_services,
    )

    services = build_app_services()
    engine = services.build_uninstall_engine()
    action: str | None = None
    dest = None
    if args.research_keep:
        action, dest = "keep", _expand(args.research_keep)
    elif args.research_export:
        action, dest = "export", _expand(args.research_export)
    elif args.research_delete:
        action = "delete"
    code = run_uninstall(
        engine,
        dry_run=args.dry_run,
        assume_yes=args.yes,
        report_path=_expand(args.uninstall_report) if args.uninstall_report else None,
        research_action=action,
        research_dest=dest,
    )
    sys.exit(code)


def _handle_install(args) -> None:
    """Install or repair a managed AA, then report capabilities. Exits.

    Dispatched BEFORE build_session(). Composition only: the plan, consent
    prompt and report live in the primary adapter
    (adapters/primary/cli/lifecycle_screen.py — the conversation goes to
    STDERR; the report to stdout). The capability report at the end reuses
    _print_check_config (the same registry build --check-config uses) rather
    than guessing at detector APIs. Wording is single-source with the GUI
    (domain/services/lifecycle_wording.py).

    Exit codes: 0 success, 1 install error.
    """
    from types import SimpleNamespace  # noqa: PLC0415

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from auto_apply.adapters.primary.cli.lifecycle_screen import (  # noqa: PLC0415
        run_install,
    )
    from auto_apply.application.services.install.engine import (  # noqa: PLC0415
        InstallEnvironment,
    )
    from auto_apply.domain.config import IS_FROZEN  # noqa: PLC0415
    from auto_apply.infrastructure.composition_root import (  # noqa: PLC0415
        build_app_services,
    )

    services = build_app_services()

    def _prepare():
        source = _expand(args.source) if args.source else None
        return services.build_install_engine(
            root=_expand(args.root) if args.root else None,
            source=source,
            project_origin="preexisting" if source else "aa",
            offline=args.offline,
            shortcut=args.shortcut,
            extras=tuple(args.extra or ()),
            python_request=args.python,
        )

    def _no_profile(_name: str) -> None:
        return None

    def _capability_report() -> None:
        # Report on AA's OWN environment, through its launcher - not on the
        # interpreter running this installer, which may be a different Python
        # (measured: the report said "Tkinter MISSING" for an environment
        # that has it).
        import subprocess  # noqa: PLC0415

        root = _expand(args.root) if args.root else InstallEnvironment.default_root()
        launcher = root / "bin" / ("auto-apply.bat" if os.name == "nt" else "auto-apply")
        if launcher.exists():
            subprocess.run([str(launcher), "--check-config"], check=False)
        else:
            _print_check_config(SimpleNamespace(load_profile=_no_profile))

    # Frozen handling, pins errors, the plan, consent and the capability
    # block all print from inside the screen (the CLI adapter): main.py's
    # pinned print-site count does not move.
    code = run_install(
        _prepare,
        frozen=IS_FROZEN,
        assume_yes=args.yes,
        capability_report=_capability_report,
    )
    sys.exit(code)


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct the canonical AutoApply command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="AutoApply: Autonomous Agent (Secret) Job"
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Run in Command Line Interface (Terminal)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Print environment/capability summary and exit",
    )
    parser.add_argument(
        "--check-policy",
        action="store_true",
        help=(
            "Inspect install trust tier, Python isolated mode (-I), OS mandatory "
            "and recommended policy stores, and pre-profile option defaults "
            "offline, then exit (exits 78 if a mandatory policy store is invalid)."
        ),
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Run in deterministic mode with random seed N. "
            "Produces identical execution traces for the same configuration. "
            "Required for research reproducibility and benchmarking. "
            "Example: --seed 42"
        ),
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=None,
        metavar="NAME_OR_PATH",
        help=(
            "Profile name or path to use for this session. "
            "Overrides the default profile selection. "
            "Example: --profile nick_engineer or --profile /path/to/profile.json"
        ),
    )
    parser.add_argument(
        "--portable",
        action="store_true",
        default=False,
        help=(
            "Force portable mode: store all data in ./data/ relative to the "
            "current working directory.  Equivalent to setting AA_DATA_DIR=./data."
        ),
    )
    parser.add_argument(
        "--export-research",
        action="store_true",
        help=(
            "Export all collected research signals to a file and exit. "
            "Does not start a job search session. "
            "Use --export-format to choose output format."
        ),
    )
    parser.add_argument(
        "--export-format",
        choices=["csv", "ndjson", "parquet"],
        default="csv",
        help=(
            "Output format for --export-research: csv (default), ndjson, or "
            "parquet (requires the optional pyarrow dependency; degrades to "
            "csv without it)."
        ),
    )
    parser.add_argument(
        "--research-summary",
        action="store_true",
        help=(
            "Print what the discovery research tables hold (pages, cards, "
            "candidates, destinations by hiring platform) and exit. Reads "
            "the research database read-only; does not start a session."
        ),
    )
    parser.add_argument(
        "--research",
        action="store_true",
        help=(
            "Open the interactive research screen: see whether research is "
            "on, read the consent text, agree, withdraw (optionally "
            "deleting collected data), turn page copies on or off, and "
            "export research data. Exits when you leave the screen; starts "
            "no session and needs no profile."
        ),
    )
    parser.add_argument(
        "--replay",
        metavar="CORPUS",
        default=None,
        help=(
            "Re-run text extraction and the research detectors over a folder "
            "of kept page copies (*.warc.gz) — no browser, no network, no "
            "research key — and write replay.jsonl and manifest.json. The "
            "same folder and AA version give the same bytes on any machine. "
            "Exits when done; starts no session."
        ),
    )
    parser.add_argument(
        "--replay-out",
        metavar="DIR",
        default=None,
        help="Where --replay writes (default: reports/replay_<corpus digest> in AA's data folder).",
    )
    parser.add_argument(
        "--verify-research",
        metavar="BUNDLE",
        default=None,
        help=(
            "Verify a research export bundle folder offline — every file "
            "hash, the bundle digest, the bundle signature and every signed "
            "row — and exit. Needs no database, no key and no session. "
            "Exit code 0 when the bundle is intact, 1 when it is not, 2 "
            "when the folder is not a bundle."
        ),
    )
    parser.add_argument(
        "--label",
        action="store_true",
        help=(
            "Label the pages AA saved and log the applications you make by "
            "hand (item 5 of the research plan). Labels are saved as you go "
            "in the annotations folder of AA's data directory."
        ),
    )
    parser.add_argument(
        "--encrypt-profile",
        action="store_true",
        help=(
            "Encrypt the current plaintext profile into a .vault file "
            "protected by a master password. "
            "The plaintext .json is deleted after successful encryption. "
            "Example: python -m auto_apply --encrypt-profile"
        ),
    )
    parser.add_argument(
        "--search",
        action="store_true",
        help=(
            "Open the interactive search builder (compose a verified engine, "
            "platform or company search), then exit. No session, no "
            "automation. Scripted flags below take precedence over the "
            "interactive screen."
        ),
    )
    parser.add_argument(
        "--search-surface",
        metavar="NAME",
        default=None,
        help="Scripted builder: search surface (google, bing, duckduckgo, indeed, linkedin; default google).",
    )
    parser.add_argument(
        "--search-platform",
        metavar="NAME",
        default=None,
        help="Scripted builder: a hiring platform — builds a site:-restricted engine search.",
    )
    parser.add_argument(
        "--search-company",
        metavar="URL",
        default=None,
        help="Scripted builder: a company careers-page URL — scopes the search to that tenant.",
    )
    parser.add_argument(
        "--search-terms",
        metavar="TEXT",
        default=None,
        help="Exact words or phrases, comma separated.",
    )
    parser.add_argument(
        "--search-any-of",
        metavar="TEXT",
        default=None,
        help="Alternatives, comma separated (where the surface supports them).",
    )
    parser.add_argument(
        "--search-exclude",
        metavar="TEXT",
        default=None,
        help="Words to exclude, comma separated.",
    )
    parser.add_argument(
        "--search-in-title",
        metavar="TEXT",
        default=None,
        help="Words that must appear in the title.",
    )
    parser.add_argument(
        "--search-location",
        metavar="TEXT",
        default=None,
        help="Location, for surfaces that take one.",
    )
    parser.add_argument(
        "--search-option",
        action="append",
        metavar="KEY=VALUE",
        default=None,
        help="A surface option (repeatable), e.g. --search-option date=day.",
    )
    parser.add_argument(
        "--search-open",
        action="store_true",
        help="Open the built link in your browser (remembers the query).",
    )
    parser.add_argument(
        "--search-keep",
        action="store_true",
        help="Remember the built query without opening it.",
    )
    parser.add_argument(
        "--search-recent",
        action="store_true",
        help="List your recent built searches, then exit.",
    )
    parser.add_argument(
        "--search-clear-recent",
        action="store_true",
        help="Forget every remembered search, then exit.",
    )
    parser.add_argument(
        "--platforms",
        metavar="NAMES",
        default=None,
        help=(
            "Hiring platforms for automated site-restricted search this "
            "session, comma-separated (e.g. --platforms jobvite). 'none' "
            "disables platform targeting. Only measured or vendor-verified "
            "platforms are ever planned."
        ),
    )
    parser.add_argument(
        "--print-plan",
        action="store_true",
        help=(
            "Print what a session would search (engines, platforms, queries, "
            "budget) and exit. Offline; starts no session and no browser. "
            "Composes with --seed and --platforms."
        ),
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help=(
            "Uninstall AutoApply: stop every AA process, protect research "
            "data (kept by default; a retention hold is always honoured), "
            "remove everything AA created, verify, and exit. See --dry-run, "
            "--yes, --uninstall-report and the --research-* flags."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="With --uninstall: print the plan; stop and delete nothing.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help=(
            "With --uninstall or --install: skip interactive confirmation "
            "(scripted use). Uninstall still keeps research data by default "
            "and honours a retention hold."
        ),
    )
    parser.add_argument(
        "--uninstall-report",
        metavar="PATH",
        default=None,
        help="With --uninstall: write a machine-readable JSON report to PATH.",
    )
    parser.add_argument(
        "--finisher-payload",
        metavar="PATH",
        default=None,
        help=argparse.SUPPRESS,
    )
    research_group = parser.add_mutually_exclusive_group()
    research_group.add_argument(
        "--research-keep",
        metavar="DIR",
        default=None,
        help="With --uninstall: move the research data home to DIR (the IRB-retention choice).",
    )
    research_group.add_argument(
        "--research-export",
        metavar="DIR",
        default=None,
        help="With --uninstall: export a verified research bundle to DIR; originals are removed with the data home.",
    )
    research_group.add_argument(
        "--research-delete",
        action="store_true",
        help="With --uninstall: securely purge all research data via the consent-withdrawal path. Refused while a retention hold is active.",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help=(
            "Install or repair a managed AutoApply: uv, a uv-managed Python "
            "and all dependencies inside one AA root (default ~/.auto_apply), "
            "plus the launcher. Nothing system-wide; no admin rights needed. "
            "Idempotent — re-running repairs."
        ),
    )
    parser.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="With --install/--uninstall-aware flows: the AA root (default ~/.auto_apply).",
    )
    parser.add_argument(
        "--source",
        metavar="DIR",
        default=None,
        help=(
            "With --install: use an existing AA source checkout instead of "
            "<root>/app. Recorded as pre-existing — never deleted by uninstall."
        ),
    )
    parser.add_argument(
        "--extra",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "With --install: also install an optional extra (nlp, semantic, "
            "browser, ai, captcha, stealth, research, all). Repeatable. Extras "
            "that cannot install on this machine are named and skipped."
        ),
    )
    parser.add_argument(
        "--shortcut",
        action="store_true",
        help="With --install: create a desktop/start-menu shortcut (recorded in the footprint ledger).",
    )
    parser.add_argument(
        "--python",
        metavar="managed|PATH",
        default=None,
        help=(
            "With --install: the Python AA's environment is built on. Default: "
            "a suitable Python already on this computer (used as found, never "
            "changed or removed), else AA's own, downloaded into the AA root. "
            "'managed' always uses AA's own; a PATH names a Python to use."
        ),
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="With --install: no network — install from a pre-populated root only.",
    )
    return parser


def _is_gui_surface_launch(args: argparse.Namespace) -> bool:
    """Return True when args request launching the interactive GUI surface."""
    non_gui_flags = (
        args.cli,
        args.check_config,
        args.check_policy,
        args.export_research,
        args.research_summary,
        args.research,
        bool(args.replay),
        bool(args.verify_research),
        args.label,
        args.encrypt_profile,
        args.print_plan,
        args.uninstall,
        bool(args.finisher_payload),
        args.install,
        args.search,
        args.search_recent,
        args.search_clear_recent,
        bool(args.search_surface),
        bool(args.search_platform),
        bool(args.search_company),
        bool(args.search_terms),
        bool(args.search_any_of),
        bool(args.search_exclude),
        bool(args.search_in_title),
        bool(args.search_location),
        bool(args.search_option),
        args.search_open,
        args.search_keep,
    )
    return not any(non_gui_flags)


def _should_show_shortcut_refusal_window() -> bool:
    """True only when launched without an interactive terminal or captured pipe (e.g. desktop shortcut)."""
    err = sys.stderr
    if err is None:
        return True
    try:
        if err.isatty():
            return False
        fileno = err.fileno()
        import stat as _stat  # noqa: PLC0415

        mode = os.fstat(fileno).st_mode
        # Character device (/dev/null, NUL) from a windowless shortcut -> show dialog;
        # FIFO pipe or regular file from automated subprocess capture -> never block!
        return bool(_stat.S_ISCHR(mode))
    except Exception:
        return False


def setup_logging(*args, **kwargs) -> None:
    """Lazy entry-point delegate to ``infrastructure.logging_setup.setup_logging``."""
    from auto_apply.infrastructure.logging_setup import (  # noqa: PLC0415
        setup_logging as _impl,
    )

    _impl(*args, **kwargs)


def build_session(*args, **kwargs):
    """Lazy entry-point delegate to ``infrastructure.composition_root.build_session``."""
    from auto_apply.infrastructure.composition_root import (  # noqa: PLC0415
        build_session as _impl,
    )

    return _impl(*args, **kwargs)


def _default_gui_refusal_window(title: str, message: str) -> None:
    """Show a minimal zero-profile, zero-DB, zero-log refusal dialog when Tk is usable."""
    try:
        import tkinter as tk  # noqa: PLC0415
        from tkinter import messagebox  # noqa: PLC0415

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message, parent=root)
        root.destroy()
    except Exception:
        pass


def run_main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    policy_adapter: "PolicySourcePort | None" = None,
    context_probe: "ExecutionContextProbePort | None" = None,
    uninstall_handler: Callable[[argparse.Namespace], int] | None = None,
    gui_refusal_notifier: Callable[[str, str], None] | None = None,
    force_gui_refusal_dialog: bool = False,
) -> int:
    """Execute the AutoApply startup sequence and return an exit status code."""
    import auto_apply.domain.config as domain_config  # noqa: PLC0415

    raw_argv = tuple(sys.argv[1:] if argv is None else argv)
    parser = build_arg_parser()
    args = parser.parse_args(list(raw_argv))
    args.explicit_cli_argv = raw_argv

    # 1. Finisher and uninstall ALWAYS run first — even when a mandatory policy
    # store is broken — and create zero directories or bytecode in the data home.
    if args.finisher_payload:
        sys.dont_write_bytecode = True
        from auto_apply.application.services.uninstall.finisher import (  # noqa: PLC0415
            run_and_report,
        )

        return int(run_and_report(Path(args.finisher_payload)))

    if args.uninstall:
        sys.dont_write_bytecode = True
        if uninstall_handler is not None:
            return int(uninstall_handler(args))
        _handle_uninstall(args)
        return 0

    from auto_apply.adapters.primary.cli.policy_screen import (  # noqa: PLC0415
        print_policy_notices_stderr,
        print_policy_refusal_stderr,
        print_portable_banner,
        run_check_policy_screen,
    )
    from auto_apply.domain.models.execution_context import (  # noqa: PLC0415
        InstallTrustTier,
    )
    from auto_apply.domain.options.models import (  # noqa: PLC0415
        POLICY_CONFLICT_EXIT_CODE,
        PolicyBootstrapError,
    )
    from auto_apply.infrastructure.policy_bootstrap import (  # noqa: PLC0415
        PolicyBootstrapService,
    )

    bootstrap_svc = PolicyBootstrapService(
        policy_adapter=policy_adapter,
        context_probe=context_probe,
    )

    # 2. Offline --check-policy: runs even when mandatory policy is broken,
    # creates zero directories/DB/profile, and returns 0 or 78.
    if args.check_policy:
        diag = bootstrap_svc.inspect_for_check_policy(
            argv=raw_argv,
            environ=environ,
        )
        return run_check_policy_screen(diag)

    # 3. Arm pre-policy dynamic-path guard, validate mandatory OS policy & CLI
    # locks fail-closed, and freeze RuntimePaths before logging or build_session.
    domain_config.begin_startup_bootstrap()
    try:
        boot = bootstrap_svc.bootstrap(
            argv=raw_argv,
            environ=environ,
            freeze_global_state=True,
        )
    except PolicyBootstrapError as exc:
        domain_config.reset_runtime_paths()
        print_policy_refusal_stderr(exc)
        if _is_gui_surface_launch(args):
            notifier = gui_refusal_notifier or _default_gui_refusal_window
            if force_gui_refusal_dialog or _should_show_shortcut_refusal_window():
                notifier("AutoApply — Policy Refusal", str(exc))
        return int(exc.exit_code)

    # 4. --install runs after mandatory policy validation; refuses non-admin
    # repair over an OS_ENFORCED installation.
    if args.install:
        if (
            boot.context.trust_tier == InstallTrustTier.OS_ENFORCED
            and boot.context.running_as_admin_or_root.value != "true"
        ):
            msg = (
                "Refusing --install: this installation is OS_ENFORCED and can "
                "only be modified by an operating-system administrator."
            )
            print_policy_refusal_stderr(RuntimeError(msg))
            return POLICY_CONFLICT_EXIT_CODE
        _handle_install(args)
        return 0

    if args.portable:
        print_portable_banner(boot.runtime_paths.user_data_dir)

    if boot.policy_bundle.demoted_notices:
        print_policy_notices_stderr(boot.policy_bundle.demoted_notices)

    # 5. Configure structured logging with console-redaction locks active from line 1.
    _allow_unredacted_debug = bool(
        boot.pre_profile_resolved.effective_config["policy"][
            "allow_debug_unredacted_console"
        ]
    )
    _effective_debug = bool(args.debug and _allow_unredacted_debug)
    setup_logging(
        console_level=logging.DEBUG if _effective_debug else logging.INFO,
        debug_mode=_effective_debug,
    )
    logger = logging.getLogger("Main")

    if _effective_debug:
        logger.debug("Logging - DEBUG ENABLED")

    if args.seed is not None:
        os.environ["AA_RANDOM_SEED"] = str(args.seed)
        logger.info("Deterministic mode | seed=%d", args.seed)

    if args.portable:
        logger.info("Portable mode | data=%s", boot.runtime_paths.user_data_dir)

    logger.info("Bootstrapping AutoApply...")

    # 6. Initialize Infrastructure
    from auto_apply.infrastructure.composition_root import (  # noqa: PLC0415
        build_app_services,
    )

    try:
        profile_repo = build_session()
        app_services = build_app_services(profile_repo=profile_repo)
    except Exception as exc:
        logger.critical(
            "Infrastructure initialization failed: %s", exc, exc_info=True
        )
        return 1

    # 7. Dispatch subcommands
    if args.export_research:
        _handle_export_research(args)
        return 0

    if args.research_summary:
        _handle_research_summary()
        return 0

    if args.label:
        _handle_label()
        return 0

    if args.research:
        _handle_research(app_services)
        return 0

    if args.replay:
        _handle_replay(args)
        return 0

    if args.verify_research:
        _handle_verify_research(args, app_services)
        return 0

    if args.print_plan:
        _handle_print_plan(args, app_services)
        return 0

    if (
        args.search
        or args.search_recent
        or args.search_clear_recent
        or args.search_surface
        or args.search_platform
        or args.search_company
        or args.search_terms
        or args.search_any_of
        or args.search_exclude
        or args.search_in_title
        or args.search_location
        or args.search_option
        or args.search_open
        or args.search_keep
    ):
        _handle_search(args, app_services)
        return 0

    if args.encrypt_profile:
        _handle_encrypt_profile(profile_repo)
        return 0

    if args.check_config:
        _print_check_config(profile_repo)
        return 0

    # 8. Launch Interface
    from auto_apply.domain.models.ui_contract import parse_platform_names  # noqa: PLC0415

    profile_override = args.profile

    if args.cli:
        logger.info("Initializing CLI startup sequence...")
        launch_cli(
            app_services=app_services,
            profile_override=profile_override,
            platforms_override=parse_platform_names(args.platforms),
        )
    else:
        logger.info("Launching GUI")
        launch_gui(
            app_services=app_services,
            profile_override=profile_override,
        )
    return 0


def main() -> None:
    """Entry point invoked by ``python -m auto_apply``."""
    def _sigint_handler(sig, frame):
        print("\nInterrupted — exiting.")  # noqa: T201
        sys.exit(0)

    signal.signal(signal.SIGINT, _sigint_handler)
    rc = run_main()
    if rc != 0:
        sys.exit(rc)


if __name__ == "__main__":
    main()
