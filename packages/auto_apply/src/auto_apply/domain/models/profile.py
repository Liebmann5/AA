"""Defines the Pydantic models for a user's complete professional profile.

This module contains a set of strongly-typed, validated data models that
collectively represent all the information about a user that might be required
for a job application. It is designed to be comprehensive, secure, and
extensible. Using Pydantic ensures that the data loaded from the user's JSON
profile is complete, correct, and in the expected format, which prevents a
wide class of runtime errors.

Pydantic V2 Specifics:
- Uses `model_config = ConfigDict(...)` for configuration.
- Enables `validate_assignment=True` to ensure data integrity during GUI edits.
- Uses `mode='before'` for path validators to handle string-to-Path conversion.

Document-path storage contract (resume_path, cover_letter):
    RELATIVE document values are always stored in POSIX form
    (``"documents/cover.pdf"``), so a profile written on Windows can be read
    on Linux and macOS — the USB-stick scenario AA exists for. ABSOLUTE values
    stay native (machine-specific by design). ``PurePath.as_posix()`` converts
    only the platform separator, so on POSIX a filename that legitimately
    contains a backslash is preserved unchanged. The resolver
    (:func:`_resolve_relative_document_path`) additionally accepts legacy
    Windows-form values for profiles already written before this rule.
"""

from pathlib import Path
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    HttpUrl,
    ValidationInfo,
    field_validator,
)

from auto_apply.domain.models.motion_profile import (
    MOTION_PROFILE_NAMES,
    MotionConfig,
)

# --- Type Aliases for controlled vocabularies ---
NameSuffix = Literal["Sr.", "Jr.", "II", "III", "IV", "V"]
WorkplaceType = Literal["in-office", "hybrid", "remote"]
EmploymentType = Literal["full-time", "part-time", "contract", "temporary", "internship"]  # noqa: E501
Gender = Literal["Male", "Female", "Non-binary", "Decline to self-identify"]
Race = Literal[
    "Hispanic or Latino", "White (Not Hispanic or Latino)", "Black or African American",
    "Native Hawaiian or other Pacific Islander", "Asian", "American Indian or Alaska Native",  # noqa: E501
    "Two or more Races (Not Hispanic or Latino)", "Decline to self-identify",
]
VeteranStatus = Literal[
    "I am not a protected veteran",
    "I identify as one or more of the classifications of a protected veteran",
    "I don't wish to answer",
]
BrowserType = Literal["chrome", "firefox", "edge", "safari", "any"]
SalaryFormat = Literal["yearly", "hourly", "monthly"]

VisaSponsorshipType = Literal[
    "H-1B", "H1B Transfer", "H1B Sponsorship",
    "STEM OPT", "CPT", "OPT",
    "L-1", "O-1", "TN", "E-3",
    "E-2", "EB-1", "EB-2", "EB-3",
    "Green Card", "Citizenship", "Other",
]


def make_portable_path(value: str | Path) -> str:
    """Convert a filesystem path into the portable string the model fields store.

    The profile's document fields (``resume_path``, ``cover_letter``) are
    ``str | None`` on purpose: an absolute ``Path`` carries a drive letter,
    and a USB stick mounted as ``E:`` on one library computer and ``F:`` on
    the next would produce a profile that cannot find its own résumé.

    Rules:
      - If the file lives under ``PROFILES_DIR``, store it RELATIVE to
        ``PROFILES_DIR`` (e.g. ``"resume.pdf"``). The resolved accessors
        re-root it at runtime, so the stored string survives drive-letter
        changes and profile migration between machines.
      - Relative values are always stored in POSIX form
        (``"documents/cover.pdf"``), so a profile written on Windows is
        readable on Linux and macOS.
      - Absolute values outside ``PROFILES_DIR`` stay native (a Windows
        absolute path is machine-specific by design).

    This is the single helper every writer (GUI settings editor, GUI
    onboarding, CLI profile creation) must use — never store a raw ``Path``.
    """
    from auto_apply.domain.config import PROFILES_DIR

    candidate = Path(value)
    try:
        relative = candidate.resolve().relative_to(PROFILES_DIR.resolve())
        return relative.as_posix()
    except ValueError:
        if candidate.is_absolute():
            return str(candidate)
        return candidate.as_posix()


def _storage_form_for_document_path(value: str) -> str:
    """Storage form for a document path value, preserving relative/absolute shape.

    RELATIVE values are returned in POSIX form (``"documents/cover.pdf"``) so
    a profile written on Windows can be read on Linux and macOS.
    ``PurePath.as_posix()`` converts only the platform separator, so on POSIX
    a filename that legitimately contains a backslash is preserved unchanged.
    ABSOLUTE values stay native (``expanduser()`` applied), because an
    absolute path is machine-specific by design.

    Unlike :func:`make_portable_path`, this does NOT re-root values under
    PROFILES_DIR — it only normalises the separator form, for validators that
    must not silently relocate user-supplied paths.
    """
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        return str(candidate)
    return candidate.as_posix()


