"""Provides a graphical editor for User Profile and Application Settings.

This module implements a Toplevel dialog that allows users to modify their
configuration (ApplicationConfig, SearchPreferences, Politeness) and their
identity. It reads the CapabilitiesRegistry to determine if any settings are
locked by an AdminPolicy (Library Mode) and disables those UI elements
accordingly, providing clear visual feedback with a lock icon (🔒).

The "About you" tab (first in the notebook) is the profile's repair path:
every identity field is editable there for the life of the profile, not only
at creation. Its field list is derived from
build_ui_schema(UserProfile, "en") — the profile model, not this file, is
the source of truth for which fields exist. resume_path and cover_letter are
deliberately NOT repeated there; they already live in the Documents tab, and
one field must have exactly one editor.

Layout contract (two rules, both load-bearing — see _build_ui's docstring
and _build_scrollable_tab's docstring for the full reasoning):
    1. The Save/Cancel button frame packs BEFORE the notebook. Reversing
       that order makes the buttons vanish on any window smaller than the
       notebook's requested height — and the test suite cannot see it.
    2. Tabs with data-driven content (About you, Search) are built inside a
       scrolling canvas. A 1366x768 laptop is AA's worst-case user; twelve
       label+entry rows do not fit it otherwise.

The footer carries a Research… button when the app provides one — the second
door to the research-consent window (File → Research… is the first), which
keeps the consent text's "Settings → Research" path literally true without
changing a word of the consent text (a rewording would force re-consent).

Admin Lock Behavior:
    When a field is locked by admin policy, the UI element is disabled (greyed
    out), the label shows a lock icon, and the save logic skips that field
    entirely — the user's base profile is never overwritten with the admin's
    temporary enforcement value.

    Lockable fields (all in the Safety & Throttling and Browser tabs):
        - force_headless          -> Headless mode checkbox
        - max_applications_per_session -> Daily limit spinbox
        - force_humanization      -> Humanization checkbox
        - force_respect_robots_txt -> Robots.txt checkbox
        - min_action_delay_seconds -> Action delay spinbox
        - allowed_browsers        -> Browser dropdown (filtered, not disabled)
"""

import tkinter as tk
from collections.abc import Callable
from tkinter import filedialog, messagebox, ttk
from typing import Any, get_args

from auto_apply.adapters.primary.gui.choice_widget import ChoiceBox
from auto_apply.adapters.primary.gui.scrolling import styled_scrollbar
from auto_apply.adapters.primary.gui.strings import get_strings, locale_text
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.profile import (
    EmploymentType,
    UserProfile,
    WorkplaceType,
    make_portable_path,
    prepare_cover_letter_for_storage,
)
from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort
from auto_apply.domain.ports.registry_port import RegistryPort
from auto_apply.domain.presentation.policy_wording import (
    format_policy_banner,
    format_policy_lock_badge,
    format_recommended_suggestion_note,
)
from auto_apply.domain.presentation.answer_settings import (
    effective_answer_settings,
    save_answer_settings,
    timing_choices,
    trust_choices,
)
from auto_apply.domain.presentation.choice_field import choices_for
from auto_apply.domain.presentation.ui_schema import (
    UIField,
    about_you_field_keys,
    build_ui_schema,
)


def _field_options(field: UIField | None, fallback: tuple[str, ...]) -> tuple[str, ...]:
    """Return a schema field's options, guarding the optional on BOTH halves.

    ``UIField.options`` is ``tuple[str, ...] | None`` — checking only that the
    field exists leaves a None iterable downstream.
    """
    if field is not None and field.options is not None:
        return field.options
    return fallback


def _motion_choices(strings: dict[str, str]) -> tuple[tuple[str, str], ...]:
    """Layer 0 of the layered settings pattern (ADR 018): three plain-
    language choices anyone understands, mapped to the canonical
    MotionProfile names the session validates against."""
    return (
        (strings["motion_option_human"], "human"),
        (strings["motion_option_careful"], "careful"),
        (strings["motion_option_instant"], "instant"),
    )


#: The About-you field list is shared with the CLI's settings screen: one
#: definition (application/services/ui_schema.about_you_field_keys).
_about_you_field_keys = about_you_field_keys


