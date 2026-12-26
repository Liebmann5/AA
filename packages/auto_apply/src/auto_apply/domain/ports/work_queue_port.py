"""Abstract contract for the agent's persistent priority task queue.

The AgentOrchestrator enqueues and dequeues WorkUnits exclusively through
this port. The concrete implementation (DatabaseManager) lives in
adapters/secondary/persistence/ and is wired up by
infrastructure/composition_root.py.
"""

from abc import ABC, abstractmethod
from typing import Any

from auto_apply.domain.models.job import Job
from auto_apply.domain.models.work_unit import WorkUnit


class WorkQueuePort(ABC):
    """Port interface for the orchestrator's priority-ordered task queue."""

    @abstractmethod
    def queue_task(self, task: WorkUnit) -> None:
        """Persists a WorkUnit and makes it available for dispatch.

        Args:
            task: The WorkUnit to enqueue.
        """

    @abstractmethod
    def get_next_task(self) -> WorkUnit | None:
        """Returns the highest-priority pending WorkUnit, or None if empty.

        Returns:
            The next WorkUnit to process, or None when the queue is empty.
        """

    @abstractmethod
    def mark_task_complete(self, task_id: str, *, skipped: bool = False) -> None:
        """Marks a WorkUnit as completed or skipped.

        Args:
            task_id: The unique identifier of the WorkUnit to mark.
            skipped: If True, the task was intentionally skipped rather
                than successfully processed.
        """

    @abstractmethod
    def recover_interrupted_tasks(self) -> int:
        """Re-queues tasks that were in-progress when a prior session crashed.

        Called once at orchestrator startup to ensure work is never lost
        due to an unclean shutdown.

        Returns:
            The number of tasks recovered. SessionController reports this
            count at startup; the implementation has always returned it.
        """

    @abstractmethod
    def discard_stale_reactive_tasks(self) -> int:
        """Marks browser-context-bound reactive tasks as SKIPPED.

        Called once at startup, before any task is dispatched. Reactive tasks
        (e.g. HANDLE_CAPTCHA) reference live page state — a challenge iframe,
        a tab, the page the driver was on — that provably does not survive a
        process restart. Restoring them would block the session on a phantom;
        discarding them here is the evidence-preserving alternative. Each
        discarded row keeps an error_message explaining why.

        Returns:
            The number of tasks discarded.
        """

    @abstractmethod
    def get_queue_stats(self) -> dict:
        """Returns a summary of work queue status counts.

        Returns:
            Dict with keys: pending, in_progress, completed, failed, skipped.
        """

    @abstractmethod
    def reschedule_for_retry(
        self,
        task_id: str,
        error_message: str,
        backoff_base_seconds: float = 30.0,
        *,
        max_retries: int | None = None,
    ) -> bool:
        """Marks a failed task for retry with exponential backoff.

        Returns True if rescheduled, False if the retry budget is exhausted.
        ``max_retries`` counts retries (reschedules), not total attempts.
        """

    @abstractmethod
    def mark_task_failed(
        self, task_id: str, error_msg: str = "", permanent: bool = False
    ) -> None:
        """Marks a task failed; permanent=True when retries are exhausted."""

    @abstractmethod
    def record_application_permanently(
        self, job_url: str, company: str, outcome: str, session_id: str,
        job_key: str | None = None, attempt_id: str | None = None,
    ) -> None:
        """Persists an application to the permanent cross-session log. A
        blocking row is never weakened (see DatabaseManager)."""

    # ── The day-one research record (Phase 0, P0-6). Optional: a store that
    # keeps none ignores the calls. Never given a value or page text.
    def log_field_review(
        self, *, session_id: str, attempt_id: str, question_key: str, field_kind: str,
        ats_family: str, form_language: str, trust_level: str, decision: str,
        source: str, confidence_bucket: int, step_index: int,
    ) -> None:
        """One answer decision (see DatabaseManager.log_field_review)."""

    def log_outcome_channel(self, *, attempt_id: str, channel: str,
                            first_firing_ms: int) -> None:
        """One outcome channel's first firing after a submit click."""

    def log_validation_event(self, *, attempt_id: str, question_key: str,
                             page_index: int, message_present: bool) -> None:
        """One validation flag the page showed."""

    def log_outcome_watch(self, *, session_id: str, attempt_id: str, journal_id: str,
                          window_ms: int, window_source: str, end_ms: int, stop_reason: str,
                          posterior_pct: int, verdict: str, first_positive_ms: int | None,
                          person_label: str, evidence_version: str) -> None:
        """One watched submit (see DatabaseManager.log_outcome_watch)."""

    def outcome_arrivals(self) -> list[int]:
        """Arrival times of submits known to have gone through; [] when the
        store keeps none (the window then stays at its fallback)."""
        return []

    def record_attempt_outcome(
        self, job_url: str, job_key: str, outcome: str, attempt_id: str
    ) -> None:
        """Settle one submission attempt's outcome durably (the submission
        journal's writer). Raises on failure."""
        self.record_application_permanently(
            job_url=job_url, company="", outcome=outcome, session_id="journal",
            job_key=job_key or None, attempt_id=attempt_id or None,
        )

    @abstractmethod
    def has_applied_previously(self, job_url: str, job_key: str | None = None) -> bool:
        """True if this URL or job key has a blocking outcome in any prior session."""

    @abstractmethod
    def record_job_discovery(self, job_obj: Any, session_id: str | None = None) -> bool:
        """Persists a newly discovered job to the job-history log, idempotently.

        Returns True when a new row was created, False when the URL was
        already known. Implemented by DatabaseManager; called by
        DiscoveryWorkflow before the execution-mode branch so discovery
        results survive DISCOVER_ONLY sessions.
        """

    @abstractmethod
    def get_jobs_for_session(self, session_id: str, status: str | None = None) -> list[Job]:
        """Returns every job recorded for one session, newest first.

        The read side of discovery persistence: a run's finds are reachable
        even when the session never vets or applies (DISCOVER_ONLY) and even
        if the process dies before the session report is written.

        Args:
            session_id: The session whose discovery history to read.
            status: Optional status filter (e.g. "DISCOVERED" for found-but-
                not-applied jobs). None returns every status for the session.
        """