def _resolve_relative_document_path(root: Path, value: str) -> Path | None:
    """Resolve a relative document value against a root directory.

    Relative document values are STORED in POSIX form
    (``"documents/cover.pdf"``), which every platform's ``Path`` accepts
    natively. Profiles already written on Windows hold Windows-form values
    (``"documents\\cover.pdf"``) — on POSIX that reads as one literal filename
    segment, so the separator-normalised form is tried as a fallback.

    Order matters: the raw value is tried first, so a POSIX filename that
    legitimately contains a backslash keeps its meaning; the Windows-form
    interpretation is only a fallback when the raw form does not exist. That
    is the entire tradeoff of accepting legacy Windows-form values, and it is
    scoped to relative document values only.

    Args:
        root: The directory to resolve against (PROFILES_DIR).
        value: The stored relative document value.

    Returns:
        The absolute Path to the existing file, or None if neither form exists.
    """
    raw = root / value
    if raw.exists():
        return raw
    if "\\" in value:
        normalised = root / value.replace("\\", "/")
        if normalised.exists():
            return normalised
    return None


# The document-path predicate lives in a pure module (no pydantic, no AA
# configuration) so the application engine can use it without importing the
# whole profile model; re-exported here for every existing import.
from auto_apply.domain.models.documents import (  # noqa: E402
    DOCUMENT_FILE_SUFFIXES,  # noqa: F401 - public here before the move; kept importable
    is_document_path,
)


def prepare_cover_letter_for_storage(value: str) -> str | None:
    """Normalise a cover-letter field value for storage.

    ``cover_letter`` is a union of a file path and raw prose. Paths are made
    portable (USB-drive safe) via :func:`make_portable_path`; prose is stored
    byte-identical. Running prose through :func:`make_portable_path` silently
    breaks every URL it contains — pathlib collapses ``https://`` to
    ``https:/``.

    This is the single implementation of the storage decision, shared by every
    writer (GUI settings editor, and any future writer), so the decision
    cannot drift from the single :func:`is_document_path` predicate.

    Args:
        value: The raw field value from the user.

    Returns:
        The string to store, or None when the value is empty.
    """
    text = str(value).strip()
    if not text:
        return None
    if is_document_path(text):
        return make_portable_path(text)
    return text


