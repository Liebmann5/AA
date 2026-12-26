"""The entry point for the AutoApply application.

This script bootstraps the environment and launches the appropriate
user interface (GUI or CLI). It is the ONLY file that should be called
directly by the user or by __main__.py.

Startup Sequence:
    1. Pre-import argument parsing (--portable, --seed) — must run before
       any auto_apply import because domain/config.py resolves paths at
       import time.
    2. Configure structured logging.
    3. Parse command-line arguments (--cli, --debug, --check-config,
       --seed, --profile, --portable, --export-research, --research-summary,
       --research, --replay, --verify-research, --label, --encrypt-profile).
    4. Initialize infrastructure (SQLite database with WAL mode).
    5. Launch the selected interface or print configuration summary.

The GUI is imported lazily to avoid requiring Tkinter on headless systems
where only CLI mode is used. When tkinter is missing entirely (Debian and
Ubuntu ship it as the separate apt package python3-tk; uv-managed CPython
builds on those platforms do not include it), the GUI attempt prints an
actionable, platform-specific remedy to stderr and continues into the CLI
instead of killing the session. The ImportError is inspected first — the
Tk remedy is printed only for genuine tkinter failures; any other missing
module is named plainly, because a confidently wrong diagnosis is worse
than none. Measured fact: a complete run reaches profile creation, registry
build, browser cascade, orchestrator and teardown on a machine with no Tk
at all.

Usage:
    python -m auto_apply                  # Launches GUI (default)
    python -m auto_apply --cli            # Launches CLI
    python -m auto_apply --debug          # Enables verbose logging
    python -m auto_apply --check-config   # Prints environment summary and exits
    python -m auto_apply --seed 42        # Deterministic mode (research reproducibility)
    python -m auto_apply --profile nick   # Load a specific profile, skip selection
    python -m auto_apply --portable       # Force portable mode (data in ./data/)
    python -m auto_apply --export-research          # Export research signals and exit
    python -m auto_apply --export-research --export-format parquet
    python -m auto_apply --research-summary         # Summarise discovery data, exit
    python -m auto_apply --research                 # View/change research participation, exit
    python -m auto_apply --replay <corpus folder>   # Re-run the detectors over kept pages, exit
    python -m auto_apply --verify-research <bundle> # Verify a research export bundle, exit
    python -m auto_apply --label                    # Label pages and log applications
    python -m auto_apply --encrypt-profile          # Encrypt the current profile
"""

import argparse
import logging
import os
import signal
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from auto_apply.adapters.secondary.research.research_exporter import ExportFormat


# ═════════════════════════════════════════════════════════════════════════════
# Pre-import argument parsing — must run BEFORE any auto_apply imports.
# domain/config.py computes USER_DATA_DIR and friends at import time, so the
# AA_DATA_DIR and AA_RANDOM_SEED env vars must be set before the first
# import of any auto_apply module.
# ═════════════════════════════════════════════════════════════════════════════

def _pre_import_parse() -> None:
    """Parse --portable and --seed before importing auto_apply modules.

    domain/config.py computes USER_DATA_DIR and friends at import time.
    Setting AA_DATA_DIR via env var before that import is the only way
    to redirect all data paths for portable mode.  Similarly, the random
    seed must be set before any component reads it.
    """
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument(
        "--portable",
        action="store_true",
        default=False,
        help=(
            "Force portable mode: store all data in ./data/ relative to the "
            "current working directory.  Equivalent to setting AA_DATA_DIR=./data."
        ),
    )
    pre_parser.add_argument(
        "--seed",
        type=int,
        default=None,
        metavar="N",
        help="Deterministic mode with random seed N.",
    )
    pre_parser.add_argument(
        "--uninstall",
        action="store_true",
        default=False,
        help="Remove everything AA created and exit (see the main parser).",
    )
    pre_parser.add_argument(
        "--finisher-payload",
        metavar="PATH",
        default=None,
        help=argparse.SUPPRESS,  # the detached finisher's private entry point
    )
    pre_args, _ = pre_parser.parse_known_args()

    if pre_args.uninstall or pre_args.finisher_payload:
        # The path that REMOVES the data home must not let config.py's
        # import-time directory creation recreate it on the way in — nor let
        # a verify-after-delete find it again. This is the only suppression
        # point that runs before any auto_apply import.
        os.environ["AA_NO_CREATE_DIRS"] = "1"
        # Nor write bytecode: with PYTHONPYCACHEPREFIX inside the data home,
        # any module imported after the delete would recreate the folder.
        sys.dont_write_bytecode = True

    if pre_args.portable:
        portable_data = Path.cwd() / "data"
        os.environ["AA_DATA_DIR"] = str(portable_data)
        print(f"[Portable mode] Data directory: {portable_data}")  # noqa: T201

    if pre_args.seed is not None:
        os.environ["AA_RANDOM_SEED"] = str(pre_args.seed)


_pre_import_parse()

