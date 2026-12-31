"""The main application window and UI state orchestrator.

This module defines the AutoApplyApp class, which serves as the root Tkinter
window. It implements the "Main Controller" pattern for the GUI, managing
transitions between high-level views:

    Onboarding (First Run) -> Session Config -> GUIDashboard

Architecture:
    AutoApplyApp is the highest-level UI component. It builds the
    CapabilitiesRegistry on startup and passes it down to child views.
    This is the critical architectural shift — the registry (not a raw
    profile) is the single source of truth for what the app can do.

    The registry flows downward:
        AutoApplyApp -> SettingsEditor  (locks admin-constrained fields)
        AutoApplyApp -> SessionController (configures the orchestrator)
        AutoApplyApp -> GUIDashboard (reads session state via EventBus)

It uses SessionController as the sole bridge to the backend. The GUI
never touches the orchestrator, database, or engines directly.

Threading Safety:
    All backend communication goes through SessionController methods.
    GUIDashboard polling uses Tkinter's after() scheduler, which runs
    callbacks on the main thread, avoiding cross-thread Tkinter access.

Menu Bar:
    File -> Settings opens the SettingsEditor modal.
    File -> Research… opens the research-consent window — ALWAYS enabled:
    consent is device-scoped and works before any profile or session exists.
    File -> Export Profile writes the active profile to a chosen directory.
    File -> Session History lists past runs from the reports directory.
    File -> Exit triggers graceful shutdown.
    Settings, Export Profile, and Session History are disabled until the
    relevant objects exist (registry for Settings/Export, controller for
    History); Research… is never disabled.

Onboarding Contract:
    First-run onboarding builds a profile ENTIRELY from what the user types.
    It never loads the bundled template profile — the template carries a
    placeholder identity (a stranger's name, email, phone, address, fake
    reference, fake work history and placeholder legal declarations), and the
    old flow saved that identity under the user's chosen profile name. The
    fields the wizard asks for are derived from
    build_ui_schema(UserProfile, "en") filtered to required fields, so the
    profile model — not this file — is the single source of truth for "what
    a profile needs". Legal questions (work authorization, sponsorship) are
    asked explicitly as Yes/No radios with no preselection, because the
    model's defaults are themselves consequential claims and must never be
    saved without the user declaring them.

Profile Override:
    When ``profile_override`` is provided (from the ``--profile`` CLI flag),
    the bootstrap skips onboarding and profile selection, loading the named
    profile directly.

Results View (C2):
    When a session completes, a results window shows the discovered-job list
    (from the typed SessionSummary.discovered — read from job_history, so a
    DISCOVER_ONLY run's payoff is visible), with opt-in export buttons for
    the results CSV and the active profile. Nothing is written unless the
    user asks — that is the ruling for collect runs.

Activity and gates (D2):
    The 500 ms poll loop reads everything through the PORT —
    ``pending_approvals()`` for open HITL gates and ``recent_events()`` for
    the activity stream. There is no direct EventBus subscription anywhere
    in the GUI; the modal is driven by the poll, not by a broadcast.

Autonomy (stage E1):
    The session-config wizard shows the autonomy state and offers the
    control before every Start (gui/wizard.py). The dashboard marks a fully
    automated session with an ``AUTONOMY ON —`` prefix on its status line,
    and the results window names it, so a machine-decided run is always
    visible as one.
"""

import logging
import sys
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from pydantic import ValidationError

from auto_apply.adapters.primary.gui.choice_widget import ChoiceBox
from auto_apply.adapters.primary.gui.dashboard import Dashboard as GUIDashboard
from auto_apply.adapters.primary.gui.research_window import ResearchWindow
from auto_apply.adapters.primary.gui.scrolling import ScrollableFrame, ScrolledText
from auto_apply.adapters.primary.gui.search_window import SearchBuilderWindow
from auto_apply.adapters.primary.gui.settings_editor import SettingsEditor
import auto_apply.domain.config as _domain_config
from auto_apply.adapters.primary.gui.strings import get_strings, locale_text
from auto_apply.adapters.primary.gui.wizard import SessionConfigWizard as GUIWizard
from auto_apply.domain.constants import TEMPLATE_PROFILE_NAME
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.profile import UserProfile, make_portable_path
from auto_apply.domain.models.ui_contract import (
    SessionHistoryEntry,
    SessionRequest,
    SessionSummary,
    format_discovery_outcome_lines,
)
from auto_apply.domain.ports.app_services_port import AppServices, SessionHandlePort
from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort
from auto_apply.domain.ports.registry_port import RegistryPort
from auto_apply.domain.presentation.answer_settings import (
    save_answer_settings,
    timing_choices,
    trust_choices,
)
from auto_apply.domain.presentation.ui_schema import UIField, build_ui_schema
from auto_apply.domain.services.profile_seeding import (
    apply_recommended_defaults_to_profile_dict,
)

logger = logging.getLogger(__name__)


# ═════════════════════════════════════════════════════════════════════════════
# ONBOARDING FIELD DERIVATION (pure functions — testable without Tk)
# ═════════════════════════════════════════════════════════════════════════════


def _onboarding_schema_fields() -> list[UIField]:
    """Return the profile fields the onboarding wizard collects.

    Derived from build_ui_schema(UserProfile, "en") filtered to required —
    the same schema the settings editor and CLI wizard already trust. If the
    UserProfile model grows a required field, it appears here automatically;
    there is no second list in this file free to drift out of sync.

    Returns an empty list if the schema cannot be built (worst-case
    environment); the wizard then shows nothing and cannot proceed, which is
    the correct failure — it cannot silently fall back to a template.
    """
    try:
        return [f for f in build_ui_schema(UserProfile, "en") if f.required]
    except Exception as exc:  # noqa: BLE001
        logger.error("Could not build onboarding field schema: %s", exc)
        return []