#Identification Information
class PersonalInfo(BaseModel):
    """A model for the user's basic personal and contact information."""
    # V2 Config: Validate data even when modifying attributes after creation
    model_config = ConfigDict(validate_assignment=True, populate_by_name=True)

    first_name: str
    middle_name: str | None = Field(None, description="Optional middle name.")
    last_name: str
    suffix: NameSuffix | None = Field(None, description="Optional name suffix like Jr., Sr., II.")  # noqa: E501
    email: EmailStr
    phone_number: str
    street_address: str
    city: str
    state: str
    zip_code: str
    country: str = "United States"
    pronouns: str | None = Field(None, description="Optional: e.g., 'he/him', 'she/her', 'they/them'")  # noqa: E501
    citizenships: list[str] = Field(default_factory=list, description="List of 2-letter country codes, e.g., ['US', 'DE']")  # noqa: E501

    resume_path: str | None = Field(
        default=None,
        description=(
            "Path to the resume file. Accepts:\n"
            "  - Absolute path: /home/nick/resume.pdf\n"
            "  - Relative path: resume.pdf  (resolved against PROFILES_DIR)\n"
            "  - Relative with subfolder: documents/resume.pdf\n"
            "Using a relative path ensures portability across machines and USB drives."
        ),
    )
    cover_letter: str | None = Field(None, description="A path to a cover letter file or a raw string.")  # noqa: E501

    @property
    def full_address(self) -> str:
        """Returns the user's full address as a formatted string.

        Returns:
            str: The concatenated address string (Street, City, State Zip).
        """
        return f"{self.street_address}, {self.city}, {self.state} {self.zip_code}"

    @field_validator('resume_path', mode='before')
    @classmethod
    def validate_resume_exists(cls, v: Any) -> Any:
        """Normalise the resume path's storage form without touching the disk.

        Existence checks happen at the Interaction Layer, not the Domain
        Layer. Relative values are stored in POSIX form so a profile written
        on Windows resolves on Linux and macOS; absolute values stay native.
        """
        if isinstance(v, (str, Path)):
            return _storage_form_for_document_path(str(v))
        return v

    @field_validator('cover_letter', mode='before')
    @classmethod
    def validate_cover_letter(cls, v: Any) -> Any:
        """Path-normalise ONLY when the value names a file.

        ``cover_letter`` is a union of a file path and raw prose. Path
        normalisation (pathlib) collapses ``//`` and is wrong for prose — it
        silently breaks every URL in the value. Because the model runs with
        ``validate_assignment=True``, this fires on construction AND on every
        assignment, so prose is stored byte-identical or the bug re-fires on
        every profile load. Real document paths are stored in POSIX form when
        relative, native form when absolute (the USB-portability rule).
        """
        if isinstance(v, (str, Path)) and str(v).strip():
            s = str(v)
            if is_document_path(s):
                return _storage_form_for_document_path(s)
            return s
        return v

    def get_resolved_resume_path(self) -> Path | None:
        """Returns the absolute path to the resume file.

        Resolves relative paths against PROFILES_DIR from domain/config.
        Returns None if resume_path is not set or the file does not exist.

        This is the portable alternative to accessing ``resume_path`` directly.
        On a USB drive where the drive letter may change between machines,
        storing a relative path like ``"resume.pdf"`` and resolving it at
        runtime ensures the file is always found. Legacy Windows-form values
        (``"documents\\resume.pdf"``) resolve via the separator fallback in
        :func:`_resolve_relative_document_path`.

        Returns:
            Absolute Path to the resume file, or None if the path is not set
            or the file cannot be found.

        Example:
            >>> info = PersonalInfo(first_name="N", last_name="L", email="n@e.com",
            ...                     resume_path="resume.pdf")
            >>> resolved = info.get_resolved_resume_path()
            >>> # resolved is PROFILES_DIR / "resume.pdf" if that file exists
        """
        if not self.resume_path:
            return None

        from auto_apply.domain.config import PROFILES_DIR

        candidate = Path(self.resume_path)

        # If absolute and exists, use it directly
        if candidate.is_absolute():
            return candidate if candidate.exists() else None

        # If relative, resolve against PROFILES_DIR (raw-first, with a
        # separator fallback for legacy Windows-written profiles)
        return _resolve_relative_document_path(PROFILES_DIR, self.resume_path)

    def get_resolved_cover_letter_path(self) -> Path | None:
        """Returns the absolute path to the cover letter FILE, when the stored
        value names one.

        ``cover_letter`` is a union of a file path and raw prose. Returns None
        when it is unset, when it holds prose, or when the named file does not
        exist — the same re-rooting rule as :meth:`get_resolved_resume_path`:
        absolute paths are used directly, relative paths are resolved against
        PROFILES_DIR so a profile survives a USB drive-letter change. Legacy
        Windows-form values resolve via the separator fallback in
        :func:`_resolve_relative_document_path`.

        The prose-vs-path decision is the single :func:`is_document_path`
        predicate, so the engine and the writers agree on what the stored
        value means.

        Returns:
            Absolute Path to the cover letter file, or None when there is no
            file to attach.
        """
        if not self.cover_letter or not is_document_path(self.cover_letter):
            return None

        from auto_apply.domain.config import PROFILES_DIR

        candidate = Path(self.cover_letter)

        if candidate.is_absolute():
            return candidate if candidate.exists() else None

        return _resolve_relative_document_path(PROFILES_DIR, self.cover_letter)


class ProfessionalLinks(BaseModel):
    """A model for URLs to professional networking sites and portfolios.

    Uses aliases to allow the JSON file to use simple keys like "linkedin"
    while the Python code uses more descriptive attribute names like "linkedin_url".
    """
    model_config = ConfigDict(validate_assignment=True)

    linkedin_url: HttpUrl | None = Field(None, alias="linkedin")
    github_url: HttpUrl | None = Field(None, alias="github")
    portfolio_url: HttpUrl | None = Field(None, alias="portfolio")


class Education(BaseModel):
    """A single entry in the user's educational history."""
    model_config = ConfigDict(validate_assignment=True)

    school: str
    degree: str
    discipline: str
    start_date: str | None = None
    end_date: str | None = None
    #TODO: FIGURE THIS OUT!! (also consider adding validation for GPA format)
    gpa: str | None = None


class WorkExperience(BaseModel):
    """A single past or present job in the user's work history."""
    model_config = ConfigDict(validate_assignment=True)

    company: str
    title: str
    start_date: str
    end_date: str | None = "Present"
    description: str | None = None


class Reference(BaseModel):
    """Contact information for a single professional reference."""
    model_config = ConfigDict(validate_assignment=True)

    name: str
    job_title: str
    company: str
    email: EmailStr
    phone_number: str