# ═════════════════════════════════════════════════════════════════════════════
# Now it's safe to import auto_apply modules — config paths are resolved.
# ═════════════════════════════════════════════════════════════════════════════

from auto_apply.domain.models.ui_contract import parse_platform_names
from auto_apply.infrastructure.logging_setup import setup_logging
from auto_apply.infrastructure.composition_root import build_app_services, build_session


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
        print(f" Admin policy      : {_policy_state} ({admin.policy_version})")
    else:
        print(" Admin policy      : none")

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


def main() -> None:
    """Parses arguments and executes the selected run mode."""
    def _sigint_handler(sig, frame):
        print("\nInterrupted — exiting.")  # noqa: T201
        sys.exit(0)
    signal.signal(signal.SIGINT, _sigint_handler)

    # 1. Parse Arguments — BEFORE logging setup. setup_logging's
    # console_level and debug_mode parameters always existed but were never
    # passed; calling it bare here meant --debug arrived after the console
    # handler was capped at INFO, and the old post-parse root setLevel was a
    # no-op (the root logger was already DEBUG). The handler is the
    # bottleneck; the flag now reaches it.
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
    args = parser.parse_args()
    args.explicit_cli_argv = tuple(sys.argv[1:])

    # ── Finisher and uninstall dispatch BEFORE logging setup and
    # build_session: the path that removes the data home must create nothing
    # on its way in — no log file, no database, no directories.
    # _pre_import_parse has already suppressed config.py's import-time
    # directory creation on both paths.
    if args.finisher_payload:
        from auto_apply.application.services.uninstall.finisher import (  # noqa: PLC0415
            run_and_report,
        )

        sys.exit(run_and_report(Path(args.finisher_payload)))

    if args.uninstall:
        _handle_uninstall(args)

    if args.install:
        _handle_install(args)

    # 2. Configure Logging — with the parsed flag, respecting active policy.
    from auto_apply.adapters.secondary.persistence.policy_manager import (  # noqa: PLC0415
        PolicyManager,
    )

    _boot_policy = PolicyManager.load_admin_policy()
    _debug_forbidden = (
        _boot_policy is not None
        and _boot_policy.enforcement_tier != "recommended"
        and _boot_policy.allow_debug_unredacted_console is False
    )
    _effective_debug = bool(args.debug and not _debug_forbidden)
    setup_logging(
        console_level=logging.DEBUG if _effective_debug else logging.INFO,
        debug_mode=_effective_debug,
    )
    logger = logging.getLogger("Main")

    if _effective_debug:
        logger.debug("Logging - DEBUG ENABLED")

    # ── Deterministic mode — set env var before any component reads config ──
    if args.seed is not None:
        os.environ["AA_RANDOM_SEED"] = str(args.seed)
        logger.info("Deterministic mode | seed=%d", args.seed)

    # ── Portable mode — AA_DATA_DIR already set by _pre_import_parse if
    # --portable was passed; the main parser recognises it for help text.
    if args.portable:
        logger.info(
            "Portable mode | data=%s",
            os.environ.get("AA_DATA_DIR", "./data"),
        )

    logger.info("Bootstrapping AutoApply...")

    # 3. Initialize Infrastructure
    try:
        profile_repo = build_session()
        app_services = build_app_services(profile_repo=profile_repo)
    except Exception as exc:
        logger.critical(
            "Infrastructure initialization failed: %s", exc, exc_info=True
        )
        sys.exit(1)

    # 3b. Validate explicit CLI flags against active policy locks before any surface runs
    from auto_apply.adapters.primary.cli.plan_screen import (  # noqa: PLC0415
        validate_cli_flags_or_report,
    )

    _cli_conflict_code = validate_cli_flags_or_report(args, app_services)
    if _cli_conflict_code is not None:
        sys.exit(_cli_conflict_code)

    # 4. Research export mode (exits after export — no session started)
    if args.export_research:
        _handle_export_research(args)

    # 4b. Research summary mode (exits after printing — no session started)
    if args.research_summary:
        _handle_research_summary()

    # 4c. Labelling mode (exits when the person quits — no session started)
    if args.label:
        _handle_label()

    # 4d. Research consent screen (interactive; exits when the user quits)
    if args.research:
        _handle_research(app_services)

    # 4e. Replay (exits when done — no session started)
    if args.replay:
        _handle_replay(args)

    # 4f. Research bundle verification (exits when done — no session started)
    if args.verify_research:
        _handle_verify_research(args, app_services)

    # 4h. Plan preview (exits after printing — no session, no browser)
    if args.print_plan:
        _handle_print_plan(args, app_services)

    # 4g. Search builder (exits after building — no session started)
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

    # 5. Profile encryption mode (exits after encryption)
    if args.encrypt_profile:
        _handle_encrypt_profile(profile_repo)

    # 6. Check-config mode
    if args.check_config:
        _print_check_config(profile_repo)
        return

    # 7. Launch Interface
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


if __name__ == "__main__":
    main()