def _build_profile_from_onboarding(
    values: dict[str, str],
    legal_answers: dict[str, bool],
    *,
    recommended_policy: AdminPolicy | None = None,
) -> UserProfile:
    """Build a UserProfile entirely from wizard input (plus recommended defaults).

    Args:
        values: Map of schema field key -> user-entered text. Required keys
            are exactly the keys of _onboarding_schema_fields(), plus
            "personal_info.resume_path" (optional — needed for file uploads).
        legal_answers: The user's explicit answers to the two legal
            questions, keyed "has_work_authorization" and
            "requires_sponsorship". Both must be present — the wizard blocks
            submission until each question is answered Yes or No.
        recommended_policy: Optional recommended-tier policy defaults applied
            to non-identity operational settings on the newly created profile.

    Returns:
        A validated UserProfile containing ONLY what the user declared.
        references, work_experience and education are empty lists; nothing
        is inherited from any template.

    Raises:
        pydantic.ValidationError: If any field fails model validation.
    """
    titles_raw = values.get("search_preferences.desired_job_titles", "")
    titles = [t.strip() for t in titles_raw.split(",") if t.strip()]

    resume = values.get("personal_info.resume_path", "").strip()

    data: dict[str, Any] = {
        "profile_name": values.get("profile_name", "").strip(),
        "personal_info": {
            "first_name": values.get("personal_info.first_name", "").strip(),
            "last_name": values.get("personal_info.last_name", "").strip(),
            "email": values.get("personal_info.email", "").strip(),
            "phone_number": values.get("personal_info.phone_number", "").strip(),
            "street_address": values.get("personal_info.street_address", "").strip(),
            "city": values.get("personal_info.city", "").strip(),
            "state": values.get("personal_info.state", "").strip(),
            "zip_code": values.get("personal_info.zip_code", "").strip(),
            "resume_path": make_portable_path(resume) if resume else None,
        },
        "links": {},
        "career_summary": values.get("career_summary", "").strip(),
        "search_preferences": {
            "desired_job_titles": titles,
        },
        "legal_info": {
            "has_work_authorization": bool(
                legal_answers["has_work_authorization"]
            ),
            "requires_sponsorship": bool(
                legal_answers["requires_sponsorship"]
            ),
        },
    }
    seeded = apply_recommended_defaults_to_profile_dict(data, recommended_policy)
    return UserProfile(**seeded)


def _confirm_onboarding_resume(
    resume_path: str,
    *,
    confirm_fn: Callable[[str, str], bool] | None = None,
) -> bool:
    """Warn and ask for explicit confirmation when onboarding finishes with no resume."""
    if resume_path and resume_path.strip():
        return True
    ask = confirm_fn or (
        lambda title, msg: bool(
            messagebox.askyesno(title, msg, default=messagebox.NO)
        )
    )
    return bool(
        ask(
            "No resume selected",
            "No resume file was selected. Most job applications require a "
            "resume upload, and applications needing one will be skipped until "
            "you add a resume in Settings -> Documents.\n\n"
            "Create this profile without a resume anyway?",
        )
    )


# ═════════════════════════════════════════════════════════════════════════════
# RESULTS/HISTORY FORMATTING (pure functions — testable without Tk)
# ═════════════════════════════════════════════════════════════════════════════


def format_results_lines(summary: SessionSummary, limit: int = 200) -> list[str]:
    """Format the end-of-session results view as plain lines (no Tk required).

    Counts come first, then one line per discovered job with its URL on the
    next indented line — the discovered list is the payoff of a collect run.
    A session run with autonomy on is named plainly: a machine-decided run
    is labelled data, never passed off as a human-reviewed one.
    """
    lines = [
        f"Jobs discovered:    {summary.jobs_discovered}",
        f"Jobs vetted:        {summary.jobs_vetted}",
        f"Passed vetting:     {summary.jobs_passed_vetting}",
        f"Applied:            {summary.applications_submitted}",
        f"Failed:             {summary.applications_failed}",
        f"Duration:           {summary.duration_str}",
    ]
    if summary.autonomy_enabled:
        lines.append(
            "Autonomy: ON — submissions were authorized by policy "
            "(fully automated session)."
        )
    # Research accounting (item 3): the same lines the CLI prints.
    lines.extend(summary.research.lines)
    # Automation outcome (blocked engines, off-shape counts, budget skips):
    # the same lines the CLI prints, from one shared formatter.
    lines.extend(
        format_discovery_outcome_lines(
            summary, translate=lambda key: locale_text(key)
        )
    )
    lines.append("")
    if summary.discovered:
        lines.append("Discovered jobs:")
        for idx, job in enumerate(summary.discovered[:limit], start=1):
            lines.append(f"  {idx:>3}. {job.title} — {job.company}")
            lines.append(f"       {job.url}")
        if len(summary.discovered) > limit:
            lines.append(f"  … and {len(summary.discovered) - limit} more")
    else:
        lines.append("No discovered jobs were recorded for this session.")
    if summary.gate_block_remedy:
        lines.append("")
        lines.append(summary.gate_block_remedy)
    if summary.report_path:
        lines.append("")
        lines.append(f"Full report: {summary.report_path}")
    return lines