class ClearanceDeclaration(BaseModel):
    """A security clearance the user declares they hold.

    Deliberately minimal. ``jurisdiction`` says whose clearance system this
    belongs to; ``level`` is the user's own words for it. AA does not enumerate
    or validate clearance levels — a fixed ``Literal[...]`` of levels would be a
    second source of truth about every country's clearance system, wrong for the
    190 jurisdictions not enumerated and drifting for the ones that are. A
    free-text level the user fills in themselves cannot be wrong about their own
    clearance. A per-jurisdiction picker is a future UX nicety, not a
    correctness requirement, and nothing here forecloses it.
    """

    model_config = ConfigDict(validate_assignment=True)

    jurisdiction: str = Field(description="ISO 3166-1 alpha-2 country whose clearance system this is, e.g. 'US', 'GB'.")  # noqa: E501
    level: str = Field(description="The clearance as the user describes it, in their own words.")  # noqa: E501


class LegalInfo(BaseModel):
    """Optional legal declarations."""
    model_config = ConfigDict(validate_assignment=True)

    #requires_sponsorship: bool | None = Field(None, description="Does the user generally require work visa sponsorship?")  # noqa: E501
    requires_sponsorship: bool = False
    has_work_authorization: bool = True
    non_compete_agreements: list[str] = Field(default_factory=list, description="List of company names the user has a non-compete with.")  # noqa: E501
    # None means "not declared" — an honest absence. It is never coerced to
    # False, because "the user did not tell us" and "the user has no clearance"
    # are different facts, and only the user may assert the second.
    security_clearance: "ClearanceDeclaration | None" = Field(default=None, description="The user's declared security clearance, or None if not declared.")  # noqa: E501
    #TODO: Add more fields as needed
    # "has_work_authorization": true,
    # "work_authorization_details": "Authorized",
    # "has_criminal_record": false,
    # "criminal_record_details": null


class EEOInfo(BaseModel):
    """ A model for Optional Equal Employment Opportunity (EEO) information.

    This data is highly sensitive and should always be optional.
    The names are verbose to be explicit about what they are.
    """
    model_config = ConfigDict(validate_assignment=True)

    gender: Gender | None = None
    race_ethnicity: Race | None = Field(None, alias="race")
    veteran_status: VeteranStatus | None = Field(None, alias="veteran")
    disability_status: bool | None = Field(None, alias="disability")


#! Ask the user if they have any disabilities that would require accommodations then
#! rather than save them just ask users' if they'd like to implement any of these
#! accessibility settings.
class AnswerPreferences(BaseModel):
    """How AA may answer for you, and when you check its answers (ADR-026).

    Two independent choices, separate from whether AA may *send* an
    application without asking (``app_config.human_review_checkpoints``):

    * ``trust`` — which answers AA may send without showing you first.
      ``never`` (the default): every answer AA wrote, matched by meaning, or
      took from a sensitive part of your profile is shown to you.
      ``own_words``: your own words go without review (profile facts, saved
      answers matched word for word, your earlier answers this session).
      ``matched``: also saved answers matched by meaning. ``drafts``: also
      AI drafts that pass AA's checks. A low-confidence answer is always
      shown to you, at every level.
    * ``review_timing`` — when: ``each`` (as each is filled), ``page`` (all of
      a page's before AA moves on), ``end`` (all of them before sending).

    ``drafts_enabled`` turns AI drafts for open-ended questions on or off.
    Each ``None`` means "use AA's default" (``applications`` in
    runtime_defaults.yaml).
    """
    model_config = ConfigDict(validate_assignment=True)

    trust: Literal["never", "own_words", "matched", "drafts"] | None = Field(
        None, description="Which answers AA may send without showing you first.")
    review_timing: Literal["each", "page", "end"] | None = Field(
        None, description="When AA shows you the answers you asked to check: as each is "
                          "filled, a page at a time, or all before sending.")
    drafts_enabled: bool | None = Field(
        None, description="Let AA draft answers to open-ended questions with an AI model.")


