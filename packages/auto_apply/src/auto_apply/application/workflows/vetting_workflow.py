"""Vetting Workflow — judges each discovered job against the user's profile.

What this engine does:
    For each job that Discovery enqueues, fetch its description, parse it with
    SpaCy, run the ordered filter chain, compute a weighted fit score, optionally
    invoke GPT4All for borderline jobs, persist the outcome, and enqueue approved
    jobs as APPLY WorkUnits.

9-step sequence:
    1. _fetch_job_description           — navigate to job URL via perception port;
                                          record where it landed (metadata["landed_url"]);
                                          confirm an opaque route's landing (ArrivalCheck);
                                          learn the posting's off-host apply target
                                          into metadata["apply_url"] (item 12B)
    2. _parse_with_spacy                — extract skills, experience, metadata via TextMatcher
    3. _observe_job_posting             — JobPostingObservation with the REAL description
                                          ("" when the fetch fell back to the job title)
    4. _run_filter_chain                — short-circuit on first filter failure (cheapest first)
    5. _compute_fit_score               — weighted sum over partial filter scores
    6. _invoke_gpt4all_borderline_reasoning — YES/NO LLM nudge for borderline scores
    7. _record_vetting_outcome          — persist status, fit_score, rejection_reason
    8. _enqueue_apply_task              — push APPLY WorkUnit (priority ∝ fit score)
    9. _emit_vetting_telemetry          — anonymized signal to research_collector

Inputs:
    profile      — UserProfile (desired titles, skills, experience level)
    filters      — ordered list[BaseVettingFilter] (cheapest first; ThrottlingFilter goes first)
    job_repo     — JobRepositoryPort (persistence)
    task_queue   — WorkQueuePort (receives APPLY WorkUnits)
    event_bus    — EventBus
    text_matcher — TextMatcher (NLP entity extraction)

Outputs:
    Returns bool — True iff job passed all filters and APPLY task enqueued.
    Publishes: JOB_VETTED_PASS, JOB_VETTED_FAIL.

Filter pipeline order (cheapest → most expensive):
    ThrottlingFilter      (0.10) — DB lookup; blocks known-bad companies early
    SpatialLocationFilter (0.15) — coordinate math; blocks commute violations
    LogicFilters          (0.15) — string logic; blocks title/blacklist mismatches
    ExperienceFilter      (0.15) — metadata lookup; blocks seniority mismatch
    HardSkillsFilter      (0.20) — set intersection; blocks skill gap
    RoleAlignmentFilter   (0.25) — SpaCy similarity; most expensive, highest weight

How to extend:
    To add a new filter: subclass BaseVettingFilter (domain/vetting/base_filter.py)
    and add it to the ordered filter list in infrastructure/composition_root.py.
    Add its weight to VettingWorkflow.DEFAULT_WEIGHTS (values must sum to ~1.0).
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from auto_apply.domain.events import Event
from auto_apply.domain.models.job import Job
from auto_apply.domain.models.task_priority import TaskPriority
from auto_apply.domain.models.parsed_job_description import ParsedJobDescription
from auto_apply.domain.models.profile import UserProfile
from auto_apply.domain.models.session_plan import SessionExecutionMode
from auto_apply.domain.models.work_unit import TaskType, WorkUnit
from auto_apply.domain.types import JobStatus
from auto_apply.application.services.page_copier import NullPageCopier
from auto_apply.domain.models.page_copy import PostingFacts
from auto_apply.domain.ports.page_copy_port import PageCopierPort
from auto_apply.domain.ports.structured_posting_port import StructuredPostingPort
from auto_apply.domain.ports.research_port import (
    NullResearchObserver,
    ResearchObserverPort,
)
from auto_apply.domain.services.posting_context import posting_observation
from auto_apply.domain.services.apply_target import find_apply_controls
from auto_apply.domain.services.route_arrival import (
    judge_arrival,
    page_resource_urls,
    url_host,
)

logger = logging.getLogger(__name__)

_SENIORITY_KEYWORDS = [
    "junior", "entry", "associate", "mid", "senior", "lead", "staff",
    "principal", "director",
]
_EMPLOYMENT_PATTERNS = [
    "full-time", "full time", "part-time", "part time",
    "contract", "freelance", "internship",
]
_REMOTE_POSITIVE = ["remote", "work from home", "wfh", "fully remote"]
_REMOTE_NEGATIVE = ["on-site only", "in-office required", "no remote", "onsite only"]

#: How long an opaque route (a search engine's ``/goto`` link) may take to
#: leave the engine's own host after the browser opened it. A server
#: redirect is done when ``navigate`` returns; this covers a script hop.
ARRIVAL_WAIT_SECONDS = 8.0
_ARRIVAL_POLL_SECONDS = 0.25


@dataclass(frozen=True)
class FetchedDescription:
    """The result of fetching a job's description page, WITH its provenance.

    ``text`` is whatever the fetch produced: real page text on success, the
    job TITLE on every failure path. ``from_page`` records which of the two
    it is. The two travel in one frozen value because a bare ``str`` return —
    or a flag a caller may ignore — is how a title came to be recorded as a
    description: an empty string is visibly absent, but a title-shaped
    description looks like data and gets counted as data.

    ``for_research()`` is the single place where the fallback becomes an
    honest empty string: the observation path cannot receive title-shaped
    text without writing that choice out explicitly.

    ``page_copy_id`` is the fingerprint of the cleaned page copy kept for
    this fetch (item 6), or None — always None unless the text came from the
    page and the person turned page copies on.
    """

    text: str
    from_page: bool
    page_copy_id: str | None = None
    #: Why the landing of an opaque route is not the posting it claimed to
    #: be (``domain.services.route_arrival.judge_arrival``); "" otherwise.
    arrival_problem: str = ""

    def for_research(self) -> str:
        """The text safe to record as a job description: "" unless it came from the page."""
        return self.text if self.from_page else ""


class VettingWorkflow:
    """Orchestrates the full Vetting pipeline for a single job."""

    DEFAULT_WEIGHTS: dict[str, float] = {
        "ThrottlingFilter":      0.10,
        "SpatialLocationFilter": 0.15,
        "LogicFilters":          0.15,
        "ExperienceFilter":      0.15,
        "HardSkillsFilter":      0.20,
        "RoleAlignmentFilter":   0.25,
    }

    def __init__(
        self,
        profile: UserProfile,
        filters: list,
        job_repo,
        task_queue,
        event_bus,
        text_matcher,
        text_generation_port=None,
        perception_port=None,
        research_collector=None,
        config: dict | None = None,
        borderline_band: tuple[float, float] | None = None,
        weights: dict[str, float] | None = None,
        research_observer: ResearchObserverPort | None = None,
        page_copier: PageCopierPort | None = None,
        host_pacer=None,
        ats_registry=None,
        posting_reader: StructuredPostingPort | None = None,
        policy_guard: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize with all dependencies injected.

        Args:
            profile: The active user profile.
            filters: Ordered list of vetting filters (cheapest first).
            job_repo: JobRepositoryPort — persistence for vetting outcomes.
            task_queue: WorkQueuePort — receives APPLY WorkUnits.
            event_bus: EventBus — receives vetting events.
            text_matcher: TextMatcher — NLP entity extraction and similarity.
            text_generation_port: TextGenerationPort | None — GPT4All or None.
            perception_port: PerceptionPort | None — for fetching job descriptions.
            research_collector: ResearchCollector | None — anonymized telemetry (deprecated).
            config: Effective config dict from registry.
            borderline_band: Fit scores in this range trigger GPT4All reasoning.
            weights: Per-filter weight overrides. Defaults to DEFAULT_WEIGHTS.
            research_observer: ResearchObserverPort — research data collector (optional).
            page_copier: PageCopierPort — keeps a cleaned copy of each job page
                read, when the person turned page copies on. Defaults to
                NullPageCopier (nothing read, nothing kept).
            host_pacer: HostPacer | None — spaces page loads per host.
            ats_registry: ATSRegistry | None — confirms where an opaque
                route landed (``route_arrival.judge_arrival``). Without it
                an opaque hit is rejected, never vetted on trust.
            posting_reader: StructuredPostingPort | None — reads the facts the
                landed posting declares about itself (schema.org JobPosting)
                before any filter judges the job. None keeps the card's
                title, company and location.
            sleep, clock: injected for tests of the arrival wait.
        """
        self._profile = profile
        self._filters = filters
        self._job_repo = job_repo
        self._task_queue = task_queue
        self._event_bus = event_bus
        self._text_matcher = text_matcher
        self._text_generation_port = text_generation_port
        self._perception_port = perception_port
        self._research_collector = research_collector  # kept for backward compat, unused
        self._config = config or {}
        vet_cfg = (
            self._config.get("vetting")
            if isinstance(self._config, dict)
            else None
        )
        if borderline_band is not None:
            self._borderline_band = borderline_band
        elif (
            isinstance(vet_cfg, dict)
            and isinstance(vet_cfg.get("borderline_band"), (list, tuple))
            and len(vet_cfg["borderline_band"]) == 2
        ):
            self._borderline_band = (
                float(vet_cfg["borderline_band"][0]),
                float(vet_cfg["borderline_band"][1]),
            )
        else:
            self._borderline_band = (0.45, 0.65)

        if weights is not None:
            self._weights = weights
        elif isinstance(vet_cfg, dict) and isinstance(vet_cfg.get("filter_weights"), dict) and vet_cfg["filter_weights"]:
            self._weights = {
                str(k): float(v) for k, v in vet_cfg["filter_weights"].items()
            }
        else:
            self._weights = dict(self.DEFAULT_WEIGHTS)
        self._research_observer = research_observer or NullResearchObserver()
        self._page_copier: PageCopierPort = page_copier or NullPageCopier()
        self._host_pacer = host_pacer
        self._ats_registry = ats_registry
        self._posting_reader = posting_reader
        self._policy_guard = policy_guard
        # The landed page's HTML, cached between the reads that need it.
        self._html_cache: str | None = None
        self._sleep = sleep
        self._clock = clock

    def _cfg(self, key: str, default: Any) -> Any:
        """Read a dot-path config key from self._config with a default fallback."""
        parts = key.split(".")
        node = self._config
        for part in parts:
            if not isinstance(node, dict):
                return default
            node = node.get(part, default)
            if node is default:
                return default
        return node

    def _fetch_job_description(self, job: Job) -> FetchedDescription:
        """Navigate to the job URL and extract page text.

        Args:
            job: The Job to fetch.

        Returns:
            A FetchedDescription. ``from_page`` is True only when the
            perception port returned non-empty page text. On every failure
            path — no perception port, a navigation/extraction error, or an
            empty page — ``text`` is the job title and ``from_page`` is
            False, so a caller can never mistake the fallback for a real
            description.
        """
        from auto_apply.domain.options.models import PolicyViolationError  # noqa: PLC0415

        if self._policy_guard is not None:
            try:
                self._policy_guard.check_navigation_url(job.url)
            except PolicyViolationError as exc:
                return FetchedDescription(
                    text="",
                    from_page=False,
                    arrival_problem=f"policy_domain_blocked: {exc}",
                )

        if self._perception_port is None:
            return FetchedDescription(text=job.title or "", from_page=False)

        if self._host_pacer is not None:
            try:
                self._host_pacer.wait_for_url(job.url)
            except Exception as exc:
                logger.debug(
                    "VettingWorkflow: host pacing failed (non-fatal) | %s", exc
                )

        try:
            self._html_cache = None
            self._perception_port.navigate(job.url)
            problem = self._confirm_arrival(job)
            if problem:
                logger.info(
                    "VettingWorkflow: %s | route=%s landed=%s",
                    problem,
                    job.url,
                    job.metadata.get("landed_url", "") if hasattr(job, "metadata") else "",
                )
                return FetchedDescription(
                    text=job.title or "", from_page=False, arrival_problem=problem
                )
            text = self._perception_port.get_page_text() or ""
            self._html_cache = None
        except PolicyViolationError as exc:
            logger.info(
                "VettingWorkflow: skipping posting blocked by domain policy | job=%s reason=%s",
                job.url,
                exc,
            )
            return FetchedDescription(
                text="",
                from_page=False,
                arrival_problem=f"policy_domain_blocked: {exc}",
            )
        except Exception as exc:
            logger.warning(
                "VettingWorkflow: failed to fetch description | job=%s error=%s",
                job.url, exc,
            )
            return FetchedDescription(text=job.title or "", from_page=False)

        if text:
            return FetchedDescription(
                text=text, from_page=True, page_copy_id=self._keep_page_copy(job)
            )
        return FetchedDescription(text=job.title or "", from_page=False)

    @staticmethod
    def _opaque_target(job: Job) -> str:
        """The target platform of a hit kept on its SHOWN destination, else "".

        Discovery stamps ``shown_destination`` only on opaque routes (the
        link hides where it goes) and ``target_platform`` on site searches.
        Only such hits need their landing confirmed: a direct link was
        already matched against the platform's posting patterns.
        """
        metadata = getattr(job, "metadata", None)
        if not isinstance(metadata, dict):
            return ""
        if not str(metadata.get("shown_destination") or "").strip():
            return ""
        return str(metadata.get("target_platform") or "").strip()

    def _adopt_posting_facts(self, job: Job) -> None:
        """Replace the results card's title, company and location with what
        the posting itself declares.

        A results card is second-hand: an engine truncates and decorates the
        title ("Job Application for Senior Software Engineer, Backend ...")
        and never names the employer (live run 2026-11-08: all nine jobs
        "@ Unknown"). The posting's own structured data is first-hand. The
        card's values are kept in ``metadata["card_title"]`` and friends, so
        the record shows both and which one the filters judged. Fields the
        posting does not state are left as they were. Never raises.
        """
        if self._posting_reader is None or not hasattr(job, "metadata"):
            return
        page_url = str(job.metadata.get("landed_url") or "") or job.url
        try:
            facts = self._posting_reader.read(self._page_html(), page_url)
        except Exception as exc:  # noqa: BLE001
            logger.debug("VettingWorkflow: posting facts unreadable: %s", exc)
            return
        if facts is None:
            return
        changed = []
        for field_name, stated in (
            ("title", facts.title),
            ("company", facts.company),
            ("location", facts.location),
        ):
            value = (stated or "").strip()
            current = getattr(job, field_name, None) or ""
            if value and value != current:
                job.metadata.setdefault(f"card_{field_name}", current)
                setattr(job, field_name, value)
                changed.append(field_name)
        job.metadata["structured_posting"] = {
            "source": facts.source,
            "identifier": facts.identifier,
            "date_posted": facts.date_posted,
            "valid_through": facts.valid_through,
            "remote": facts.remote,
        }
        if changed:
            logger.info(
                "VettingWorkflow: the posting states its own %s | title=%r company=%r",
                ", ".join(changed), job.title, job.company,
            )

    def _page_html(self) -> str:
        """The landed page's HTML, cached: once for the arrival check, once
        more after the page text is read (the posting's facts and the apply
        target share that read)."""
        if self._html_cache is not None:
            return self._html_cache
        try:
            html = self._perception_port.get_page_html()
        except Exception:  # noqa: BLE001 - no page: no evidence
            html = ""
        self._html_cache = html if isinstance(html, str) else ""
        return self._html_cache

    def _current_url(self) -> str:
        try:
            url = self._perception_port.get_current_url()
        except Exception:  # noqa: BLE001 - an unknown landing is handled by the caller
            return ""
        return url if isinstance(url, str) else ""

    def _confirm_arrival(self, job: Job) -> str:
        """Record where the navigation landed; check an opaque route's landing.

        Every job gets ``metadata["landed_url"]`` (the page actually read).
        A hit kept on its shown destination is confirmed against the
        platform it was searched on; on success its real address is kept as
        ``metadata["resolved_url"]`` (the application stage starts there)
        and ``metadata["ats"]`` is set. Returns the rejection reason, or ""
        when there is nothing to reject.
        """
        target = self._opaque_target(job)
        landed = self._current_url()
        if target:
            # A script hop can still be leaving the route's host: wait,
            # bounded, for the address to change.
            route_host = url_host(job.url)
            deadline = self._clock() + ARRIVAL_WAIT_SECONDS
            while route_host and url_host(landed) == route_host and self._clock() < deadline:
                self._sleep(_ARRIVAL_POLL_SECONDS)
                landed = self._current_url()
        if landed and hasattr(job, "metadata"):
            job.metadata["landed_url"] = landed
        if landed and self._policy_guard is not None:
            from auto_apply.domain.options.models import PolicyViolationError  # noqa: PLC0415

            try:
                self._policy_guard.check_navigation_url(landed)
            except PolicyViolationError:
                if self._perception_port is not None:
                    try:
                        self._perception_port.navigate("about:blank")
                    except Exception:
                        pass
                raise
        if not target:
            return ""
        verdict = judge_arrival(
            job.url,
            landed,
            target,
            self._ats_registry,
            page_resources=lambda: page_resource_urls(self._page_html(), landed),
        )
        problem = verdict.problem
        if not problem:
            job.metadata["resolved_url"] = landed
            job.metadata["ats"] = target
            if verdict.embedded:
                # The platform's posting, shown on the employer's own site
                # (Greenhouse's embedded board). Recorded, never hidden: the
                # application form is the platform's frame on that page.
                job.metadata["embedded_posting"] = verdict.embedded
                logger.info(
                    "VettingWorkflow: ArrivalCheck: %s posting embedded on the "
                    "employer's site (%s) | landed=%s",
                    target, verdict.embedded, landed,
                )
        return problem

    def _keep_page_copy(self, job: Job) -> str | None:
        """Keep a cleaned copy of the job page just read, if allowed (item 6).

        Only reached when the page gave real text, so a copy and a research
        row always describe the same page. The copier never raises; the
        guard here is for a copier that breaks that promise.
        """
        perception = self._perception_port
        if perception is None:
            return None
        try:
            return self._page_copier.copy(
                "job_posting",
                job.url,
                perception.get_page_html,
                PostingFacts(
                    job_title=job.title or "",
                    location=job.location,
                    platform=getattr(job, "source", None),
                ),
            )
        except Exception as exc:  # noqa: BLE001 — a copy must never fail vetting
            logger.warning(
                "VettingWorkflow: page copy failed (non-fatal) | url=%s error=%s",
                job.url, exc,
            )
            return None

    def _learn_apply_target(self, job: Job) -> None:
        """Record the posting's off-host apply target, if it carries one.

        Vetting is already on the posting — learning the target here means
        the application stage can navigate straight to it and skip reloading
        the most bot-guarded page in the flow. The parse is the same pure
        function the application stage follows (domain/services/apply_target.py),
        so the target learned and the target followed cannot be two answers.
        This is the first writer of the reserved ``metadata["apply_url"]`` key.
        Only off-host targets are recorded: an on-host target tells the
        application stage nothing it will not see for itself.
        """
        if self._perception_port is None or not hasattr(job, "metadata"):
            return
        html = self._page_html()
        if not html:
            return
        # Relative hrefs belong to the page actually loaded, which is not
        # job.url when a route or a redirect moved the browser.
        page_url = str(job.metadata.get("landed_url") or "") or job.url
        try:
            controls = find_apply_controls(url=page_url, html=html)
        except Exception as exc:
            logger.debug(
                "VettingWorkflow: apply-target parse failed (non-fatal) | "
                "url=%s error=%s",
                job.url,
                exc,
            )
            return
        for control in controls:
            if control.href and control.off_host:
                job.metadata["apply_url"] = control.href
                logger.debug(
                    "VettingWorkflow: apply target learned | url=%s target=%s",
                    job.url,
                    control.href,
                )
                return

    def _parse_with_spacy(self, job: Job, description: str) -> ParsedJobDescription:
        """Run NLP extraction on the job description and store results in metadata.

        Args:
            job: The Job being vetted (metadata mutated in place).
            description: Full job description text.

        Returns:
            ParsedJobDescription with all extracted fields.
        """
        entities: dict = {}
        try:
            entities = self._text_matcher.extract_entities(description)
        except Exception as exc:
            logger.warning("VettingWorkflow._parse_with_spacy extract failed: %s", exc)

        year_strings: list[str] = entities.get("experience_years", [])
        years_ints: list[int] = []
        for ys in year_strings:
            cleaned = re.sub(r"\D", "", str(ys))
            if cleaned.isdigit():
                years_ints.append(int(cleaned))

        experience_years_min: int | None = years_ints[0] if years_ints else None
        experience_years_max: int | None = years_ints[1] if len(years_ints) > 1 else None

        title_lower = (job.title or "").lower()
        desc_lower = description.lower()
        seniority_signal: str | None = None
        for kw in _SENIORITY_KEYWORDS:
            if kw in title_lower or kw in desc_lower:
                seniority_signal = kw
                break

        employment_type: str | None = None
        for et in _EMPLOYMENT_PATTERNS:
            if et in desc_lower:
                employment_type = et.replace(" ", "-")
                break

        is_remote: bool | None = None
        if any(p in desc_lower for p in _REMOTE_POSITIVE):
            is_remote = True
        elif any(p in desc_lower for p in _REMOTE_NEGATIVE):
            is_remote = False

        parsed = ParsedJobDescription(
            required_skills=entities.get("skills", []),
            experience_years_min=experience_years_min,
            experience_years_max=experience_years_max,
            locations=entities.get("locations", []),
            organizations=entities.get("organizations", []),
            employment_type=employment_type,
            seniority_signal=seniority_signal,
            is_remote=is_remote,
        )

        if hasattr(job, "metadata"):
            job.metadata["parsed"] = parsed.model_dump()

        return parsed

    def _observe_job_posting(self, job: Job, fetch: FetchedDescription) -> None:
        """Emit the single job-posting research observation for this job.

        Emitted here — not in Discovery — because vetting is the first stage
        that has the description, and BEFORE the filter chain so a rejected
        job is still observed with the text its rejection was based on.

        Honesty rules, non-negotiable:
            * ``job_description`` is the fetched page text, or "" when the
              fetch fell back to the job title (see FetchedDescription).
            * ``posting_hash`` stays None (constraint C1): with a title
              fallback possible, a content hash could collapse distinct
              postings into one identity and fabricate repetition findings.
              Real posting identity is item 4's.
            * salary fields come from extract_salary() over the fetched
              description (annualised USD; None when nothing is found),
              with the as-stated span in salary_source_text.

        Failure containment: a research observation must never fail a vetting
        run — but it must not fail silently either; silence is how this
        class's observer sat wired-in and unread. Logged at WARNING with the
        job URL because that is the level a default-configured run actually
        surfaces, and because the NullResearchObserver default cannot raise —
        a WARNING here means a REAL observer is broken.
        """
        try:
            # Built by the one shared builder, so a replay of this page's
            # copy (item 7) observes it exactly as this run did.
            self._research_observer.observe_job_posting(
                posting_observation(
                    job_title=job.title,
                    job_description=fetch.for_research(),
                    company_name=job.company,
                    location=job.location,
                    platform=getattr(job, "source", None),
                    url=job.url,
                    seen_on=date.today(),
                    page_copy_id=fetch.page_copy_id,
                )
            )
        except Exception as exc:
            logger.warning(
                "VettingWorkflow: job-posting observation failed (non-fatal) | url=%s error=%s",
                job.url, exc,
            )

    def _run_filter_chain(
        self, job: Job
    ) -> tuple[bool, str, dict[str, float]]:
        """Run filters in order, short-circuiting on first failure.

        Args:
            job: The Job being evaluated.

        Returns:
            (passed, reason, partial_scores) where partial_scores maps
            filter class name → 1.0 (pass) or 0.0 (fail).
        """
        partial_scores: dict[str, float] = {}

        for filt in self._filters:
            filter_name = type(filt).__name__
            try:
                passed, reason = filt.check(job)
            except Exception as exc:
                logger.warning(
                    "VettingWorkflow: filter %s raised unexpectedly: %s",
                    filter_name, exc,
                )
                passed, reason = False, f"filter_exception:{exc}"

            if passed:
                partial_scores[filter_name] = 1.0
            else:
                partial_scores[filter_name] = 0.0
                logger.info(
                    "Vetting FAIL | job=%s company=%s filter=%s reason=%s",
                    job.title, job.company, filter_name, reason,
                )
                return False, f"{filter_name}: {reason}", partial_scores

        return True, "all_filters_passed", partial_scores

    def _compute_fit_score(self, partial_scores: dict[str, float]) -> float:
        """Compute weighted fit score from filter pass/fail scores.

        Args:
            partial_scores: Dict mapping filter name → 0.0 or 1.0.

        Returns:
            Float in [0.0, 1.0].
        """
        if not partial_scores:
            return 0.0

        total = sum(
            self._weights.get(name, 0.0) * score
            for name, score in partial_scores.items()
        )
        return max(0.0, min(1.0, total))

    def _invoke_gpt4all_borderline_reasoning(
        self, job: Job, fit_score: float
    ) -> tuple[float, str]:
        """Invoke GPT4All for a YES/NO judgment on borderline-score jobs.

        Args:
            job: The Job being evaluated.
            fit_score: Current fit score.

        Returns:
            (adjusted_score, note) where note explains what happened.
        """
        if self._text_generation_port is None:
            return fit_score, "gpt4all_unavailable"

        low, high = self._borderline_band
        if not (low <= fit_score <= high):
            return fit_score, "not_in_borderline_band"

        parsed: dict = job.metadata.get("parsed", {}) if hasattr(job, "metadata") else {}
        parsed_skills = parsed.get("required_skills", [])
        prefs = getattr(self._profile, "search_preferences", None)
        career_summary = getattr(self._profile, "career_summary", "not provided") or "not provided"

        prompt = (
            f"Job title: {job.title}\n"
            f"Company: {job.company}\n"
            f"Required skills: {', '.join(parsed_skills) if parsed_skills else 'not listed'}\n"
            f"User background: {career_summary}\n\n"
            "Based only on the above, is this job a good mutual fit for this candidate?\n"
            "Answer with exactly one word: YES or NO."
        )

        try:
            response = self._text_generation_port.generate(prompt, max_tokens=10)
        except Exception as exc:
            logger.warning("VettingWorkflow: GPT4All call failed: %s", exc)
            return fit_score, "gpt4all_exception"

        if response is None:
            return fit_score, "gpt4all_returned_none"

        response_upper = response.upper()
        if "YES" in response_upper:
            adjusted = min(1.0, high + 0.01)
            return adjusted, "gpt4all:YES"
        if "NO" in response_upper:
            adjusted = max(0.0, low - 0.01)
            return adjusted, "gpt4all:NO"

        return fit_score, f"gpt4all_unparseable:{response[:20]!r}"

    def _record_vetting_outcome(
        self, job: Job, passed: bool, reason: str, fit_score: float
    ) -> None:
        """Persist the vetting decision and publish the appropriate event.

        Args:
            job: The vetted Job (mutated in place).
            passed: Whether the job passed all filters.
            reason: Human-readable reason string.
            fit_score: Computed fit score.
        """
        if hasattr(job, "fit_score"):
            job.fit_score = fit_score
        if hasattr(job, "rejection_reason"):
            job.rejection_reason = reason if not passed else None
        if hasattr(job, "status"):
            job.status = JobStatus.VETTED if passed else JobStatus.REJECTED
        if hasattr(job, "is_vetted"):
            job.is_vetted = True

        try:
            if hasattr(self._job_repo, "add_job"):
                self._job_repo.add_job(job)
            elif hasattr(self._job_repo, "save"):
                self._job_repo.save(job)
        except Exception as exc:
            logger.warning("VettingWorkflow: job_repo persistence failed: %s", exc)

        event = Event.JOB_VETTED_PASS if passed else Event.JOB_VETTED_FAIL
        payload = {
            "job_title": job.title,
            "company": job.company,
            "fit_score": fit_score,
            "reason": reason,
        }
        try:
            self._event_bus.publish(event, payload)
        except Exception as exc:
            logger.warning("VettingWorkflow: event publish failed: %s", exc)

    def _enqueue_apply_task(self, job: Job) -> None:
        """Enqueue an APPLY WorkUnit, prioritized by fit score.

        Higher fit score → lower priority value → processed first.

        Args:
            job: The approved Job to enqueue.
        """
        fit = getattr(job, "fit_score", 0.0) or 0.0
        priority = TaskPriority.apply_for_fit(fit)
        try:
            self._task_queue.queue_task(
                WorkUnit(
                    priority=priority,
                    task_type=TaskType.APPLY,
                    payload=job,
                    source=getattr(job, "source", "vetting") or "vetting",
                    context_data={},
                )
            )
        except Exception as exc:
            logger.warning("VettingWorkflow: failed to enqueue APPLY task: %s", exc)

    def _emit_vetting_telemetry(
        self, job: Job, partial_scores: dict[str, float], reason: str
    ) -> None:
        """Emit anonymized vetting telemetry to the research collector.

        No job URLs, no company names, no user data — only aggregate counts.

        Args:
            job: The vetted job (used only for fit_score).
            partial_scores: Per-filter scores.
            reason: Rejection/pass reason.
        """
        if self._research_collector is None:
            return

        try:
            self._research_collector.record_signal(
                Event.JOB_VETTED_FAIL if reason != "all_filters_passed" else Event.JOB_VETTED_PASS,
                {
                    "partial_scores": partial_scores,
                    "fit_score": getattr(job, "fit_score", 0.0),
                    "rejection_filter": reason.split(":")[0] if ":" in reason else reason,
                    "gpt4all_invoked": self._text_generation_port is not None,
                },
            )
        except Exception as exc:
            logger.debug("VettingWorkflow: telemetry signal failed: %s", exc)

    def run(
        self,
        job: Job,
        execution_mode: SessionExecutionMode | None = None,
    ) -> bool:
        """Vet a single job against the user's profile.

        Executes the 9-step vetting pipeline in order, short-circuiting on first
        filter failure. Enqueues an APPLY WorkUnit for approved jobs ONLY if
        the execution mode includes application.

        Args:
            job: The Job to evaluate. Must have job.url set.
            execution_mode: Optional override for the session's execution mode.
                Defaults to FULL_PIPELINE if not provided.

        Returns:
            True if the job passed all filters and (if applicable) an APPLY
            WorkUnit was enqueued. False if the job was rejected at any filter.
        """
        mode = execution_mode if execution_mode is not None else SessionExecutionMode.FULL_PIPELINE
        logger.debug(
            "VettingWorkflow.run() | job=%s company=%s mode=%s",
            job.title, job.company, mode.value,
        )

        fetch = self._fetch_job_description(job)
        if fetch.arrival_problem:
            # The page read is not the posting the results page claimed:
            # nothing on it may be parsed, observed or applied to.
            self._record_vetting_outcome(job, False, fetch.arrival_problem, 0.0)
            self._emit_vetting_telemetry(job, {}, fetch.arrival_problem)
            logger.info(
                "VettingWorkflow: REJECT | job=%s reason=%s",
                job.title, fetch.arrival_problem,
            )
            return False
        if fetch.from_page:
            self._adopt_posting_facts(job)
        self._parse_with_spacy(job, fetch.text)
        if fetch.from_page:
            self._learn_apply_target(job)

        # Observed after the fetch+parse and BEFORE the filter chain, so a
        # rejected job is still observed with the text its rejection was
        # based on. Jobs in DISCOVER_ONLY sessions never reach vetting and
        # emit no observation; that gap is a separate item's, by design.
        self._observe_job_posting(job, fetch)

        passed, reason, partial_scores = self._run_filter_chain(job)
        fit_score = self._compute_fit_score(partial_scores)
        fit_score, gpt4all_note = self._invoke_gpt4all_borderline_reasoning(job, fit_score)

        self._record_vetting_outcome(job, passed, reason, fit_score)
        self._emit_vetting_telemetry(job, partial_scores, reason)

        if passed:
            if mode.includes_application:
                self._enqueue_apply_task(job)
                logger.info(
                    "VettingWorkflow: PASS | job=%s fit_score=%.2f gpt4all=%s",
                    job.title, fit_score, gpt4all_note,
                )
            else:
                logger.info(
                    "VettingWorkflow: PASS (apply skipped by mode=%s) | job=%s fit_score=%.2f",
                    mode.value, job.title, fit_score,
                )

        return passed