def format_history_lines(entries: tuple[SessionHistoryEntry, ...]) -> list[str]:
    """Format session history entries as plain lines (no Tk required)."""
    if not entries:
        return ["No past sessions found."]
    lines: list[str] = []
    for entry in entries:
        stamp = entry.started_at[:16].replace("T", " ") if entry.started_at else "?"
        duration = _format_seconds(entry.duration_seconds)
        lines.append(
            f"{stamp} · {entry.completion_state} · {entry.profile_name or 'unknown'}"
        )
        lines.append(
            f"    found {entry.jobs_found} · vetted {entry.jobs_vetted} · "
            f"applied {entry.applications_submitted} · "
            f"failed {entry.applications_failed} · {duration}"
        )
        if entry.report_path:
            lines.append(f"    {entry.report_path}")
    return lines


def _format_seconds(total: float) -> str:
    """Format a duration in seconds as a compact human string."""
    total_i = int(total)
    minutes, seconds = divmod(total_i, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{seconds:02d}s"
    return f"{seconds}s"


# ═════════════════════════════════════════════════════════════════════════════
# MAIN APPLICATION
# ═════════════════════════════════════════════════════════════════════════════


class AutoApplyApp(tk.Tk):
    """The root window handling the application lifecycle and view switching.

    Lifecycle:
        1. __init__      -> Window created, menu bar built.
        2. _bootstrap    -> Checks for existing profiles.
        3. Onboarding OR _load_and_start -> Registry built, views shown.
        4. Session Config ->
        5. GUIDashboard  ->
        6. Results       ->
        7. _on_close     -> Graceful shutdown.

    Args:
        app_services: Top-level AppServices driving facade.
        profile_override: Optional profile name or path to load directly,
            skipping the onboarding and profile selection flows.  Set by
            the ``--profile`` CLI flag in ``main.py``.
    """

    POLL_INTERVAL_MS: int = 500

    def __init__(
        self,
        app_services: AppServices,
        profile_override: str | None = None,
    ) -> None:
        super().__init__()

        self._services = app_services
        self._repo: ProfileRepositoryPort = app_services.profile_repo
        self._profile_override = profile_override
        self._strings = get_strings()

        self.profile: UserProfile | None = None
        self.controller: SessionHandlePort | None = None
        self.registry: RegistryPort | None = None

        self.title(self._strings.get("app_title", "AutoApply"))
        self.geometry("900x700")
        self.minsize(800, 600)

        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Apply a consistent cross-platform theme.
        style = ttk.Style()
        if "clam" in style.theme_names():
            style.theme_use("clam")

        self._build_menu_bar()

        self._main_container = ttk.Frame(self)
        self._main_container.pack(fill=tk.BOTH, expand=True)

        # Defer bootstrap to allow the window to render first.
        self.after(100, self._bootstrap)

    # =====================================================================
    # MENU BAR
    # =====================================================================

    def _build_menu_bar(self) -> None:
        """Constructs the native top menu bar.

        Settings is disabled until the registry is successfully built.
        Export Profile and Session History are disabled until the objects
        they need exist (registry / controller, respectively).
        """
        menubar = tk.Menu(self)
        self.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(
            label="Export Profile…",
            command=self._export_profile_dialog,
            state=tk.DISABLED,
        )
        file_menu.add_command(
            label="Session History…",
            command=self._show_session_history,
            state=tk.DISABLED,
        )
        file_menu.add_command(
            label="Settings", command=self._open_settings, state=tk.DISABLED,
        )
        file_menu.add_command(
            label="Research…", command=self._open_research,
        )
        file_menu.add_command(
            label="Build a Search…", command=self._open_search_builder,
        )
        file_menu.add_command(
            label="Install / Repair…", command=self._open_install,
        )
        file_menu.add_command(
            label="Uninstall…", command=self._open_uninstall,
        )
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self._on_close)

        menubar.add_cascade(label="File", menu=file_menu)
        self._file_menu = file_menu

    # =====================================================================
    # LIFECYCLE
    # =====================================================================

    def _bootstrap(self) -> None:
        """Determines the startup state (first run vs. returning user).

        When ``_profile_override`` is set, attempts to load that profile
        directly and skips the onboarding / selection flow entirely.
        """
        # ── Profile override path (--profile flag) ──────────────────────
        if self._profile_override:
            logger.info(
                "Profile override active — loading directly | raw=%s",
                self._profile_override,
            )
            self._load_and_start(self._profile_override)
            return

        try:
            profiles = self._repo.list_profiles()
            user_profiles = [p for p in profiles if p != TEMPLATE_PROFILE_NAME]

            if not user_profiles:
                logger.info("No user profiles found — launching onboarding")
                self._show_onboarding()
            else:
                self._load_and_start(user_profiles[0])

        except Exception as exc:
            logger.critical("Bootstrap failed: %s", exc, exc_info=True)
            messagebox.showerror("Critical Error", f"Application failed to start: {exc}")  # noqa: E501
            self._on_close()

    # =====================================================================
    # ONBOARDING (first-run profile creation — built from user input ONLY)
    # =====================================================================

    def _show_onboarding(self) -> None:
        """Shows the first-run profile creation wizard embedded in the window.

        The wizard asks for every field the schema marks required, the resume
        path (needed for file uploads), and the two legal questions as
        explicit Yes/No radios. Nothing is written to disk until the complete
        profile validates through UserProfile and saves successfully.
        """
        self._clear_view()
        self.title("AutoApply — Create your profile")

        # The form is taller than a 1366x768 screen: it scrolls, and the
        # status line and the Create button sit in a bar below it, packed
        # first so a short window never cuts them off (gui/scrolling.py).
        action_bar = ttk.Frame(self._main_container, padding=(30, 6, 30, 14))
        action_bar.pack(side=tk.BOTTOM, fill=tk.X)
        scroller = ScrollableFrame(self._main_container, padding=(30, 30, 30, 10))
        scroller.pack(fill=tk.BOTH, expand=True)
        outer = scroller.body

        ttk.Label(
            outer, text="Welcome to AutoApply",
            font=("Segoe UI", 18, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            outer,
            text=(
                "Tell us about yourself to create your profile. Fields marked "
                "* are required. Nothing is saved until everything validates."
            ),
            foreground="gray",
            wraplength=780,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(4, 18))

        fields = _onboarding_schema_fields()
        if not fields:
            ttk.Label(
                outer,
                text=(
                    "Could not determine which fields a profile needs "
                    "(schema unavailable). Cannot create a profile safely."
                ),
                foreground="red",
                wraplength=780,
                justify=tk.LEFT,
            ).pack(anchor=tk.W)
            return

        entries: dict[str, tk.StringVar] = {}
        grid = ttk.Frame(outer)
        grid.pack(fill=tk.X, anchor=tk.N)

        summary_key = "career_summary"
        summary_widget: tk.Text | None = None

        row = 0
        col = 0
        for field in fields:
            if field.key == summary_key:
                continue  # rendered below as a multiline box
            label_text = field.label + (" *" if field.required else "")
            ttk.Label(grid, text=label_text).grid(
                row=row, column=col * 2, sticky=tk.W, padx=(0, 6), pady=3
            )
            var = tk.StringVar()
            entries[field.key] = var
            ttk.Entry(grid, textvariable=var, width=32).grid(
                row=row, column=col * 2 + 1, sticky=tk.W, pady=3
            )
            col += 1
            if col == 2:
                col = 0
                row += 1

        # ── Career summary (multiline) ──────────────────────────────────
        row += 1
        ttk.Label(
            grid,
            text="Career summary * (2–3 sentences about your background; "
            "used for open-ended form questions)",
        ).grid(row=row, column=0, columnspan=4, sticky=tk.W, pady=(10, 2))
        row += 1
        summary_widget = tk.Text(grid, width=80, height=4, wrap=tk.WORD)
        summary_widget.grid(row=row, column=0, columnspan=4, sticky=tk.W)

        # ── Resume (optional, needed for file-upload fields) ────────────
        row += 1
        ttk.Label(grid, text="Resume (PDF or DOCX):").grid(
            row=row, column=0, sticky=tk.W, pady=(12, 3)
        )
        resume_var = tk.StringVar()
        entries["personal_info.resume_path"] = resume_var
        resume_frame = ttk.Frame(grid)
        resume_frame.grid(row=row, column=1, columnspan=3, sticky=tk.W, pady=(12, 3))
        ttk.Entry(
            resume_frame, textvariable=resume_var, width=45, state="readonly"
        ).pack(side=tk.LEFT)

        def browse_resume() -> None:
            path = filedialog.askopenfilename(
                filetypes=[
                    ("Resume files", "*.pdf *.docx *.txt"),
                    ("All files", "*.*"),
                ]
            )
            if path:
                resume_var.set(path)

        ttk.Button(resume_frame, text="Browse…", command=browse_resume).pack(
            side=tk.LEFT, padx=(8, 0)
        )

        # ── Legal declarations (asked, never assumed) ───────────────────
        row += 1
        legal_frame = ttk.LabelFrame(
            grid,
            text="Work eligibility — please answer both",
            padding=10,
        )
        legal_frame.grid(
            row=row, column=0, columnspan=4, sticky=tk.W, pady=(16, 6)
        )

        auth_var = tk.StringVar(value="")
        sponsor_var = tk.StringVar(value="")

        ttk.Label(
            legal_frame,
            text="Are you legally authorized to work in the country you are "
            "applying to?",
        ).pack(anchor=tk.W)
        auth_row = ttk.Frame(legal_frame)
        auth_row.pack(anchor=tk.W, pady=(0, 8))
        ttk.Radiobutton(
            auth_row, text="Yes", variable=auth_var, value="yes"
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Radiobutton(
            auth_row, text="No", variable=auth_var, value="no"
        ).pack(side=tk.LEFT)

        ttk.Label(
            legal_frame,
            text="Will you now or in the future require visa sponsorship?",
        ).pack(anchor=tk.W)
        sponsor_row = ttk.Frame(legal_frame)
        sponsor_row.pack(anchor=tk.W)
        ttk.Radiobutton(
            sponsor_row, text="Yes", variable=sponsor_var, value="yes"
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Radiobutton(
            sponsor_row, text="No", variable=sponsor_var, value="no"
        ).pack(side=tk.LEFT)

        # ── Answers (docs/adr/026): which answers AA may send without
        # showing you, and when it shows them. The same choices and words as
        # Settings → Answers and the CLI (application/services/answer_settings).
        active_rec_policy = self._services.get_recommended_policy()
        seeded_ans_defaults = apply_recommended_defaults_to_profile_dict(
            {},
            active_rec_policy,
        ).get("answer_preferences", {})
        init_trust = str(seeded_ans_defaults.get("trust") or "never")
        init_timing = str(seeded_ans_defaults.get("review_timing") or "end")
        init_drafts = bool(seeded_ans_defaults.get("drafts_enabled") or False)

        row += 1
        answers_frame = ttk.LabelFrame(
            grid, text=locale_text("settings.answers_heading"), padding=10)
        answers_frame.grid(row=row, column=0, columnspan=4, sticky=tk.W, pady=(10, 6))
        ttk.Label(answers_frame, text=locale_text("settings.answer_trust") + ":").grid(
            row=0, column=0, sticky=tk.W, padx=(0, 8), pady=2)
        trust_box = ChoiceBox(answers_frame, trust_choices(), init_trust, width=58).grid(
            row=0, column=1, sticky=tk.W, pady=2)
        ttk.Label(answers_frame, text=locale_text("settings.review_timing") + ":").grid(
            row=1, column=0, sticky=tk.W, padx=(0, 8), pady=2)
        timing_box = ChoiceBox(answers_frame, timing_choices(), init_timing, width=58).grid(
            row=1, column=1, sticky=tk.W, pady=2)
        drafts_var = tk.BooleanVar(value=init_drafts)
        ttk.Checkbutton(answers_frame, text=locale_text("settings.drafts_enabled"),
                        variable=drafts_var).grid(row=2, column=0, columnspan=2,
                                                   sticky=tk.W, pady=(4, 0))

        # ── Status + submit ─────────────────────────────────────────────
        status_var = tk.StringVar()
        ttk.Label(
            action_bar, textvariable=status_var, foreground="red", wraplength=780
        ).pack(anchor=tk.W, pady=(0, 4))

        def submit() -> None:
            values: dict[str, str] = {}
            missing: list[str] = []
            for field in fields:
                if field.key == summary_key:
                    value = summary_widget.get("1.0", "end-1c").strip() if summary_widget else ""
                else:
                    value = entries[field.key].get().strip()
                values[field.key] = value
                if field.required and not value:
                    missing.append(field.label)

            if missing:
                status_var.set(
                    "Please complete: " + ", ".join(missing[:6])
                    + ("…" if len(missing) > 6 else "")
                )
                return

            if auth_var.get() not in ("yes", "no") or sponsor_var.get() not in (
                "yes",
                "no",
            ):
                status_var.set(
                    "Please answer both work-eligibility questions (Yes or No)."
                )
                return

            values["personal_info.resume_path"] = resume_var.get().strip()
            if not _confirm_onboarding_resume(values["personal_info.resume_path"]):
                status_var.set(
                    "Please choose a resume file above, or confirm continuing without one."
                )
                return

            legal_answers = {
                "has_work_authorization": auth_var.get() == "yes",
                "requires_sponsorship": sponsor_var.get() == "yes",
            }

            try:
                profile = _build_profile_from_onboarding(
                    values,
                    legal_answers,
                    recommended_policy=active_rec_policy,
                )
                save_answer_settings(
                    profile.answer_preferences, {},
                    trust=str(trust_box.get()), review_timing=str(timing_box.get()),
                    drafts_enabled=bool(drafts_var.get()),
                )
            except ValidationError as exc:
                first = exc.errors()[0] if exc.errors() else {}
                where = " → ".join(str(p) for p in first.get("loc", ())) or "profile"
                status_var.set(f"{where}: {first.get('msg', 'invalid value')}")
                return

            name = profile.profile_name
            try:
                self._repo.save_profile(profile)
            except Exception as exc:  # noqa: BLE001
                logger.error("Onboarding save failed: %s", exc, exc_info=True)
                status_var.set(f"Could not save the profile: {exc}")
                return

            logger.info("Profile '%s' created via onboarding wizard", name)
            self._load_and_start(name)

        ttk.Button(
            action_bar, text="Create Profile & Continue →", command=submit
        ).pack(anchor=tk.W)

    def _load_and_start(self, profile_name: str) -> None:
        """Builds the CapabilitiesRegistry and switches to session config.

        Loads the profile through ProfileRepository (single validation path),
        then passes the validated object to the registry. The registry never
        touches the filesystem for profile data.
        """
        logger.info("Loading registry for profile: %s", profile_name)

        try:
            # Load through the repo — this is the single validation path.
            loaded_profile = self._repo.load_profile(profile_name)
            if loaded_profile is None:
                raise ValueError(f"Profile '{profile_name}' could not be loaded.")

            # Pass the validated object, not a file‑path.
            self.registry = self._services.build_registry(loaded_profile)
            self.profile = self.registry.get_active_profile()

        except Exception as exc:
            logger.error("Registry build failed | error=%s", exc, exc_info=True)
            messagebox.showerror("Error", f"Failed to initialize: {exc}")
            self._on_close()
            return

        if not self.profile:
            messagebox.showerror("Error", f"Failed to load profile '{profile_name}'.")
            self._on_close()
            return

        self.title(f"{self._strings['app_title']} - {self.profile.full_name}")
        self._file_menu.entryconfig("Settings", state=tk.NORMAL)
        self._file_menu.entryconfig("Export Profile…", state=tk.NORMAL)
        self._show_session_config()

    def _on_close(self) -> None:
        """Handles window close: shuts the session down and exits.

        shutdown(), not stop(): the window is going away, so the browser
        must be released even when the agent thread is mid-task and stop()'s
        10-second join expires — the measured orphan path behind this
        button. A session whose run() already ended pays nothing (shutdown
        is idempotent).
        """
        logger.info("Application shutdown requested")
        if self.controller:
            try:
                self.controller.shutdown()
            except Exception as exc:  # noqa: BLE001 — exiting must not be blocked
                logger.warning("Controller shutdown raised during close: %s", exc)

        self.destroy()
        sys.exit(0)

    # =====================================================================
    # SETTINGS EDITOR
    # =====================================================================

    def _open_settings(self) -> None:
        """Opens the Settings Editor modal with the current registry."""
        # Bind profile to a local so mypy narrows it for the closure below —
        # narrowing does not survive into closures for instance attributes.
        profile = self.profile
        if not self.registry or profile is None:
            return

        def _on_save():
            # Rebuild the registry so effective_config reflects saved changes.
            # Only the UserProfile object is needed; no file‑path is required.
            self.registry = self._services.build_registry(profile)
            self.profile = self.registry.get_active_profile()
            logger.info("Settings saved — registry rebuilt")

        vocabulary: tuple = ()
        try:
            if self.registry is not None and self.profile is not None:
                vocabulary = (
                    self._services.build_query_builder(self.profile).automation_platform_vocabulary()
                )
        except Exception as exc:  # noqa: BLE001 — the editor must still open
            logger.warning("Settings: platform vocabulary unavailable: %s", exc)
        SettingsEditor(
            self,
            registry=self.registry,
            on_save=_on_save,
            profile_repo=self._repo,
            on_research=self._open_research,
            platforms_vocabulary=vocabulary,
        )

    def _open_research(self) -> None:
        """Opens the research-consent window (File -> Research… and the
        Settings dialog's Research… button).

        Available from first launch — consent is device-scoped and works
        before any profile or session exists (S6). During a session the
        window uses the controller's consent instance (the one the
        session's observer registered with); before or between sessions it
        uses the pre-session service. Either is safe: the stop channel is
        process-wide (the S2 fix), so a withdrawal stops the running
        observer regardless of which instance issues it.
        """
        research = self._services.research
        if self.controller is not None and self.controller.research_consent is not None:
            research = research.with_consent(self.controller.research_consent)
        ResearchWindow(self, research)

    def _open_search_builder(self) -> None:
        """File → Build a Search…: the query-builder window (device-scoped).

        Works before any profile or session, exactly like Research…. During
        a session the window is handed the controller — the UI port; before
        or between sessions it is handed the pre-session builder service.
        Both expose the identical builder method names, so the window reads
        and writes through one vocabulary either way.
        """
        builder: Any = None
        if self.controller is not None and self.controller.query_builder is not None:
            builder = self.controller
        if builder is None:
            builder = self._services.build_query_builder(self.profile)
        strings = get_strings()
        SearchBuilderWindow(
            self, builder, translate=lambda key: strings.get(key) or locale_text(key)
        )

    # =====================================================================
    # LIFECYCLE (Install / Repair…, Uninstall…)
    # =====================================================================
    # Both are ALWAYS enabled, like Research…: they are device-scoped and
    # work before any profile or session exists. Both delegate to the same
    # engines the CLI uses, through the injected AppServices facade; every
    # word they show comes from lifecycle_wording.py (the parity pin holds
    # the two surfaces together).

    def _open_install(self) -> None:
        """File → Install / Repair…: the GUI surface for managed installation.

        Managed run: repairs the current root. Development run: offers a
        managed install using THIS checkout as the source (recorded
        pre-existing — never deleted by uninstall). Frozen: nothing to do.
        """
        from auto_apply.adapters.primary.gui.lifecycle_window import (  # noqa: PLC0415
            LifecycleMode,
            LifecycleWindow,
        )
        from auto_apply.domain.config import (  # noqa: PLC0415
            IS_FROZEN,
            get_install_root,
            get_run_mode,
            get_runtime_paths,
        )

        if IS_FROZEN:
            messagebox.showinfo(
                "Install / Repair",
                "This AutoApply is a self-contained build — there is nothing to install.",
                parent=self,
            )
            return
        managed_root = get_runtime_paths().managed_root
        try:
            if managed_root is not None:
                engine = self._services.build_install_engine(root=Path(managed_root))
            elif get_run_mode() == "development":
                engine = self._services.build_install_engine(
                    source=get_install_root(),
                    project_origin="preexisting",
                )
            else:
                engine = self._services.build_install_engine()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Install / Repair", f"Cannot read install pins: {exc}", parent=self)
            return
        LifecycleWindow(self, LifecycleMode.INSTALL, install_engine=engine)

    def _open_uninstall(self) -> None:
        """File → Uninstall…: the GUI surface for managed uninstallation.

        Warns first when a session is running (the engine stops every AA
        process — that should never be a surprise). After the report, the
        window offers Close AutoApply so the detached finisher's parent-pid
        wait can complete and the runtime folder can be removed.
        """
        from auto_apply.adapters.primary.gui.lifecycle_window import (  # noqa: PLC0415
            LifecycleMode,
            LifecycleWindow,
        )

        is_running = bool(self.controller is not None and self.controller.is_running)
        if is_running:
            if not messagebox.askyesno(
                "Session running",
                "A session is running. Uninstall will stop it and every other "
                "AA process on this machine. Continue?",
                parent=self,
                default=messagebox.NO,
            ):
                return
        engine = self._services.build_uninstall_engine(is_session_running=is_running)
        LifecycleWindow(
            self,
            LifecycleMode.UNINSTALL,
            uninstall_engine=engine,
            on_close_app=self._on_close,
        )

    # =====================================================================
    # CUSTODY DIALOGS (C2)
    # =====================================================================

    def _export_profile_dialog(self) -> None:
        """Export the active profile as plaintext JSON outside the repository tree."""
        from auto_apply.domain.options.models import PolicyViolationError  # noqa: PLC0415

        if self.profile is None:
            messagebox.showinfo(
                "No profile loaded",
                "Load or create a profile before exporting.",
            )
            return
        try:
            self._repo.check_plaintext_export_allowed()
        except PolicyViolationError as exc:
            logger.warning("Profile export blocked by policy: %s", exc)
            messagebox.showerror("Export blocked by policy", str(exc))
            return
        user_data_override = globals().get("USER_DATA_DIR")
        active_data_dir = (
            user_data_override
            if isinstance(user_data_override, Path)
            else _domain_config.USER_DATA_DIR
        )
        default_export_dir = active_data_dir / "exports"
        try:
            default_export_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.debug("Could not pre-create default export dir %s: %s", default_export_dir, exc)

        directory = filedialog.askdirectory(
            title="Choose a folder for the profile export",
            initialdir=str(default_export_dir),
        )
        if not directory:
            return
        confirmed = messagebox.askokcancel(
            "Plaintext profile export warning",
            "Warning: The exported profile JSON is unencrypted plaintext "
            "containing your personal identity data (name, email, phone, "
            "address, and work history).\n\n"
            "Save it only to a private folder you control, never inside a "
            "shared folder or version-controlled repository.\n\n"
            f"Export plaintext profile JSON to:\n{directory}?",
        )
        if not confirmed:
            return
        try:
            path = self._repo.export_profile(
                self.profile.profile_name, Path(directory)
            )
            messagebox.showinfo(
                "Profile exported",
                f"Profile written to:\n{path}\n\n"
                "Note: This file is unencrypted plaintext containing personal "
                "identity data. Delete or move it once your transfer is complete.",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Profile export failed: %s", exc)
            messagebox.showerror("Export failed", str(exc))

    def _export_results_dialog(self) -> None:
        """Export the current session's discovered jobs to a CSV file."""
        if self.controller is None:
            return
        directory = filedialog.askdirectory(
            title="Choose a folder for the results CSV"
        )
        if not directory:
            return
        try:
            path = self.controller.export_session_results(Path(directory))
            messagebox.showinfo("Results exported", f"Results written to:\n{path}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Results export failed: %s", exc)
            messagebox.showerror("Export failed", str(exc))

    def _show_session_history(self) -> None:
        """Opens the session history window (past runs from the reports dir)."""
        if self.controller is None:
            return
        entries = self.controller.list_session_history()
        lines = format_history_lines(entries)

        win = tk.Toplevel(self)
        win.title("Session History")
        win.geometry("760x480")
        win.transient(self)

        ttk.Label(
            win,
            text="Past sessions (newest first)",
            font=("Segoe UI", 12, "bold"),
            padding=10,
        ).pack(anchor=tk.W)

        viewer = ScrolledText(win, state="disabled", wrap=tk.WORD, font=("Consolas", 9))
        viewer.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        viewer.configure(state="normal")
        viewer.insert(tk.END, "\n".join(lines))
        viewer.configure(state="disabled")

        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, 10))

    # =====================================================================
    # VIEW MANAGEMENT (display)
    # =====================================================================

    def _show_session_config(self) -> None:
        """Shows the session configuration wizard.

        The wizard emits a typed SessionRequest (stage U3) and calls back
        into _on_session_start with it. It also shows the autonomy state and
        offers the control before every Start (stage E1).
        """
        self._clear_view()
        platforms_vocabulary: tuple = ()
        preview_factory = None
        locked_platforms = None
        try:
            policy = self.registry.get_admin_policy() if self.registry else None
            locked = getattr(policy, "search_platforms", None) if policy else None
            if locked is not None:
                locked_platforms = tuple(locked)
            else:
                platforms_vocabulary = (
                    self._services.build_query_builder(self.profile).automation_platform_vocabulary()
                )
            registry = self.registry
            profile = self.profile
            if profile is not None:
                def preview_factory(request):  # noqa: E731
                    return self._services.build_search_plan_preview(
                        profile, request, registry=registry
                    )

        except Exception as exc:
            logger.warning(
                "Session wizard: platform vocabulary/preview unavailable: %s", exc
            )
        wizard = GUIWizard(
            parent=self._main_container,
            on_complete=self._on_session_start,
            profile=self.profile,
            profile_repo=self._repo,
            controller=self.controller,
            platforms_vocabulary=platforms_vocabulary,
            preview_factory=preview_factory,
            locked_platforms=locked_platforms,
        )
        wizard.pack(fill=tk.BOTH, expand=True)

    def _show_guidashboard(self) -> None:
        """Shows the live session gui dashboard."""
        self._clear_view()
        self._guidashboard = GUIDashboard(self._main_container)
        # bind_session wires the dashboard to the session's controller so the
        # polled HITL modal can call provide_approval. Nothing is subscribed
        # to any bus — the poll in _poll_guidashboard drives both the modal
        # and the activity feed through the port.
        if self.controller is not None:
            self._guidashboard.bind_session(self.controller)
        self._guidashboard.pack(fill=tk.BOTH, expand=True)
        self._poll_guidashboard()

    def _clear_view(self) -> None:
        """Destroys all children of the main container."""
        for widget in self._main_container.winfo_children():
            widget.destroy()

    # =========================================================================
    # SESSION STARTUP
    # =========================================================================

    def _on_session_start(self, request: SessionRequest) -> None:
        """Callback when user clicks 'Start' in the wizard.

        This is where the UI connects to the backend:
            1. Build SessionController from the loaded profile.
            2. Translate the typed SessionRequest into WorkUnits.
            3. Start the orchestrator background thread.
            4. Switch to the guidashboard view.
        """
        logger.info("Session start requested | request=%s", request)

        if self.profile is None:
            messagebox.showerror("Session Error", "No profile is loaded.")
            return

        # Release the previous session's controller before building another.
        # A built controller owns a live browser; dropping the reference
        # without shutdown() strands it against the shared profile directory
        # and the new build below is refused. On the ordinary
        # Start -> Stop -> Start path run() has already ended, so this is a
        # no-op; on a previously failed Start it is the only release.
        if self.controller is not None:
            try:
                self.controller.shutdown()
            except Exception as exc:  # noqa: BLE001 — must not block the new session
                logger.warning("Previous controller shutdown raised: %s", exc)
            self.controller = None

        try:
            # 1. Build controller through AppServices.
            self.controller = self._services.build_session(self.profile, profile_repo=self._repo)

            # Custody menu items become available now that a controller exists.
            self._file_menu.entryconfig("Session History…", state=tk.NORMAL)

            # 2. Seed the work queue with initial tasks.
            task_count = self.controller.initialize_session(request)
            logger.info("Queued %d initial tasks", task_count)

            # 3. Start the background orchestrator thread.
            self.controller.start()

            # 4. Switch to the live gui dashboard.
            self._show_guidashboard()

        except Exception as exc:
            logger.error("Session start failed: %s", exc, exc_info=True)
            # The build may have acquired a browser before failing. Release
            # the half-built controller or its browser strands the next Start.
            if self.controller is not None:
                try:
                    self.controller.shutdown()
                except Exception as shutdown_exc:  # noqa: BLE001
                    logger.warning(
                        "Failed-session controller shutdown raised: %s",
                        shutdown_exc,
                    )
                self.controller = None
            messagebox.showerror(
                "Session Error",
                f"Failed to start session: {exc}",
            )

    # =========================================================================
    # GUIDASHBOARD POLLING
    # =========================================================================

    def _poll_guidashboard(self) -> None:
        """Periodically updates the gui dashboard with live session stats.

        Runs on the Tkinter main thread via after(). Reads stats from
        SessionController (thread-safe) and pushes them to the gui dashboard view.
        Also polls HITL gates and the activity stream through the port (D2).
        A session with autonomy on is marked plainly on the status line (E1).
        """
        if not self.controller or not hasattr(self, "_guidashboard"):
            return

        try:
            stats = self.controller.get_stats()
            state = self.controller.get_current_state()

            self._guidashboard.update_metric("discovered", stats.get("jobs_discovered", 0))  # noqa: E501
            self._guidashboard.update_metric("vetted", stats.get("jobs_vetted", 0))
            self._guidashboard.update_metric("applied", stats.get("applications_submitted", 0))  # noqa: E501
            self._guidashboard.update_metric("failed", stats.get("applications_failed", 0))  # noqa: E501

            state_labels = {
                "DISCOVERING": "Searching for jobs...",
                "VETTING": "Analyzing job fit...",
                "APPLYING": "Submitting applications...",
                "IDLE": "Waiting...",
                "PAUSED": "Paused",
                "STOPPED": "Session complete",
            }
            label = state_labels.get(state, state)
            if self.controller.autonomy():
                label = f"AUTONOMY ON — {label}"
            self._guidashboard.update_progress(0, 0, label)

            # ── HITL gates and the activity stream, polled through the port
            # (D2). No direct EventBus subscription anywhere in the GUI.
            approvals = self.controller.pending_approvals()
            if approvals:
                self._guidashboard.show_approval(approvals[0])
            self._guidashboard.feed_activity(self.controller.recent_events())

            # If the session ended, stop polling.
            if not self.controller.is_running and state in ("STOPPED", "FAILED"):
                self._on_session_complete()
                return

        except Exception as exc:
            logger.debug("GUIDashboard poll error: %s", exc)

        # Schedule next poll.
        self.after(self.POLL_INTERVAL_MS, self._poll_guidashboard)

    def _on_session_complete(self) -> None:
        """Called when the orchestrator thread exits."""
        logger.info("Session complete — showing results")
        if self.controller is None:
            logger.warning("Session complete with no controller — nothing to report")
            return
        summary = self.controller.summary()
        self._show_results_window(summary)

    def _show_results_window(self, summary: SessionSummary) -> None:
        """Shows the end-of-session results window (C2).

        Counts first, then the discovered-job list (the collect-run payoff),
        with opt-in export buttons. Run Again returns to session config;
        Close exits the application. A session run with autonomy on is named
        plainly in the results text (E1).
        """
        win = tk.Toplevel(self)
        win.title("Session Complete")
        win.geometry("820x560")
        win.transient(self)

        counts = (
            f"Jobs Discovered: {summary.jobs_discovered}    "
            f"Jobs Vetted: {summary.jobs_vetted}    "
            f"Applied: {summary.applications_submitted}    "
            f"Failed: {summary.applications_failed}    "
            f"Duration: {summary.duration_str}"
        )
        ttk.Label(win, text=counts, font=("Segoe UI", 10, "bold"), padding=10).pack(
            anchor=tk.W
        )

        viewer = ScrolledText(win, state="disabled", wrap=tk.WORD, font=("Consolas", 9))
        viewer.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))
        viewer.configure(state="normal")
        viewer.insert(tk.END, "\n".join(format_results_lines(summary)))
        viewer.configure(state="disabled")

        button_row = ttk.Frame(win, padding=10)
        button_row.pack(fill=tk.X)

        ttk.Button(
            button_row,
            text="Export Results (CSV)…",
            command=self._export_results_dialog,
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            button_row,
            text="Export Profile…",
            command=self._export_profile_dialog,
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            button_row,
            text="Session History…",
            command=self._show_session_history,
        ).pack(side=tk.LEFT, padx=(0, 6))

        def _run_again() -> None:
            win.destroy()
            self._show_session_config()

        ttk.Button(button_row, text="Run Another Session", command=_run_again).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        def _close_and_quit() -> None:
            win.destroy()
            self._on_close()

        ttk.Button(
            button_row,
            text="Close",
            command=_close_and_quit,
        ).pack(side=tk.RIGHT)


def __getattr__(name: str) -> Any:
    if name == "USER_DATA_DIR":
        override = globals().get("USER_DATA_DIR")
        if isinstance(override, Path):
            return override
        return _domain_config.USER_DATA_DIR
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