class AccessibilityPreferences(BaseModel):
    """How the person wants AA to work with them: settings, never diagnoses.

    AA stores the accommodations a person chooses, not the reason for them:
    nothing here records a disability, and nothing here is ever used to
    answer an application form (a pin enforces that no answer source reads
    these settings). Each ``None`` means "use AA's default"
    (``accessibility`` in runtime_defaults.yaml), so the defaults live in
    one place; the profile carries only what the person changed.
    """
    model_config = ConfigDict(validate_assignment=True)

    ui_language: str = Field("en-US", description="The language code for the UI.")
    prefers_high_contrast: bool = False
    prefers_audio_captchas: bool = Field(
        False, description="Mention a challenge's audio option when AA hands one to you.")
    time_limits: Literal["1x", "3x", "10x", "20x", "off"] | None = Field(
        None, description="How long AA waits for your answers: standard (1x), 3, 10 or 20 "
                          "times as long, or no time limit (off).")
    answer_in_aa: bool | None = Field(
        None, description="Answer the questions AA cannot answer in AA's own window, "
                          "instead of in the website's form.")
    focus_asked_field: bool | None = Field(
        None, description="Move the browser's keyboard focus to a question AA asks you "
                          "to answer there.")
    screen_reader_mode: bool | None = Field(
        None, description="Plain, linear text in the terminal: no screen redraws, no "
                          "box drawing, every choice read out in full.")
    reduced_motion: bool | None = Field(None, description="No animation or screen redraws.")
    font_scale: float | None = Field(None, ge=0.8, le=3.0,
                                     description="Text size in AA's windows (1.0 = normal).")


class JobSearchPreferences(BaseModel):
    """User's criteria and configuration for a job search session."""
    model_config = ConfigDict(validate_assignment=True)

    # Core search criteria
    desired_job_titles: list[str] = Field(..., min_length=1)
    preferred_locations: list[str] = Field(default_factory=list)
    employment_types: list[EmploymentType] = Field(default_factory=list)
    workplace_types: list[WorkplaceType] = Field(default=["in-office", "hybrid", "remote"])  # noqa: E501
    experience_level: list[str] | None = Field(None, alias="experienceLevel")

    # Salary preferences
    expected_salary: int | None = Field(None, alias="salaryExpectations")
    salary_currency: str = "USD"
    salary_format: SalaryFormat = "yearly"

    max_commute_miles: float | None = Field(
        None,
        description="Maximum acceptable one-way commute in miles. None = no limit.",
    )
    skills: list[str] = Field(
        default_factory=list,
        description=(
            "User's self-reported skills and technologies. Used by HardSkillsFilter "
            "to compute overlap with job-required skills. Example: ['Python', 'SQL', 'Docker']."
        ),
    )

    # Best avoided
    blocked_job_titles: list[str] = Field(default_factory=list)
    blocked_locations: list[str] = Field(default_factory=list)
    blocked_companies: list[str] = Field(default_factory=list)
    blocked_vocabulary: list[str] = Field(default_factory=list)  #A way to avoid specific things Ex) diesal mechanic > mechanic || JavaScript  # noqa: E501

class ApplicationPreferences(BaseModel):
    """User preferences for filling out application forms."""
    model_config = ConfigDict(validate_assignment=True)
    earliest_start_date: str | None = Field(None, description="e.g., 'YYYY-MM-DD' or 'Two Weeks'")  # noqa: E501
    cooldown_days: int | None = Field(
        None,
        description=(
            "Days before re-applying to the same company. "
            "None falls back to ThrottlingFilter.DEFAULT_COOLDOWN_DAYS (180)."
        ),
    )


class PolitenessConfig(BaseModel):
    """User-specific settings for rate limiting and robot compliance."""
    model_config = ConfigDict(validate_assignment=True)

    respect_robots_txt: bool = Field(True, description="If false, ignores robots.txt disallow rules.")  # noqa: E501
    default_delay: float = 2.0