class SettingsEditor(tk.Toplevel):
    """A modal window for editing user settings using a tabbed interface.

    Injects CapabilitiesRegistry instead of a raw profile so the UI can
    dynamically grey out fields locked by admin policy.
    """

    def __init__(
        self,
        parent: tk.Misc,          # was tk.Widget, but mypy cannot narrow Toplevel to Widget
        registry: RegistryPort,
        on_save: Callable[[], None],
        profile_repo: ProfileRepositoryPort,
        on_research: "Callable[[], None] | None" = None,
        platforms_vocabulary: tuple = (),
    ) -> None:
        super().__init__(parent)
        self.registry = registry
        self._on_research = on_research
        self.profile = registry.get_active_profile()
        raw_pol = registry.get_admin_policy()
        self.admin_policy = (
            raw_pol
            if (raw_pol is not None and raw_pol.is_mandatory)
            else AdminPolicy.empty()
        )
        self.recommended_policy: AdminPolicy | None = getattr(
            registry, "get_recommended_policy", lambda: None
        )()
        self.on_save_callback = on_save
        self.strings = get_strings()
        self.repo = profile_repo
        self._platforms_vocabulary = tuple(platforms_vocabulary)
        self._platform_vars: dict[str, tk.BooleanVar] = {}

        self.title(f"Settings - {self.profile.profile_name}")
        self.geometry("700x650")
        self.transient(parent)  # type: ignore[call-overload]
        self.grab_set()

        self._vars: dict[str, tk.Variable] = {}
        #: Multiple-choice settings, keyed like _vars (application/services/choice_field).
        self._choices: dict[str, ChoiceBox] = {}
        self._summary_text: tk.Text | None = None

        try:
            self._ui_schema: list[UIField] = build_ui_schema(UserProfile, "en")
        except Exception:
            self._ui_schema = []

        self._build_ui()

    # =====================================================================
    # UI CONSTRUCTION
    # =====================================================================

    def _build_ui(self) -> None:
        """Constructs the tabbed interface.

        PACK ORDER IS LOAD-BEARING — do not "tidy" it back.

        Tk's packer allocates space in pack order and gives expand=True
        children only what is LEFT OVER after earlier siblings are
        allocated. Packing the notebook (fill=BOTH, expand=True) first and
        the button frame second means that whenever the notebook's requested
        height exceeds the dialog, the button frame is allocated zero height
        and the Save/Cancel buttons vanish — while the test suite stays
        green, because this is a rendered-layout defect no source-level test
        can see. The button frame and the admin banner are therefore packed
        BEFORE the notebook so they reserve their space first; the notebook
        then gets what remains. If you are reading this because the buttons
        disappeared again: the order below is the fix, not the bug.
        """
        container = ttk.Frame(self, padding="15")
        container.pack(fill=tk.BOTH, expand=True)

        # Policy banner (shown when mandatory locks or recommended suggestions exist)
        if self.admin_policy.is_mandatory and self.admin_policy.has_any_constraint():
            banner = ttk.Label(
                container,
                text=format_policy_banner(self.admin_policy),
                font=("Segoe UI", 9, "italic"),
                foreground="#B8860B",
            )
            banner.pack(anchor=tk.W, side=tk.BOTTOM, pady=(10, 0))
        elif (
            self.recommended_policy is not None
            and self.recommended_policy.has_any_constraint()
        ):
            banner = ttk.Label(
                container,
                text=format_recommended_suggestion_note(self.recommended_policy),
                font=("Segoe UI", 9, "italic"),
                foreground="gray",
            )
            banner.pack(anchor=tk.W, side=tk.BOTTOM, pady=(10, 0))

        # Footer buttons — packed BEFORE the notebook, side=BOTTOM, so the
        # packer reserves their height no matter how tall the tabs get.
        btn_frame = ttk.Frame(container, padding="0 10 0 0")
        btn_frame.pack(fill=tk.X, side=tk.BOTTOM)
        if self._on_research is not None:
            ttk.Button(
                btn_frame, text="Research…", command=self._on_research
            ).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Cancel", command=self.destroy).pack(
            side=tk.RIGHT, padx=5
        )
        ttk.Button(btn_frame, text="Save Changes", command=self._save_changes).pack(
            side=tk.RIGHT, padx=5
        )

        notebook = ttk.Notebook(container)
        notebook.pack(fill=tk.BOTH, expand=True)

        self._build_about_you_tab(notebook)
        self._build_browser_tab(notebook)
        self._build_search_tab(notebook)
        self._build_safety_tab(notebook)
        self._build_documents_tab(notebook)
        self._build_answers_tab(notebook)
        self._build_accessibility_tab(notebook)

    # =====================================================================
    # SCROLLING TAB HELPER
    # =====================================================================

    def _build_scrollable_tab(self, notebook: ttk.Notebook, title: str) -> ttk.Frame:
        """Create a tab whose content scrolls vertically when it exceeds the window.

        Returns the inner content frame to populate. Tabs with data-driven
        content (About you, Search) can outgrow a 1366x768 laptop screen —
        AA's worst-case user — and a tab that cannot scroll hides its own
        fields. Tabs with fixed small content (Browser, Safety, Documents)
        are built plain; if one of them ever grows data-driven rows, route it
        through this helper instead of adding a fixed-height frame.

        The mousewheel is bound only while the pointer is over this tab's
        canvas, so scrolling one tab never moves another. Button-4/5 are
        bound alongside MouseWheel because X11 reports wheel events that way
        and AA targets Linux library machines.
        """
        outer = ttk.Frame(notebook)
        notebook.add(outer, text=title)

        canvas = tk.Canvas(outer, highlightthickness=0)
        scrollbar = styled_scrollbar(outer, tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        inner = ttk.Frame(canvas, padding="20")
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _on_inner_configure(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(event) -> None:
            # Keep the inner frame as wide as the canvas itself.
            canvas.itemconfigure(window_id, width=event.width)

        inner.bind("<Configure>", _on_inner_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        def _scroll_units(units: int) -> None:
            canvas.yview_scroll(units, "units")

        def _on_mousewheel(event) -> None:
            # Sign-based: macOS deltas are too small for delta/120 math.
            if event.delta > 0:
                _scroll_units(-1)
            elif event.delta < 0:
                _scroll_units(1)

        def _bind_wheel(_event=None) -> None:
            canvas.bind_all("<MouseWheel>", _on_mousewheel)
            canvas.bind_all("<Button-4>", lambda e: _scroll_units(-1))
            canvas.bind_all("<Button-5>", lambda e: _scroll_units(1))

        def _unbind_wheel(_event=None) -> None:
            canvas.unbind_all("<MouseWheel>")
            canvas.unbind_all("<Button-4>")
            canvas.unbind_all("<Button-5>")

        canvas.bind("<Enter>", _bind_wheel)
        canvas.bind("<Leave>", _unbind_wheel)

        return inner

    # =====================================================================
    # TAB 0 — ABOUT YOU (identity; the profile's repair path)
    # =====================================================================

    def _build_about_you_tab(self, notebook: ttk.Notebook) -> None:
        """Tab 0: every identity field, editable for the life of the profile.

        This is the screen that can always fix a wrong name, email, phone or
        address — including a profile assembled from the bundled template.
        The field list is schema-derived (_about_you_field_keys), so the
        profile model is the single source of truth for which fields exist.
        Content sits inside the scrolling canvas from _build_scrollable_tab:
        twelve label+entry rows do not fit a 1366x768 laptop otherwise.
        """
        frame = self._build_scrollable_tab(notebook, "About you")

        ttk.Label(
            frame,
            text=f"Profile: {self.profile.profile_name}",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.W)
        self._add_note(
            frame,
            "The profile name is chosen when the profile is created and "
            "cannot be edited here.",
        )

        keys = _about_you_field_keys()
        for key in keys:
            value = self._resolve_profile_value(key)
            if key == "career_summary":
                ttk.Label(frame, text="Career summary:").pack(
                    anchor=tk.W, pady=(10, 2)
                )
                self._summary_text = tk.Text(frame, width=70, height=4, wrap=tk.WORD)
                self._summary_text.pack(anchor=tk.W, fill=tk.X)
                if value:
                    self._summary_text.insert("1.0", str(value))
                continue

            schema_field = self._schema_field(key)
            label = schema_field.label if schema_field else key.split(".")[-1].replace("_", " ").title()

            if isinstance(value, bool) or (schema_field and schema_field.kind == "bool"):
                self._add_checkbox(frame, label, key, bool(value))
                continue

            if schema_field is not None and schema_field.kind == "select" \
                    and schema_field.options:
                # A list of allowed values (a name suffix): a drop-down with
                # "(none)" for an optional field, never free text the
                # profile would refuse.
                ttk.Label(frame, text=f"{label}:").pack(anchor=tk.W, pady=(8, 2))
                self._choices[key] = ChoiceBox(
                    frame, choices_for(schema_field,
                                       none_label=locale_text("settings.choice_none")),
                    value, width=48,  # lines up with the 50-character text boxes
                ).pack(anchor=tk.W)
                continue

            if isinstance(value, list):
                display = ", ".join(str(v) for v in value)
            else:
                display = "" if value is None else str(value)

            ttk.Label(frame, text=f"{label}:").pack(anchor=tk.W, pady=(8, 2))
            var = tk.StringVar(value=display)
            self._vars[key] = var
            ttk.Entry(frame, textvariable=var, width=50).pack(anchor=tk.W)

    def _resolve_profile_value(self, key: str) -> Any:
        """Walk a dotted schema key down the profile object."""
        node: Any = self.profile
        for part in key.split("."):
            node = getattr(node, part, None)
            if node is None:
                return None
        return node

    def _assign_profile_value(self, key: str, value: Any) -> None:
        """Assign a value back down a dotted schema key, validating via the model."""
        parts = key.split(".")
        node: Any = self.profile
        for part in parts[:-1]:
            node = getattr(node, part)
        setattr(node, parts[-1], value)

    @staticmethod
    def _split_csv(text: str) -> list[str]:
        return [t.strip() for t in text.split(",") if t.strip()]

    def _build_browser_tab(self, notebook: ttk.Notebook) -> None:
        """Tab: Browser Configuration."""
        frame = ttk.Frame(notebook, padding="20")
        notebook.add(frame, text="Browser Engine")

        config = self.profile.app_config
        self._MOTION_CHOICES = _motion_choices(self.strings)

        # 1. Headless Mode (Admin Lockable)
        # mypy cannot narrow force_headless through the separate headless_locked
        # boolean, so the None check is repeated inline where it can narrow.
        headless_locked = self.admin_policy.is_field_locked("force_headless")
        headless_state = tk.DISABLED if headless_locked else tk.NORMAL
        headless_label = self._lock_label("Run Headless (Invisible)", headless_locked)
        headless_val = (
            bool(self.admin_policy.force_headless)
            if headless_locked and self.admin_policy.force_headless is not None
            else config.headless_mode
        )

        self._add_checkbox(frame, headless_label, "headless_mode", headless_val, state=headless_state)  # noqa: E501
        self._add_note(frame, "Faster, but you cannot see the browser actions.")

        # 2. Preferred Browser (Admin Filterable)
        ttk.Label(frame, text="Preferred Browser:").pack(anchor=tk.W, pady=(15, 5))

        browser_var = tk.StringVar(value=config.preferred_browser)
        self._vars["preferred_browser"] = browser_var

        combo = ttk.Combobox(frame, textvariable=browser_var, state="readonly", width=30)  # noqa: E501
        allowed_browsers = self.registry.get_allowed_browsers()
        combo["values"] = tuple(allowed_browsers)

        if config.preferred_browser not in allowed_browsers and allowed_browsers:
            combo.set(allowed_browsers[0])

        combo.pack(anchor=tk.W)
        if self.admin_policy.is_field_locked("allowed_browsers"):
            self._add_note(frame, f"Options restricted: {format_policy_lock_badge(self.admin_policy)}.")

        # 3. Pointer & scroll behaviour (Admin Lockable, field-level)
        # The honest home of "how human AA moves": the motion profile. The
        # stealth-driver checkbox below never governed this.
        motion_locked = self.admin_policy.is_field_locked("motion_profile")
        motion_label = self._lock_label(
            self.strings["motion_profile_label"], motion_locked
        )
        ttk.Label(frame, text=motion_label).pack(anchor=tk.W, pady=(15, 5))

        self._motion_display_to_name = {
            display: name for display, name in self._MOTION_CHOICES
        }
        self._motion_name_to_display = {
            name: display for display, name in self._MOTION_CHOICES
        }
        if motion_locked:
            current_motion = self.admin_policy.motion_profile
        else:
            # Show the EFFECTIVE profile: the user's pick, else the resolved
            # app-wide default the session would actually use.
            current_motion = config.motion_profile or self._effective_motion_profile()
        motion_var = tk.StringVar(
            value=self._motion_name_to_display.get(
                (current_motion or "human").strip().lower(),
                self._motion_name_to_display["human"],
            )
        )
        self._vars["motion_profile"] = motion_var
        motion_combo = ttk.Combobox(
            frame,
            textvariable=motion_var,
            values=tuple(self._motion_display_to_name),
            state=tk.DISABLED if motion_locked else "readonly",
            width=38,
        )
        motion_combo.pack(anchor=tk.W)
        if motion_locked:
            self._add_note(frame, format_policy_lock_badge(self.admin_policy))
        else:
            self._add_note(frame, self.strings["motion_profile_note"])

        # 4. Stealth driver — governed ONLY by blocked_tools: ['undetected_chromedriver'],
        # never by force_humanization (which governs pacing and motion only).
        stealth_blocked = self.admin_policy.is_tool_blocked("undetected_chromedriver")
        humanize_state = tk.DISABLED if stealth_blocked else tk.NORMAL
        humanize_label = self._lock_label(self.strings["stealth_driver_label"], stealth_blocked)  # noqa: E501
        humanize_val = False if stealth_blocked else config.enable_behavior_humanization

        self._add_checkbox(frame, humanize_label, "humanize", humanize_val, state=humanize_state)  # noqa: E501
        self._add_note(frame, self.strings["stealth_driver_note"])  # noqa: E501

    def _build_search_tab(self, notebook: ttk.Notebook) -> None:
        """Tab: Job Search Preferences.

        Scrollable like About you: the checkbox lists are enum-driven and
        grow with the domain model, so a fixed-height frame would eventually
        hide options on a small screen.
        """
        frame = self._build_scrollable_tab(notebook, "Search Criteria")

        prefs = self.profile.search_preferences

        # Salary
        ttk.Label(frame, text="Minimum Expected Salary ($):").pack(anchor=tk.W, pady=(0, 5))  # noqa: E501
        current_salary = prefs.expected_salary if prefs.expected_salary else 0
        self._add_spinbox(frame, "expected_salary", current_salary, 0, 1_000_000, 5000)

        # Workplace Types — options read from ui_schema so adding a new
        # WorkplaceType to the domain model automatically appears here.
        ttk.Label(frame, text="Workplace Types:").pack(anchor=tk.W, pady=(15, 5))
        current_types = set(prefs.workplace_types or [])
        wp_field = self._schema_field("search_preferences.workplace_types")
        wp_options = _field_options(wp_field, ("in-office", "hybrid", "remote"))
        for opt in wp_options:
            self._add_checkbox(
                frame,
                opt.replace("-", " ").title(),
                f"wp_{opt}",
                opt in current_types,
            )

        # Employment Types — driven by ui_schema; absent from editor before.
        ttk.Label(frame, text="Employment Types:").pack(anchor=tk.W, pady=(15, 5))
        current_et = set(prefs.employment_types or [])
        et_field = self._schema_field("search_preferences.employment_types")
        et_options = _field_options(
            et_field, ("full-time", "part-time", "contract", "temporary", "internship")
        )
        for opt in et_options:
            self._add_checkbox(
                frame,
                opt.replace("-", " ").title(),
                f"et_{opt}",
                opt in current_et,
            )

        # Hiring platforms for automated site-restricted search — the
        # persistent default the session wizard can override, admin-lockable
        # like the other safety settings (the layered-settings pattern).
        platforms_locked = self.admin_policy.is_field_locked("search_platforms")
        ttk.Label(frame, text=self.strings["platforms_settings_label"]).pack(
            anchor=tk.W, pady=(15, 5)
        )
        if platforms_locked:
            locked = self.admin_policy.search_platforms or []
            self._add_note(
                frame,
                f"{format_policy_lock_badge(self.admin_policy)}: {', '.join(locked) or '—'}",
            )
        elif not self._platforms_vocabulary:
            self._add_note(frame, self.strings["platforms_unavailable"])
        else:
            current = set(self.profile.app_config.search_platforms or [])
            for offer in self._platforms_vocabulary:
                label = offer.name + (
                    f" {self.strings['platforms_unverified_suffix']}"
                    if not offer.eligible
                    else ""
                )
                var = tk.BooleanVar(value=offer.name in current)
                chk = ttk.Checkbutton(
                    frame,
                    text=label,
                    variable=var,
                    state=tk.NORMAL if offer.eligible else tk.DISABLED,
                )
                chk.pack(anchor=tk.W, pady=2)
                if offer.eligible:
                    self._platform_vars[offer.name] = var
            self._add_note(frame, self.strings["platforms_settings_note"])

    def _build_safety_tab(self, notebook: ttk.Notebook) -> None:
        """Tab: Rate Limiting & Safety.

        All fields in this tab are candidates for admin locking because they
        govern device compliance and internet conduct.
        """
        frame = ttk.Frame(notebook, padding="20")
        notebook.add(frame, text="Safety & Throttling")

        config = self.profile.app_config
        politeness = self.profile.politeness

        # 1. Daily Limit & Session Cap (0 = zero applications allowed)
        daily_locked = self.admin_policy.is_field_locked("daily_application_limit")
        limit_locked = self.admin_policy.is_field_locked("max_applications_per_session")
        limit_state = tk.DISABLED if limit_locked else tk.NORMAL
        daily_label = self._lock_label(
            "Max Applications per Day (50 (default), 0 = none):", daily_locked
        )
        ttk.Label(frame, text=daily_label).pack(anchor=tk.W, pady=(0, 5))
        daily_cap = (
            self.admin_policy.daily_application_limit
            if daily_locked and self.admin_policy.daily_application_limit is not None
            else 1000
        )
        self._add_spinbox(
            frame,
            "daily_limit",
            min(config.daily_application_limit, daily_cap),
            0,
            daily_cap,
            5,
            state=tk.DISABLED if daily_locked else tk.NORMAL,
        )

        session_label = self._lock_label(
            "Max Applications per Session (25 (default), 0 = none):", limit_locked
        )
        ttk.Label(frame, text=session_label).pack(anchor=tk.W, pady=(12, 5))
        admin_cap = (
            self.admin_policy.max_applications_per_session
            if limit_locked and self.admin_policy.max_applications_per_session is not None
            else 1000
        )
        raw_session = (
            config.max_applications_per_session
            if config.max_applications_per_session is not None
            else int(self.registry.get_effective_config("max_applications_per_session", 25) or 25)
        )
        current_session_limit = min(raw_session, admin_cap)
        self._add_spinbox(
            frame, "session_limit", current_session_limit, 0, admin_cap, 5, state=limit_state
        )

        # 2. Action Delay (Admin Lockable — min floor)
        delay_locked = self.admin_policy.is_field_locked("min_action_delay_seconds")
        delay_state = tk.DISABLED if delay_locked else tk.NORMAL
        delay_label = self._lock_label("Delay Between Actions (Seconds):", delay_locked)

        ttk.Label(frame, text=delay_label).pack(anchor=tk.W, pady=(15, 5))

        if delay_locked and self.admin_policy.min_action_delay_seconds is not None:
            delay_val = self.admin_policy.min_action_delay_seconds
        else:
            delay_val = politeness.default_delay

        self._add_spinbox(frame, "default_delay", delay_val, 1.0, 60.0, 0.5, state=delay_state)  # noqa: E501

        # 3. Robots.txt Compliance (planned until the unified RFC 9309 robots gate lands)
        robots_locked = self.admin_policy.is_field_locked("force_respect_robots_txt")
        robots_state = tk.DISABLED if robots_locked else tk.NORMAL
        robots_label = self._lock_label(
            "Respect robots.txt (on (default); planned — not yet enforced at runtime)",
            robots_locked,
        )
        robots_val = True if robots_locked else politeness.respect_robots_txt

        self._add_checkbox(frame, robots_label, "robots_txt", robots_val, state=robots_state)  # noqa: E501

    def _build_documents_tab(self, notebook: ttk.Notebook) -> None:
        """Tab: Resume & Cover Letter Management."""
        frame = ttk.Frame(notebook, padding="20")
        notebook.add(frame, text="Documents")

        personal = self.profile.personal_info

        # Resume path
        ttk.Label(frame, text="Resume (PDF):").pack(anchor=tk.W, pady=(0, 5))
        resume_frame = ttk.Frame(frame)
        resume_frame.pack(fill=tk.X, pady=(0, 10))

        resume_var = tk.StringVar(
            value=str(personal.resume_path) if personal.resume_path else ""
        )
        self._vars["resume_path"] = resume_var
        ttk.Entry(resume_frame, textvariable=resume_var, state="readonly").pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Button(
            resume_frame,
            text="Browse...",
            command=lambda: self._browse_file(resume_var, [("PDF Documents", "*.pdf")]),
        ).pack(side=tk.RIGHT, padx=(5, 0))

        # Cover letter path
        ttk.Label(frame, text="Cover Letter (PDF, optional):").pack(
            anchor=tk.W, pady=(10, 5)
        )
        cl_frame = ttk.Frame(frame)
        cl_frame.pack(fill=tk.X, pady=(0, 10))

        cover_letter = getattr(personal, "cover_letter", None)
        cl_var = tk.StringVar(
            value=str(cover_letter) if cover_letter else ""
        )
        self._vars["cover_letter"] = cl_var
        ttk.Entry(cl_frame, textvariable=cl_var, state="readonly").pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Button(
            cl_frame,
            text="Browse...",
            command=lambda: self._browse_file(cl_var, [("PDF Documents", "*.pdf")]),
        ).pack(side=tk.RIGHT, padx=(5, 0))

        # Clear buttons
        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(
            btn_frame,
            text="Clear Resume",
            command=lambda: resume_var.set(""),
        ).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(
            btn_frame,
            text="Clear Cover Letter",
            command=lambda: cl_var.set(""),
        ).pack(side=tk.LEFT)

        self._add_note(frame, "Your resume is required. Cover letters are sent when the form supports them.")  # noqa: E501

    # Accessibility (docs/adr/024). Settings, never reasons: the tab asks
    # how AA should work with the person, not why. Each control shows the
    # effective value (the person's choice, else the YAML default); saving
    # stores a value only when it differs from that default or was already
    # the person's, so "inherit" stays inherit.
    _A11Y_TIME_LIMITS: tuple[tuple[str, str], ...] = (
        ("Standard (1x)", "1x"),
        ("3 times as long (3x)", "3x"),
        ("10 times as long (10x)", "10x"),
        ("20 times as long (20x)", "20x"),
        ("No time limit (off)", "off"),
    )
    _A11Y_FLAGS: tuple[tuple[str, str], ...] = (
        ("answer_in_aa", "Answer form questions AA cannot answer in AA's own window"),
        ("focus_asked_field", "Move the browser's keyboard focus to a question AA asks "
                              "you to answer there"),
        ("screen_reader_mode", "Plain, linear text in the terminal (screen readers)"),
        ("reduced_motion", "Reduce motion (no animation or screen redraws)"),
    )

    def _applications_defaults(self) -> dict:
        try:
            section = self.registry.get_effective_config("applications") or {}
        except Exception:
            section = {}
        return section if isinstance(section, dict) else {}

    def _build_answers_tab(self, notebook: ttk.Notebook) -> None:
        """Tab: which answers AA may send without showing the person, and
        when it shows them (docs/adr/026) — the same choices, words and save
        rule as the CLI (``application/services/answer_settings``)."""
        frame = self._build_scrollable_tab(notebook, locale_text("settings.answers_heading"))
        current = effective_answer_settings(self._applications_defaults(),
                                            self.profile.answer_preferences)
        self._add_note(frame, locale_text("settings.answers_intro"))
        ttk.Label(frame, text=locale_text("settings.answer_trust") + ":").pack(
            anchor=tk.W, pady=(0, 5))
        self._choices["answers.trust"] = ChoiceBox(
            frame, trust_choices(), current["trust"], width=64).pack(anchor=tk.W)
        self._add_note(frame, locale_text("settings.answer_trust_note"))
        ttk.Label(frame, text=locale_text("settings.review_timing") + ":").pack(
            anchor=tk.W, pady=(10, 5))
        self._choices["answers.review_timing"] = ChoiceBox(
            frame, timing_choices(), current["review_timing"], width=64).pack(anchor=tk.W)
        self._add_checkbox(frame, locale_text("settings.drafts_enabled"), "answers_drafts",
                           current["drafts_enabled"])

    def _save_answers(self) -> None:
        trust = self._choices.get("answers.trust")
        timing = self._choices.get("answers.review_timing")
        drafts = self._vars.get("answers_drafts")
        if trust is None or timing is None or drafts is None:
            return
        save_answer_settings(
            self.profile.answer_preferences, self._applications_defaults(),
            trust=str(trust.get()), review_timing=str(timing.get()),
            drafts_enabled=bool(drafts.get()),
        )

    def _a11y_defaults(self) -> dict:
        try:
            section = self.registry.get_effective_config("accessibility") or {}
        except Exception:
            section = {}
        return section if isinstance(section, dict) else {}

    def _build_accessibility_tab(self, notebook: ttk.Notebook) -> None:
        """Tab: how AA works with the person (time limits, answering in AA,
        focus, terminal output, colours and text size)."""
        frame = self._build_scrollable_tab(notebook, "Accessibility")
        prefs = self.profile.accessibility_preferences
        effective = self._a11y_defaults()
        self._add_note(frame, "These settings change how AA works with you. AA never asks "
                              "why, never stores a reason, and never uses them to answer "
                              "an application.")

        ttk.Label(frame, text="How long AA waits for your answers:").pack(
            anchor=tk.W, pady=(0, 5))
        current = str(effective.get("time_limits", "1x"))
        labels = [label for label, _ in self._A11Y_TIME_LIMITS]
        shown = next((label for label, v in self._A11Y_TIME_LIMITS if v == current), labels[0])
        time_var = tk.StringVar(value=shown)
        self._vars["a11y_time_limits"] = time_var
        ttk.Combobox(frame, textvariable=time_var, values=labels, state="readonly",
                     width=28).pack(anchor=tk.W, pady=(0, 10))

        for key, text in self._A11Y_FLAGS:
            self._add_checkbox(frame, text, f"a11y_{key}", bool(effective.get(key, False)))
        self._add_checkbox(frame, "High contrast colours in AA's windows", "a11y_high_contrast",
                           bool(prefs.prefers_high_contrast))
        self._add_checkbox(frame, "Mention a challenge's audio option when AA hands one to "
                                  "you", "a11y_audio", bool(prefs.prefers_audio_captchas))
        ttk.Label(frame, text="Text size in AA's windows (1.0 = normal):").pack(
            anchor=tk.W, pady=(10, 5))
        self._add_spinbox(frame, "a11y_font_scale", float(effective.get("font_scale", 1.0)),
                          0.8, 3.0, 0.1)

    def _save_accessibility(self) -> None:
        prefs = self.profile.accessibility_preferences
        defaults = self._a11y_defaults()

        def keep(key: str, value: object) -> None:
            current = getattr(prefs, key)
            if current is not None or value != defaults.get(key):
                setattr(prefs, key, value)

        if "a11y_time_limits" in self._vars:
            shown = str(self._vars["a11y_time_limits"].get())
            value = dict(self._A11Y_TIME_LIMITS).get(shown, "1x")
            keep("time_limits", value)
        for key, _text in self._A11Y_FLAGS:
            var = self._vars.get(f"a11y_{key}")
            if var is not None:
                keep(key, bool(var.get()))
        if "a11y_font_scale" in self._vars:
            keep("font_scale", round(float(self._vars["a11y_font_scale"].get()), 2))
        if "a11y_high_contrast" in self._vars:
            prefs.prefers_high_contrast = bool(self._vars["a11y_high_contrast"].get())
        if "a11y_audio" in self._vars:
            prefs.prefers_audio_captchas = bool(self._vars["a11y_audio"].get())

    # =====================================================================
    # UI HELPERS
    # =====================================================================

    def _schema_field(self, key: str) -> UIField | None:
        """Returns the UIField for *key*, or None if the schema is unavailable."""
        return next((f for f in self._ui_schema if f.key == key), None)

    def _effective_motion_profile(self) -> str:
        """The motion profile the session would resolve without a user pick.

        Read from the registry's already-merged effective config (the same
        value --check-config prints), never guessed locally.
        """
        try:
            motion = self.registry.get_effective_config("motion") or {}
            name = str(motion.get("profile", "human")).lower()
        except Exception:
            name = "human"
        return name if name in self._motion_name_to_display else "human"

    @staticmethod
    def _lock_label(text: str, locked: bool) -> str:
        """Appends a lock icon to a label if the field is admin-locked."""
        return f"{text} \U0001F512" if locked else text

    def _add_checkbox(
        self, parent, text: str, key: str, initial_value: bool, state=tk.NORMAL
    ) -> None:
        var = tk.BooleanVar(value=initial_value)
        self._vars[key] = var
        chk = ttk.Checkbutton(parent, text=text, variable=var, state=state)
        chk.pack(anchor=tk.W, pady=2)

    def _add_spinbox(
        self, parent, key: str, initial_value, min_val, max_val, step, state=tk.NORMAL
    ) -> None:
        var: tk.Variable
        if isinstance(initial_value, float):
            var = tk.DoubleVar(value=initial_value)
        else:
            var = tk.IntVar(value=initial_value)
        self._vars[key] = var
        spin = ttk.Spinbox(
            parent, from_=min_val, to=max_val, increment=step,
            textvariable=var, width=10, state=state,
        )
        spin.pack(anchor=tk.W)

    def _add_note(self, parent, text: str) -> None:
        ttk.Label(
            parent, text=text, wraplength=600, justify=tk.LEFT,
            font=("Segoe UI", 8, "italic"), foreground="gray",
        ).pack(anchor=tk.W, padx=0, pady=(0, 10))

    def _browse_file(self, var: tk.StringVar, filetypes: list) -> None:
        """Opens a file dialog and sets the result into the given StringVar."""
        path = filedialog.askopenfilename(filetypes=filetypes)
        if path:
            var.set(path)

    # =====================================================================
    # SAVE LOGIC
    # =====================================================================

    def _save_changes(self) -> None:
        """Validates and persists changes to the profile.

        Admin-locked fields are skipped entirely during save. This prevents
        the user's base profile from being overwritten with the admin's
        enforced temporary value. When the policy file is removed, the user's
        original preference is restored automatically.

        Identity fields (About you tab) are assigned through the model, which
        validates on assignment — an invalid email or empty required name
        surfaces here as a dialog, and nothing is written to disk.
        """
        try:
            # -- About you tab (identity fields) -----------------------------
            for key in _about_you_field_keys():
                if key == "career_summary":
                    if self._summary_text is not None:
                        self.profile.career_summary = self._summary_text.get(
                            "1.0", "end-1c"
                        ).strip()
                    continue
                box = self._choices.get(key)
                if box is not None:
                    self._assign_profile_value(key, box.get())
                    continue
                var = self._vars.get(key)
                if var is None:
                    continue
                current = self._resolve_profile_value(key)
                if isinstance(current, bool):
                    self._assign_profile_value(key, bool(var.get()))
                elif isinstance(current, list):
                    self._assign_profile_value(key, self._split_csv(str(var.get())))
                else:
                    self._assign_profile_value(key, str(var.get()).strip())

            # -- Browser tab (skip admin-locked fields) --------------------
            if not self.admin_policy.is_field_locked("force_headless"):
                self.profile.app_config.headless_mode = self._vars["headless_mode"].get()

            self.profile.app_config.preferred_browser = self._vars["preferred_browser"].get()  # noqa: E501

            if not self.admin_policy.is_field_locked("motion_profile"):
                display = self._vars["motion_profile"].get()
                canonical: str | None = self._motion_display_to_name.get(display, "human")
                if (
                    self.profile.app_config.motion_profile is None
                    and canonical == self._effective_motion_profile()
                ):
                    # Untouched: keep inheriting the app-wide default rather
                    # than pinning today's value into the profile.
                    canonical = None
                self.profile.app_config.motion_profile = canonical

            if not self.admin_policy.is_tool_blocked("undetected_chromedriver"):
                self.profile.app_config.enable_behavior_humanization = self._vars["humanize"].get()  # noqa: E501

            # -- Safety tab (skip admin-locked fields) ---------------------
            if (
                "daily_limit" in self._vars
                and not self.admin_policy.is_field_locked("daily_application_limit")
            ):
                self.profile.app_config.daily_application_limit = int(
                    self._vars["daily_limit"].get()
                )
            if (
                "session_limit" in self._vars
                and not self.admin_policy.is_field_locked("max_applications_per_session")
            ):
                chosen_session = int(self._vars["session_limit"].get())
                default_session = int(
                    self.registry.get_effective_config("max_applications_per_session", 25)
                    or 25
                )
                if (
                    self.profile.app_config.max_applications_per_session is not None
                    or chosen_session != default_session
                ):
                    self.profile.app_config.max_applications_per_session = chosen_session

            if not self.admin_policy.is_field_locked("min_action_delay_seconds"):
                self.profile.politeness.default_delay = self._vars["default_delay"].get()  # noqa: E501

            if not self.admin_policy.is_field_locked("force_respect_robots_txt"):
                self.profile.politeness.respect_robots_txt = self._vars["robots_txt"].get()  # noqa: E501

            # -- Search tab (no admin locks currently) ---------------------
            self.profile.search_preferences.expected_salary = self._vars["expected_salary"].get()  # noqa: E501

            # Workplace types — iterate the model's Literal values themselves.
            # Every emitted value is definitionally a WorkplaceType (mypy-safe,
            # no cast) and a Literal the schema didn't render is simply skipped.
            self.profile.search_preferences.workplace_types = [
                wt for wt in get_args(WorkplaceType)
                if self._vars.get(f"wp_{wt}") is not None
                and bool(self._vars[f"wp_{wt}"].get())
            ]

            # Employment types — same pattern.
            self.profile.search_preferences.employment_types = [
                et for et in get_args(EmploymentType)
                if self._vars.get(f"et_{et}") is not None
                and bool(self._vars[f"et_{et}"].get())
            ]

            # Hiring platforms — skipped entirely when admin-locked, so the
            # locked value is never written back over the user's setting, and
            # skipped when unchanged, so "inherit" (None) is never clobbered.
            if self._platform_vars and not self.admin_policy.is_field_locked(
                "search_platforms"
            ):
                checked = [
                    name for name, var in self._platform_vars.items() if var.get()
                ]
                baseline = list(self.profile.app_config.search_platforms or [])
                if set(checked) != set(baseline):
                    self.profile.app_config.search_platforms = checked

            # -- Documents tab ---------------------------------------------
            # Store portable strings, never raw Path objects: relative to
            # PROFILES_DIR when the file lives under it (USB-drive portable),
            # absolute only when it genuinely does not.
            resume_path = self._vars["resume_path"].get().strip()
            self.profile.personal_info.resume_path = (
                make_portable_path(resume_path) if resume_path else None
            )

            # cover_letter is a union: a file path OR raw prose. Paths are
            # made portable; prose is stored byte-identical. Running prose
            # through make_portable_path silently breaks every URL it
            # contains (pathlib collapses "https://" to "https:/").
            self.profile.personal_info.cover_letter = (
                prepare_cover_letter_for_storage(
                    self._vars["cover_letter"].get()
                )
            )

            # -- Accessibility tab -----------------------------------------
            self._save_accessibility()

            # -- Answers tab -------------------------------------------------
            self._save_answers()

            # -- Persist to disk -------------------------------------------
            self.repo.save_profile(self.profile)

            messagebox.showinfo("Saved", "Settings updated successfully.")
            self.on_save_callback()
            self.destroy()

        except Exception as exc:
            messagebox.showerror("Error", f"Failed to save settings: {exc}")