class ApplicationConfig(BaseModel):
    """Configuration settings specific to the bot's runtime behavior.

    This separates the 'Human' data from the 'Bot' configuration, allowing
    different runtime strategies for the same person.
    """
    model_config = ConfigDict(validate_assignment=True, populate_by_name=True)

    preferred_browser: BrowserType = Field("any", description="The browser engine to use.")  # noqa: E501
    headless_mode: bool = Field(
        False,
        validation_alias=AliasChoices("headless_mode", "run_headless"),
        description="Run the browser without a visible window (performance / headless hosts).",
    )
    locale: str | None = Field(None, description="Browser locale override.")
    use_proxies: bool = False
    # The proxy endpoint traffic is routed through when use_proxies is on. None
    # means no proxy configured. This is an opt-in advanced feature (paid proxy
    # service, or an advanced/researcher user's own endpoint), off by default.
    # When use_proxies is on and this is None, AA must refuse to launch rather
    # than connect directly — see BrowserCascade._build_config.
    proxy_server: str | None = None
    daily_application_limit: int = Field(
        50,
        ge=0,
        description=(
            "Maximum completed applications across all sessions per local "
            "calendar day: 50 (default). Setting 0 blocks all applications."
        ),
    )
    max_applications_per_session: int | None = Field(
        None,
        ge=0,
        description=(
            "Maximum completed applications in one session: None inherits "
            "25 (default). Setting 0 blocks all applications."
        ),
    )
    # Gates ONLY the undetected-chromedriver stealth driver (registry.py
    # use_stealth_driver). It does not change pacing or pointer motion —
    # those come from motion_profile below. The default mirrors the registry
    # fallback so a profile that never sets it behaves the way the registry
    # always intended; the old False default silently disabled the stealth
    # driver for every GUI-made profile while the label claimed otherwise.
    enable_behavior_humanization: bool = True
    # The user's pointer/scroll behaviour choice (layer 0 of the layered
    # settings pattern, ADR 018): one of MOTION_PROFILE_NAMES, or None to
    # inherit runtime_defaults.yaml's motion.profile. Validated HERE so a
    # bad value is refused in plain words at edit time, not at session
    # build. Folded into the effective config's motion section by
    # CapabilitiesRegistry._merge_config; AdminPolicy.motion_profile wins.
    motion_profile: str | None = Field(
        None,
        description=(
            "Pointer/scroll behaviour profile: 'human' (natural, default), "
            "'careful' (slower, hardest to detect) or 'instant' (no human "
            "pacing — tests only). None inherits the app-wide default."
        ),
    )
    # Engineer/researcher layer: per-field MotionProfile overrides (e.g.
    # {"wheel_tick_ms_min": 40}), validated by the SAME MotionConfig the
    # session is validated with, so a bad key or range is refused at save
    # time with the key, the value and the allowed range in the message.
    motion_overrides: dict[str, Any] | None = Field(
        None,
        description=(
            "Per-field MotionProfile overrides for engineers/researchers, "
            "validated by MotionConfig. Example: {'fitts_a_ms': 150}."
        ),
    )

    @field_validator("motion_profile")
    @classmethod
    def _validate_motion_profile(cls, v: Any) -> Any:
        """Refuse an unknown behaviour profile in plain words, at edit time."""
        if v is None:
            return v
        name = str(v).strip().lower()
        if name not in MOTION_PROFILE_NAMES:
            raise ValueError(
                f"Unknown behaviour profile {v!r}. Choose one of: "
                f"{' | '.join(MOTION_PROFILE_NAMES)} "
                f"(human = natural pacing, careful = slower and stealthier, "
                f"instant = no pacing, for tests)."
            )
        return name

    @field_validator("motion_overrides")
    @classmethod
    def _validate_motion_overrides(cls, v: Any, info: ValidationInfo) -> Any:
        """Validate per-field motion overrides with the session's own validator."""
        if v is None:
            return v
        if not isinstance(v, dict):
            raise ValueError(
                "motion_overrides must be a mapping of MotionProfile field "
                "names to values."
            )
        try:
            # Against the profile the user chose (declared above, so it is
            # already validated); unset means the app-wide default, which
            # the session re-validates at registry build.
            section: dict[str, Any] = {"overrides": dict(v)}
            chosen = info.data.get("motion_profile")
            if chosen:
                section["profile"] = chosen
            MotionConfig.from_mapping({"motion": section})
        except ValueError as exc:
            raise ValueError(f"Invalid motion override: {exc}") from exc
        return dict(v)

    # The persistent default for ATS-targeted (site-restricted) search — the
    # layered-settings pattern (the per-session wizard choice overrides it,
    # and AdminPolicy.search_platforms locks it). None inherits
    # runtime_defaults.yaml's discovery.ats_platforms; an empty list turns
    # the feature off for this profile.
    search_platforms: list[str] | None = Field(
        None,
        description=(
            "Hiring platforms AA may target with automated site-restricted "
            "search (names from resources/ats/). None inherits the app-wide "
            "default; an empty list disables targeting for this profile. "
            "Only measured or vendor-verified platforms are planned."
        ),
    )

    @field_validator("search_platforms")
    @classmethod
    def _validate_search_platforms(cls, v: Any) -> Any:
        """Normalise the platform list; unknown names are refused downstream."""
        if v is None:
            return v
        if not isinstance(v, list):
            raise ValueError(
                "search_platforms must be a list of platform names, "
                f"got {type(v).__name__}."
            )
        out: list[str] = []
        for item in v:
            name = str(item).strip().lower()
            if name and name not in out:
                out.append(name)
        return out

    rotate_user_agent: bool = Field(
        False,
        description=(
            "Pick a random user-agent from the built-in pool on each launch. "
            "Consumed by selenium_provider._get_user_agent via the browser "
            "cascade provider config."
        ),
    )
    user_agent: str | None = Field(
        None,
        description=(
            "Fixed user-agent override. When set (and rotate_user_agent is off), "
            "the browser presents this exact UA string. None = use the default."
        ),
    )
    # TODO(future feature): when True, AA should self-tune runtime performance
    # (concurrency, delays, strategy) to the host machine. Intentionally not yet
    # wired to a consumer — planned, not dead. Do not delete.
    auto_optimize_performance: bool = Field(False, description="Let AA figure out how to keep things running efficiently.")  # noqa: E501
    human_review_checkpoints: list[str] | None = Field(
        None,
        description=(
            "HITL checkpoints where the agent pauses for user approval. "
            "Valid values: AFTER_VETTING, BEFORE_FORM_SUBMIT, "
            "ON_AMBIGUOUS_SUBMISSION, ON_SUSPICIOUS_REDIRECT, ON_LOW_CONFIDENCE_FIELD. "
            "Defaults to [BEFORE_FORM_SUBMIT, ON_SUSPICIOUS_REDIRECT] when null."
        ),
    )


class CustomAnswerTemplate(BaseModel):
    """A pre-authored answer for a specific type of application question.

    The application step engine answers a free-text question with a
    template when every content word of one of its keyword phrases appears
    in the question (case and punctuation ignored; "the", "your" and the
    like do not count). Matching is deliberately literal: a pre-written
    answer sent to the wrong question is worse than being asked, so
    ``"why this role"`` matches "Why do you want this role?" but not "Why
    are you interested in this position?" — add a phrase for each wording
    you want covered.

    Attributes:
        keywords: Keywords or phrases this answer applies to; each phrase
            matches a question containing all of its words. Examples:
            ``["why this role", "why this company", "career goals"]``.
        answer: Your pre-written answer.  Keep under 500 characters for
            form compatibility.
        max_length: Truncation limit.  AA will not paste more than this
            many characters into a form field.
    """
    model_config = ConfigDict(frozen=True)

    keywords: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Keywords or phrases this answer applies to. A phrase matches "
            "a question that contains all of its words (case and "
            "punctuation ignored). "
            "Examples: ['why this role', 'why this company', 'career goals']"
        ),
    )
    answer: str = Field(
        ...,
        min_length=20,
        description=(
            "Your pre-written answer. Keep under 500 characters for form "
            "compatibility."
        ),
    )
    max_length: int = Field(
        default=500,
        description=(
            "Truncation limit. AA will not paste more than this many "
            "characters into a form field."
        ),
    )


class UserProfile(BaseModel):
    """The complete, unified data model for a user's professional persona.

    This is the top-level model that aggregates all other data models in this
    module. It represents the entire `default_profile.json` file.

    This model is loaded from a JSON file, not from .env.
    """
    model_config = ConfigDict(validate_assignment=True)

    profile_name: str = Field(..., description="A unique name/ID for this profile (e.g., 'Bruce-Engineer').")  # noqa: E501

    # --- Sub-models ---
    personal_info: PersonalInfo
    links: ProfessionalLinks
    education: list[Education] = Field(default_factory=list)
    work_experience: list[WorkExperience] = Field(default_factory=list)
    references: list[Reference] = Field(default_factory=list)
    legal_info: LegalInfo = Field(default_factory=LegalInfo)
    career_summary: str = Field(
        ...,  # The `...` ellipsis here explicitly means "this field is required"
        min_length=1,
        description="A summary of the user's career.  Longer summaries (at least 50 characters) produce better AI-powered answers, but a short summary is accepted for worst-case users."
    )

    eeo_info: EEOInfo = Field(default_factory=EEOInfo)
    accessibility_preferences: AccessibilityPreferences = Field(default_factory=AccessibilityPreferences)  # noqa: E501
    answer_preferences: AnswerPreferences = Field(default_factory=AnswerPreferences)

    search_preferences: JobSearchPreferences
    application_preferences: ApplicationPreferences = Field(default_factory=ApplicationPreferences)  # noqa: E501

    #Configurations for the bot's behavior
    app_config: ApplicationConfig = Field(default_factory=ApplicationConfig)

    # --- Map the JSON key 'politeness_settings' to this field ---
    politeness: PolitenessConfig = Field(default_factory=PolitenessConfig, alias="politeness_settings")  # noqa: E501

    # --- Custom answer templates (pre-authored answers checked before GPT4All) ---
    custom_answer_templates: list[CustomAnswerTemplate] = Field(
        default_factory=list,
        description=(
            "Pre-authored answers for common custom questions. "
            "AA checks these before invoking GPT4All. "
            "See docs/user_guide/profile_guide.md for examples."
        ),
    )

    def to_json(self) -> str:
        """Serializes(V2) the profile to a JSON string.

        Returns:
            str: The JSON representation of the profile, indented for readability.
        """
        return self.model_dump_json(indent=2, by_alias=True)

    def get_checkpoint_path(self) -> Path:
        """Returns the directory used to store checkpoint files for this profile.

        Each profile gets its own subdirectory under CHECKPOINTS_DIR so that
        concurrent or sequential sessions with different profiles don't
        overwrite each other's recovery state.

        Returns:
            Path: e.g. <dev_data>/checkpoints/Bruce-Engineer
        """
        from auto_apply.domain.config import CHECKPOINTS_DIR  # noqa: PLC0415

        return CHECKPOINTS_DIR / self.profile_name

    @property
    def full_name(self) -> str:
        """A derived property for the user's full name.

        Returns:
            str: A string value of the users First MiddleInitial. Last name.
        """
        first = self.personal_info.first_name.capitalize()
        last = self.personal_info.last_name.capitalize()

        if self.personal_info.middle_name:
            return (
                f"{first} "
                f"{self.personal_info.middle_name[0].upper()}. "
                f"{last}"
            )
        return f"{first} {last}"

    @property
    def signature(self) -> str:
        """A derived property to get a simple signature string.

        Returns:
            str: A string value of the users First and Last name for use in e-signatures.
        """  # noqa: E501
        return f"{self.personal_info.first_name} {self.personal_info.last_name}"

    @property
    def initials(self) -> str:
        """A derived property to get the users' initial characters.

        Returns:
            str: A string value of the users' initial characters for their first
                then last name
        """
        return f"{self.personal_info.first_name[0].upper()}{self.personal_info.last_name[0].upper()}"  # noqa: E501

    @property
    def settings(self) -> dict:
        """Returns a flat dict of user-configurable settings for config merging.

        The CapabilitiesRegistry's three-tier config merger reads this to
        layer user preferences on top of runtime defaults. This property
        extracts relevant values from app_config and politeness into the
        flat key-value namespace that _merge_config() expects.

        This is a read-only computed property on data already validated
        by Pydantic — it introduces no new file I/O or security surface.

        Returns:
            Dict[str, Any]: Flat settings dict. Keys match the config
                namespace used by _RUNTIME_DEFAULTS in capabilities_registry.py.
        """
        result: dict[str, Any] = {}

        # ── App config settings ───────────────────────────────────────
        if self.app_config:
            ac = self.app_config
            if ac.preferred_browser and ac.preferred_browser != "any":
                result["preferred_browser"] = ac.preferred_browser
            result["headless_mode"] = ac.headless_mode
            result["daily_application_limit"] = ac.daily_application_limit
            if ac.max_applications_per_session is not None:
                result["max_applications_per_session"] = ac.max_applications_per_session
            result["enable_behavior_humanization"] = ac.enable_behavior_humanization
            result["auto_optimize_performance"] = ac.auto_optimize_performance
            # Emitted only when set: None means "inherit runtime_defaults",
            # and a flat None key would shadow the YAML value. _merge_config
            # folds these flat inputs into the nested motion section.
            if ac.motion_profile:
                result["motion_profile"] = ac.motion_profile
            if ac.motion_overrides:
                result["motion_overrides"] = dict(ac.motion_overrides)
            # Emitted only when set: None means "inherit the YAML default",
            # and a flat None key would shadow it. The registry folds this
            # into the nested discovery section.
            if ac.search_platforms is not None:
                result["search_platforms"] = list(ac.search_platforms)

        # ── Accessibility settings ────────────────────────────────────
        # Emitted only when the person set them: None means "inherit the
        # YAML default". The registry folds these flat inputs into the
        # nested accessibility section.
        ap = self.accessibility_preferences
        if ap is not None:
            for key in ("time_limits", "answer_in_aa", "focus_asked_field",
                        "screen_reader_mode", "reduced_motion", "font_scale"):
                value = getattr(ap, key, None)
                if value is not None:
                    result[f"accessibility_{key}"] = value
            if ap.prefers_high_contrast:
                result["accessibility_high_contrast"] = True
            if ap.prefers_audio_captchas:
                result["accessibility_audio_challenge_hint"] = True

        # ── Answer review settings (ADR-026) ──────────────────────────
        # Emitted only when set; the registry folds answers_<key> into the
        # nested applications section.
        anp = self.answer_preferences
        if anp is not None:
            for key in ("trust", "review_timing", "drafts_enabled"):
                value = getattr(anp, key, None)
                if value is not None:
                    result[f"answers_{key}"] = value

        # ── Politeness settings ───────────────────────────────────────
        if self.politeness:
            pol = self.politeness
            result["respect_robots_txt"] = pol.respect_robots_txt
            if hasattr(pol, "default_delay") and pol.default_delay is not None:
                result["min_action_delay_ms"] = int(round(pol.default_delay * 1000))

        return result
