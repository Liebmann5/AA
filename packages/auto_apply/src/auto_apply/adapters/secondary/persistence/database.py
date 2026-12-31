"""Provides a robust, transactional interface for SQLite storage.

This module implements the Repository pattern for the application's core data.
Every connection comes from ``durable_sqlite``, which puts the database in the
mode its medium needs (Phase 0): WAL on a fixed disk; a DELETE journal with
``synchronous=EXTRA`` on a removable one or one AA cannot identify — the
"Flash Drive" portability requirement.

Orchestrator Integration Contract:
    The AgentOrchestrator calls these methods on DatabaseManager:
        - queue_task(task: WorkUnit)              -> enqueue work
        - get_next_task() -> Optional[WorkUnit]   -> dequeue highest priority
        - mark_task_complete(task_id, skipped)     -> mark done or skipped
        - mark_task_failed(task_id, error, permanent) -> mark failed with retry info
        - reschedule_for_retry(task_id, error)     -> exponential backoff retry
        - has_applied_previously(job_url) -> bool  -> cross-session dedup check
        - record_application_permanently(...)       -> persist application to log
        - discard_stale_reactive_tasks() -> int     -> drop ghost reactive tasks at startup

    All methods are thread-safe via the connection-per-call model (SQLite
    handles its own locking with WAL mode).

Schema:
    work_queue:   Priority queue for WorkUnits with status tracking.
    job_history:  Cross-session deduplication and application history.
    applied_jobs: Permanent application log — never cleared between sessions.
    company_history: Company-specific metadata (cooldown periods, mandates).
"""

import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import auto_apply.domain.config as _domain_config
from auto_apply.domain.models.application_evidence import (
    BLOCKING_HISTORY_STATUSES,
    BLOCKING_OUTCOMES,
)
from auto_apply.domain.models.job import Job
from auto_apply.domain.models.work_unit import TaskType, WorkUnit
from auto_apply.domain.ports.work_queue_port import WorkQueuePort
from auto_apply.adapters.secondary.persistence.durable_sqlite import connect as durable_connect

if TYPE_CHECKING:
    from auto_apply.domain.config import DB_PATH
    from auto_apply.domain.models.capability_profile import ResolvedCapabilityProfile

logger = logging.getLogger(__name__)


def _current_db_path() -> Path:
    override = globals().get("DB_PATH")
    if isinstance(override, Path):
        return override
    return _domain_config.DB_PATH


def __getattr__(name: str) -> Any:
    if name == "DB_PATH":
        return _current_db_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# Maximum retry attempts for failed tasks before permanent failure.
MAX_RETRY_ATTEMPTS: int = 3

# Task types whose payloads reference live browser page state (a challenge
# iframe, a tab, the page the driver was sitting on). The driver is closed in
# teardown, so such tasks cannot survive a process restart — restoring them
# would block the session on a phantom. URL-addressable tasks (APPLY, VET,
# RESOLVE_JOB_URL) re-navigate fine and are deliberately excluded.
REACTIVE_TASK_TYPES: tuple[str, ...] = (TaskType.HANDLE_CAPTCHA.value,)


def _row_metadata(raw: Any) -> dict:
    """Parse a stored metadata_json value. Absent or corrupt reads as {}."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class DatabaseManager(WorkQueuePort):
    """Singleton manager for SQLite database interactions.

    Uses a singleton pattern to ensure exactly one schema initialization
    per process. Each method opens its own connection (connection-per-call)
    which is safe and efficient with WAL mode enabled.

    The singleton is thread-safe: the class-level lock protects instance
    creation, and SQLite WAL mode handles concurrent read/write access
    across threads.
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        """Ensures only one database connection manager exists per process."""
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        """Initializes the database connection and schema."""
        if self._initialized:
            return

        self.db_path = _current_db_path()
        self._capability_profile: "ResolvedCapabilityProfile | None" = None
        self._init_schema()
        self._initialized = True
        logger.info("DatabaseManager initialized | path=%s", self.db_path)

    def set_capability_profile(
        self, profile: "ResolvedCapabilityProfile"
    ) -> None:
        """Store the session capability profile for queue-task validation.

        Called once by the composition root after the driver cascade completes.
        When set, queue_task() will reject tasks whose TaskType requires
        capabilities that are not available in this session (e.g. APPLY task
        when no browser driver was acquired).

        Args:
            profile: The frozen ResolvedCapabilityProfile for this session.
        """
        self._capability_profile = profile
        logger.debug(
            "DatabaseManager: capability profile set | mode=%s",
            profile.mode_name,
        )

    @contextmanager
    def get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Yields a managed SQLite connection with automatic commit/rollback.

        Yields:
            An active database connection with Row factory enabled.

        Raises:
            sqlite3.Error: If a database error occurs (after rollback).
        """
        conn = durable_connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception as exc:
            conn.rollback()
            logger.error("Database transaction failed | error=%s", exc)
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        """Creates tables, indices, and dynamically sets journal mode."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        with self.get_connection() as conn:
            # Journal mode and synchronous are set per connection by
            # durable_sqlite, for the medium this database is on (Phase 0).

            # 1. Work Queue — the orchestrator's priority queue.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS work_queue (
                    id            TEXT PRIMARY KEY,
                    priority      INTEGER NOT NULL,
                    task_type     TEXT NOT NULL,
                    payload       TEXT NOT NULL,
                    source        TEXT,
                    status        TEXT DEFAULT 'PENDING',
                    error_message TEXT,
                    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    context_data  TEXT,
                    retry_count   INTEGER DEFAULT 0,
                    retry_after   TEXT DEFAULT NULL
                )
            """)

            # ── Migration: add retry columns if upgrading from older schema ──
            try:
                conn.execute("SELECT retry_count FROM work_queue LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE work_queue ADD COLUMN retry_count INTEGER DEFAULT 0")
                logger.info("DatabaseManager: added retry_count column to work_queue")

            try:
                conn.execute("SELECT retry_after FROM work_queue LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE work_queue ADD COLUMN retry_after TEXT DEFAULT NULL")
                logger.info("DatabaseManager: added retry_after column to work_queue")

            # 2. Job History — cross-session deduplication and throttling.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS job_history (
                    url_hash   TEXT PRIMARY KEY,
                    url        TEXT NOT NULL,
                    company    TEXT,
                    title      TEXT,
                    status     TEXT,
                    applied_at TIMESTAMP,
                    session_id TEXT
                )
            """)

            # ── Migration: add metadata_json if upgrading from older schema ──
            try:
                conn.execute("SELECT metadata_json FROM job_history LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute(
                    "ALTER TABLE job_history ADD COLUMN metadata_json TEXT"
                )
                logger.info(
                    "DatabaseManager: added metadata_json column to job_history"
                )

            # 3. Applied Jobs — permanent application log; NEVER cleared.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS applied_jobs (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_url     TEXT    NOT NULL UNIQUE,
                    company     TEXT,
                    outcome     TEXT,
                    session_id  TEXT,
                    job_key     TEXT,
                    attempt_id  TEXT,
                    applied_at  TEXT    NOT NULL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_applied_jobs_url ON applied_jobs(job_url)"
            )

            # ── Migration: add job_key to applied_jobs on pre-P0-2 databases.
            # Order is load-bearing: on a fresh database the CREATE above
            # already carries the column; on an older one the ALTER adds it.
            # The key index comes last so the column exists on both paths.
            try:
                conn.execute("SELECT job_key FROM applied_jobs LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute(
                    "ALTER TABLE applied_jobs ADD COLUMN job_key TEXT"
                )
                logger.info(
                    "DatabaseManager: added job_key column to applied_jobs"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_applied_jobs_key ON applied_jobs(job_key)"
            )

            # ── Migration: attempt_id on applied_jobs (Phase 0, P0-3) ──────
            # After the CREATE above, like job_key: the column names the
            # submission attempt a row settles, for the journal's recovery.
            try:
                conn.execute("SELECT attempt_id FROM applied_jobs LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE applied_jobs ADD COLUMN attempt_id TEXT")
                logger.info("DatabaseManager: added attempt_id column to applied_jobs")

            # 3b. The day-one research record (Phase 0, P0-6;
            # AA_ENGINE_MATH.md §12). Local tables in the main database —
            # outside the research database, so nothing here is ever
            # exported without research consent. No answer value, no label
            # and no page text: question keys are stored hashed.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS field_review_log (
                    id                INTEGER PRIMARY KEY AUTOINCREMENT,
                    schema_version    INTEGER NOT NULL,
                    session_id        TEXT,
                    attempt_id        TEXT,
                    question_key_hash TEXT,
                    field_kind        TEXT,
                    ats_family        TEXT,
                    form_language     TEXT,
                    trust_level       TEXT,
                    decision          TEXT,
                    source            TEXT,
                    confidence_bucket INTEGER,
                    step_index        INTEGER,
                    created_at        TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS outcome_channel_log (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    schema_version   INTEGER NOT NULL,
                    attempt_id       TEXT,
                    channel          TEXT,
                    first_firing_ms  INTEGER,
                    created_at       TEXT NOT NULL
                )
            """)
            # One row per watched submit (Phase 1, AA_ENGINE_MATH.md §6): how
            # long AA watched and why it stopped — so an attempt where nothing
            # fired is on record too — the model's verdict, the first positive
            # arrival, and the person's own reading when they gave one.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS outcome_watch_log (
                    id                INTEGER PRIMARY KEY AUTOINCREMENT,
                    schema_version    INTEGER NOT NULL,
                    session_id        TEXT,
                    attempt_id        TEXT,
                    journal_id        TEXT,
                    window_ms         INTEGER,
                    window_source     TEXT,
                    end_ms            INTEGER,
                    stop_reason       TEXT,
                    posterior_pct     INTEGER,
                    verdict           TEXT,
                    first_positive_ms INTEGER,
                    person_label      TEXT,
                    evidence_version  TEXT,
                    created_at        TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS validation_event_log (
                    id                INTEGER PRIMARY KEY AUTOINCREMENT,
                    schema_version    INTEGER NOT NULL,
                    attempt_id        TEXT,
                    question_key_hash TEXT,
                    page_index        INTEGER,
                    message_present   INTEGER,
                    created_at        TEXT NOT NULL
                )
            """)

            # 4. Company History — per-company cooldown periods and mandates.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS company_history (
                    domain        TEXT PRIMARY KEY,
                    company_name  TEXT,
                    cooldown_days INTEGER DEFAULT 0,
                    last_scraped  TIMESTAMP,
                    notes         TEXT
                )
            """)

            # Indices for O(1) priority queue retrieval.
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_status "
                "ON work_queue(status, priority)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_company "
                "ON job_history(company)"
            )

    # =====================================================================
    # WORK QUEUE - WRITE OPERATIONS
    # =====================================================================

    def queue_task(self, task: WorkUnit) -> None:
        """Persists a WorkUnit into the priority queue.

        Validates the payload type against TASK_PAYLOAD_REGISTRY before
        inserting. This is the queue's last line of defense against malformed
        tasks. A ValueError here surfaces at task-creation time rather than
        at task-execution time (where it would be a confusing AttributeError).

        When a capability profile is active, additionally rejects tasks whose
        TaskType requires capabilities not available in this session (e.g.
        APPLY task when no browser driver was acquired).

        Handles serialization of Pydantic models, plain dicts, and
        primitive payloads. Duplicate task IDs are silently replaced
        (upsert behavior) to support re-queuing after retry.

        Args:
            task: The WorkUnit to enqueue.

        Raises:
            ValueError: If the payload type does not match the task type contract,
                or if the task type is not allowed by the capability profile.
        """
        # ── Capability gating ────────────────────────────────────────────────
        if self._capability_profile is not None:
            if not self._capability_profile.can_run_task(task.task_type.value):
                raise ValueError(
                    f"Cannot queue {task.task_type.name} task: "
                    f"current capability profile "
                    f"({self._capability_profile.mode_name}) "
                    f"does not support this task type. "
                    f"Allowed types: {self._capability_profile.allowed_task_types}"
                )

        # ── Payload type validation (TTK contract enforcement) ────────────────
        try:
            from auto_apply.domain.models.task_payloads import validate_work_unit_payload
            validate_work_unit_payload(task.task_type.value, task.payload)
        except ValueError as exc:
            logger.error(
                "PAYLOAD VALIDATION FAILED | task_type=%s error=%s | "
                "Task rejected — this is a programming error, not a runtime error.",
                task.task_type.name, exc,
            )
            raise

        payload_data = task.payload
        if hasattr(payload_data, "model_dump"):
            payload_data = payload_data.model_dump(mode="json")
        elif hasattr(payload_data, "dict"):
            payload_data = payload_data.dict()

        now = datetime.now(timezone.utc).isoformat()

        with self.get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO work_queue
                    (id, priority, task_type, payload, source,
                     status, created_at, updated_at, context_data)
                VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                (
                    task.id,
                    task.priority,
                    task.task_type.value,
                    json.dumps(payload_data, default=str),
                    task.source,
                    task.created_at.isoformat() if task.created_at else now,
                    now,
                    json.dumps(task.context_data),
                ),
            )

    def mark_task_complete(self, task_id: str, skipped: bool = False) -> None:
        """Marks a task as successfully completed or skipped.

        Args:
            task_id: The unique ID of the WorkUnit.
            skipped: If True, the task was skipped (e.g., duplicate) rather
                than executed. Stored as 'SKIPPED' status for telemetry.
        """
        status = "SKIPPED" if skipped else "COMPLETED"
        with self.get_connection() as conn:
            conn.execute(
                "UPDATE work_queue SET status = ?, updated_at = ? WHERE id = ?",
                (status, datetime.now(timezone.utc).isoformat(), task_id),
            )

    def mark_task_failed(
        self,
        task_id: str,
        error_msg: str = "",
        permanent: bool = False,
    ) -> None:
        """Marks a task as failed with optional error details.

        Args:
            task_id: The unique ID of the WorkUnit.
            error_msg: Description of the failure for telemetry/debugging.
            permanent: If True, marks as 'PERMANENTLY_FAILED' (retry budget
                exhausted). If False, marks as 'FAILED' (may be retried).
        """
        status = "PERMANENTLY_FAILED" if permanent else "FAILED"
        with self.get_connection() as conn:
            conn.execute(
                """
                UPDATE work_queue
                SET status = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, error_msg, datetime.now(timezone.utc).isoformat(), task_id),
            )

    # =========================================================================
    # RETRY WITH EXPONENTIAL BACKOFF
    # =========================================================================

    def reschedule_for_retry(
        self,
        task_id: str,
        error_message: str,
        backoff_base_seconds: float = 30.0,
        *,
        max_retries: int | None = None,
    ) -> bool:
        """Mark a failed task for retry with exponential backoff.

        Returns True if rescheduled, False if max retries exceeded
        (permanently failed). Tasks with retry_after in the future are
        skipped by get_next_task().

        Backoff schedule:
            Attempt 1 → wait 30s
            Attempt 2 → wait 60s
            Attempt 3 → wait 120s
            Attempt 4+ → PERMANENTLY_FAILED

        Args:
            task_id: The unique ID of the WorkUnit.
            error_message: Human-readable description of the failure.
            backoff_base_seconds: Base wait time in seconds (doubles each retry).

        Returns:
            True if rescheduled, False if permanently failed.
        """
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT retry_count FROM work_queue WHERE id = ?", (task_id,)
            ).fetchone()

            if row is None:
                logger.warning(
                    "reschedule_for_retry: task %s not found", task_id[:8]
                )
                return False

            retry_limit = (
                MAX_RETRY_ATTEMPTS
                if max_retries is None
                else max(0, int(max_retries))
            )
            retry_count = (row["retry_count"] or 0) + 1

            if retry_count > retry_limit:
                conn.execute(
                    """UPDATE work_queue
                       SET status = 'PERMANENTLY_FAILED',
                           error_message = ?,
                           updated_at = ?
                       WHERE id = ?""",
                    (
                        f"Max retries ({retry_limit}) exceeded. "
                        f"Last error: {error_message[:200]}",
                        datetime.now(timezone.utc).isoformat(),
                        task_id,
                    ),
                )
                logger.warning(
                    "Task permanently failed after %d attempts | id=%s",
                    retry_count - 1, task_id[:8],
                )
                return False

            backoff_seconds = backoff_base_seconds * (2 ** (retry_count - 1))
            retry_after = datetime.now(timezone.utc) + timedelta(
                seconds=backoff_seconds
            )

            conn.execute(
                """UPDATE work_queue
                   SET status = 'PENDING',
                       retry_count = ?,
                       retry_after = ?,
                       error_message = ?,
                       updated_at = ?
                   WHERE id = ?""",
                (
                    retry_count,
                    retry_after.isoformat(),
                    error_message[:200],
                    datetime.now(timezone.utc).isoformat(),
                    task_id,
                ),
            )
            logger.info(
                "Task rescheduled for retry %d/%d | wait=%.0fs | id=%s",
                retry_count,
                retry_limit,
                backoff_seconds,
                task_id[:8],
            )
            return True

    # =========================================================================
    # WORK QUEUE — READ OPERATIONS
    # =========================================================================

    def get_next_task(self) -> WorkUnit | None:
        """Retrieves and atomically locks the highest-priority pending task.

        Uses an atomic UPDATE...RETURNING (SQLite 3.35+) to claim the task
        in a single database operation, eliminating the TOCTOU race between
        SELECT and UPDATE in multi-threaded or multi-process scenarios.

        The task's status is updated to 'IN_PROGRESS' within the same
        transaction, preventing double-processing.

        Respects retry_after — tasks whose retry_after timestamp is in the
        future are skipped until the backoff elapses.

        Returns:
            The next WorkUnit to process, or None if the queue is empty.
        """
        now_iso = datetime.now(timezone.utc).isoformat()

        with self.get_connection() as conn:
            # Atomic claim: UPDATE ... RETURNING locks the row in one step.
            # Falls back gracefully to SELECT+UPDATE if SQLite < 3.35.
            try:
                cursor = conn.execute(
                    """
                    UPDATE work_queue
                    SET status = 'IN_PROGRESS', updated_at = ?
                    WHERE id = (
                        SELECT id FROM work_queue
                        WHERE status = 'PENDING'
                          AND (retry_after IS NULL OR retry_after <= ?)
                        ORDER BY priority ASC, created_at ASC
                        LIMIT 1
                    )
                    RETURNING id, priority, task_type, payload, source, context_data
                    """,
                    (now_iso, now_iso),
                )
                row = cursor.fetchone()
            except sqlite3.OperationalError:
                # SQLite < 3.35 — fall back to SELECT + UPDATE
                cursor = conn.execute(
                    """
                    SELECT id, priority, task_type, payload, source, context_data
                    FROM work_queue
                    WHERE status = 'PENDING'
                      AND (retry_after IS NULL OR retry_after <= ?)
                    ORDER BY priority ASC, created_at ASC
                    LIMIT 1
                    """,
                    (now_iso,),
                )
                row = cursor.fetchone()

                if row:
                    conn.execute(
                        "UPDATE work_queue SET status = 'IN_PROGRESS', updated_at = ? WHERE id = ?",
                        (now_iso, row["id"]),
                    )

            if not row:
                return None

            payload_data = json.loads(row["payload"])
            task_type = TaskType(row["task_type"])

            if task_type in (TaskType.VET, TaskType.APPLY, TaskType.HANDLE_CAPTCHA) and isinstance(payload_data, dict):
                # If the dictionary has job attributes, convert it back into a Job model
                if "url" in payload_data and "title" in payload_data:
                    payload_data = Job(**payload_data)

            # ── Validate recovered payload ────────────────────────────────────
            try:
                from auto_apply.domain.models.task_payloads import validate_work_unit_payload
                validate_work_unit_payload(task_type.value, payload_data)
            except ValueError as exc:
                logger.error(
                    "Skipping corrupt WorkUnit from DB | id=%s error=%s",
                    row["id"], exc,
                )
                conn.execute(
                    "UPDATE work_queue SET status = 'PERMANENTLY_FAILED', error_message = ? WHERE id = ?",
                    (str(exc)[:500], row["id"]),
                )
                return None

            return WorkUnit(
                id=row["id"],
                priority=row["priority"],
                task_type=task_type,
                payload=payload_data,
                source=row["source"],
                context_data=json.loads(row["context_data"]) if row["context_data"] else {},
            )

    def get_queue_stats(self) -> dict:
        """Returns a summary of work queue status counts.

        Returns:
            Dict with keys: pending, in_progress, completed, failed, skipped.
        """
        with self.get_connection() as conn:
            cursor = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM work_queue GROUP BY status"
            )
            stats = {row["status"].lower(): row["cnt"] for row in cursor.fetchall()}
        return {
            "pending": stats.get("pending", 0),
            "in_progress": stats.get("in_progress", 0),
            "completed": stats.get("completed", 0),
            "failed": stats.get("failed", 0),
            "skipped": stats.get("skipped", 0),
            "permanently_failed": stats.get("permanently_failed", 0),
        }

    def get_pending_count(self) -> int:
        """Returns the number of tasks still waiting to be processed."""
        with self.get_connection() as conn:
            cursor = conn.execute(
                "SELECT COUNT(*) FROM work_queue WHERE status = 'PENDING'"
            )
            return cursor.fetchone()[0]

    # =========================================================================
    # CROSS-SESSION DUPLICATE APPLICATION PREVENTION
    # =========================================================================

    def has_applied_previously(
        self, job_url: str, job_key: str | None = None
    ) -> bool:
        """Whether any past session recorded a blocking outcome for this job.

        Blocking outcomes are the ones AA cannot rule out as received by the
        site — SUBMITTED, PROBABLY_SUBMITTED, AMBIGUOUS, UNKNOWN (the single
        vocabulary in domain/models/application_evidence.py). Both stores are
        consulted: applied_jobs by URL or job key, job_history by URL, because
        rows written before the job key existed live in both. Failures raise;
        the callers decide, and they fail closed.

        Args:
            job_url: The job posting URL to check.
            job_key: The derived posting identity, when the caller computed it.

        Returns:
            True if a blocking outcome is on record for this URL or key.
        """
        blocking = tuple(sorted(BLOCKING_OUTCOMES))
        blocking_history = tuple(sorted(BLOCKING_HISTORY_STATUSES))
        with self.get_connection() as conn:
            row = conn.execute(
                f"""SELECT id FROM applied_jobs
                    WHERE (job_url = ? OR (? IS NOT NULL AND job_key = ?))
                      AND outcome IN ({",".join("?" for _ in blocking)})
                    LIMIT 1""",
                (job_url, job_key, job_key, *blocking),
            ).fetchone()
            if row is not None:
                return True
            row = conn.execute(
                f"""SELECT 1 FROM job_history
                    WHERE url = ? AND status IN ({",".join("?" for _ in blocking_history)})
                    LIMIT 1""",
                (job_url, *blocking_history),
            ).fetchone()
            return row is not None

    def record_application_permanently(
        self,
        job_url: str,
        company: str,
        outcome: str,
        session_id: str,
        job_key: str | None = None,
        attempt_id: str | None = None,
    ) -> None:
        """Persist an application to the permanent applied_jobs log.

        This table is the cross-session deduplication record. It is NEVER
        cleared between sessions (unlike work_queue). One row per job URL.

        **A blocking row is never weakened** (Phase 0, P0-3). When the row for
        this URL already holds a blocking outcome (one AA cannot rule out as
        received — ``BLOCKING_OUTCOMES``), it is replaced only by a stronger
        claim of receipt (UNKNOWN or AMBIGUOUS by PROBABLY_SUBMITTED or
        SUBMITTED; PROBABLY_SUBMITTED by SUBMITTED) or rewritten with the same
        outcome. Anything else leaves it as it is: a later failure can never
        clear an earlier "may have been sent". Writing the same attempt twice
        is idempotent — startup recovery relies on that.

        Args:
            job_url: The job posting URL that was applied to.
            company: Company name for reporting.
            outcome: The ApplicationEvidence outcome string.
            session_id: Current session identifier.
            job_key: The derived posting identity, when known.
            attempt_id: The submission attempt this outcome settles, when the
                run reached a control that may send the application.
        """
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT outcome, attempt_id, job_key FROM applied_jobs WHERE job_url = ?",
                (job_url,),
            ).fetchone()
            if row is not None and not _may_replace(str(row["outcome"] or ""), outcome):
                logger.info(
                    "Applied jobs log kept a blocking outcome | url=%.60s kept=%s "
                    "offered=%s", job_url, row["outcome"], outcome,
                )
                return
            if row is not None:
                # A later write of the same attempt without its ids (the
                # orchestrator's log after the workflow settled it) keeps them.
                attempt_id = attempt_id or row["attempt_id"]
                job_key = job_key or row["job_key"]
            conn.execute(
                """INSERT OR REPLACE INTO applied_jobs
                   (job_url, company, outcome, session_id, job_key, attempt_id,
                    applied_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_url,
                    company,
                    outcome,
                    session_id,
                    job_key,
                    attempt_id,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        logger.debug(
            "Applied jobs log updated | url=%.60s outcome=%s", job_url, outcome,
        )

    # ── The day-one research record (Phase 0, P0-6) ─────────────────────
    def log_field_review(
        self, *, session_id: str, attempt_id: str, question_key: str, field_kind: str,
        ats_family: str, form_language: str, trust_level: str, decision: str,
        source: str, confidence_bucket: int, step_index: int,
    ) -> None:
        """One answer decision: §5's label when approved/edited. No value."""
        with self.get_connection() as conn:
            conn.execute(
                """INSERT INTO field_review_log
                   (schema_version, session_id, attempt_id, question_key_hash, field_kind,
                    ats_family, form_language, trust_level, decision, source,
                    confidence_bucket, step_index, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (DAY_ONE_SCHEMA_VERSION, session_id, attempt_id, _key_hash(question_key),
                 field_kind[:40], ats_family[:80], form_language[:20], trust_level[:20],
                 decision[:20], source[:40], int(confidence_bucket), int(step_index),
                 datetime.now(timezone.utc).isoformat()),
            )

    def log_outcome_channel(self, *, attempt_id: str, channel: str,
                            first_firing_ms: int) -> None:
        """When one outcome channel first fired after a submit click."""
        with self.get_connection() as conn:
            conn.execute(
                """INSERT INTO outcome_channel_log
                   (schema_version, attempt_id, channel, first_firing_ms, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (DAY_ONE_SCHEMA_VERSION, attempt_id, channel[:40], int(first_firing_ms),
                 datetime.now(timezone.utc).isoformat()),
            )

    def log_outcome_watch(self, *, session_id: str, attempt_id: str, journal_id: str,
                          window_ms: int, window_source: str, end_ms: int, stop_reason: str,
                          posterior_pct: int, verdict: str, first_positive_ms: int | None,
                          person_label: str, evidence_version: str) -> None:
        """One watched submit (see the outcome_watch_log table). No page text."""
        with self.get_connection() as conn:
            conn.execute(
                """INSERT INTO outcome_watch_log
                   (schema_version, session_id, attempt_id, journal_id, window_ms,
                    window_source, end_ms, stop_reason, posterior_pct, verdict,
                    first_positive_ms, person_label, evidence_version, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (DAY_ONE_SCHEMA_VERSION, session_id, attempt_id, journal_id[:64],
                 int(window_ms), window_source[:20], int(end_ms), stop_reason[:20],
                 int(posterior_pct), verdict[:30],
                 None if first_positive_ms is None else int(first_positive_ms),
                 person_label[:20], evidence_version[:60],
                 datetime.now(timezone.utc).isoformat()),
            )

    def outcome_arrivals(self) -> list[int]:
        """First-positive arrival times (ms) of watched submits known to have
        gone through: the model said SUBMITTED (two independent signs), or
        the person said it arrived — and the person saying it did not
        arrive always wins. The measured watch window is learned from these
        (``outcome_evidence.watch_window_ms``)."""
        with self.get_connection() as conn:
            rows = conn.execute(
                """SELECT first_positive_ms FROM outcome_watch_log
                   WHERE first_positive_ms IS NOT NULL
                     AND COALESCE(person_label, '') != 'not_arrived'
                     AND (verdict = 'SUBMITTED' OR person_label = 'arrived')"""
            ).fetchall()
        return [int(r[0]) for r in rows]

    def log_validation_event(self, *, attempt_id: str, question_key: str,
                             page_index: int, message_present: bool) -> None:
        """The page flagged a question: a flag, never the message."""
        with self.get_connection() as conn:
            conn.execute(
                """INSERT INTO validation_event_log
                   (schema_version, attempt_id, question_key_hash, page_index,
                    message_present, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (DAY_ONE_SCHEMA_VERSION, attempt_id, _key_hash(question_key),
                 int(page_index), 1 if message_present else 0,
                 datetime.now(timezone.utc).isoformat()),
            )

    def count_applied_since(self, since_iso: str) -> int:
        """Counts successful submissions recorded at or after *since_iso*.

        Reads ``applied_jobs`` — the permanent cross-session application log —
        and uses the same outcome filter as :meth:`has_applied_previously`,
        so "applied" means exactly one thing in both places.

        Args:
            since_iso: Inclusive window start as a UTC ISO-8601 string
                (e.g. ``local_midnight_utc().isoformat()``). ``applied_at``
                values are written as UTC ISO strings, so the comparison is
                lexicographic and exact.

        Returns:
            Count of matching rows; 0 if none.
        """
        with self.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT COUNT(*) FROM applied_jobs
                WHERE applied_at >= ?
                  AND outcome IN ('SUBMITTED', 'PROBABLY_SUBMITTED')
                """,
                (since_iso,),
            )
            row = cursor.fetchone()
            return row[0] if row else 0

    # =========================================================================
    # CRASH RECOVERY
    # =========================================================================

    def recover_interrupted_tasks(self) -> int:
        """Resets tasks stuck in 'IN_PROGRESS' back to 'PENDING'.

        Called at session startup to handle crash recovery. If the app died
        while a task was running, this ensures it gets picked up again.

        Returns:
            The number of tasks recovered.
        """
        with self.get_connection() as conn:
            cursor = conn.execute(
                "UPDATE work_queue SET status = 'PENDING' WHERE status = 'IN_PROGRESS'"
            )
            recovered = cursor.rowcount
            if recovered > 0:
                logger.info("Recovered %d interrupted tasks", recovered)
            return recovered

    def discard_stale_reactive_tasks(self) -> int:
        """Marks browser-context-bound reactive tasks from prior sessions as SKIPPED.

        Reactive tasks (see REACTIVE_TASK_TYPES — currently HANDLE_CAPTCHA)
        are bound to live page state: a challenge iframe, a tab, the page the
        driver was sitting on when the previous process died. The driver is
        closed in teardown, so the referent provably no longer exists, and
        dispatching such a task after a restore would block the session on a
        CAPTCHA that is not on screen. This method marks every PENDING or
        IN_PROGRESS task of a reactive type as SKIPPED, with the reason
        recorded in error_message for postmortem audit.

        Called once at session startup (SessionController._perform_startup_recovery),
        before any task is dispatched, so a live session's reactive tasks —
        created only after startup — are never affected.

        Returns:
            The number of tasks discarded.
        """
        discarded = 0
        reason = "discarded: browser-context-bound task outlived its session"
        now = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as conn:
            for task_type_value in REACTIVE_TASK_TYPES:
                cursor = conn.execute(
                    """
                    UPDATE work_queue
                    SET status = 'SKIPPED',
                        error_message = ?,
                        updated_at = ?
                    WHERE task_type = ?
                      AND status IN ('PENDING', 'IN_PROGRESS')
                    """,
                    (reason, now, task_type_value),
                )
                discarded += cursor.rowcount
        if discarded:
            logger.warning(
                "Discarded %d stale reactive task(s) from a previous session "
                "| types=%s",
                discarded,
                list(REACTIVE_TASK_TYPES),
            )
        return discarded

    # =====================================================================
    # JOB HISTORY OPERATIONS
    # =====================================================================

    def record_job_discovery(self, job_obj: Any, session_id: str | None = None) -> bool:
        """Records a newly discovered job for session history and reporting.

        This table is history, not a reprocessing guard. Skip decisions live
        elsewhere: the in-session DeduplicationManager (fresh per workflow),
        the permanent applied_jobs table (cross-session dedup, successful
        submissions only), and was_applied / the throttling counts, which
        filter on status='APPLIED'. A DISCOVERED row must never be read as a
        reason to skip — the only reader that would (is_job_processed, any
        status) has no callers in the current tree.

        Attribution is first-seen: a URL keeps the session_id of the session
        that recorded it first (url_hash is the primary key; later sightings
        of the same URL are ignored).

        Uses INSERT OR IGNORE so repeat sightings of the same URL are
        idempotent — re-finding a known job is the normal case, not a failure.

        Args:
            job_obj: A Job model object, or any object with url/company/title attrs.
            session_id: Optional session identifier. Populated by
                DiscoveryWorkflow from the SessionPlan; legacy callers may
                omit it (the column stays NULL).

        Returns:
            True if the job was new and recorded. False if it already existed.
        """
        url = getattr(job_obj, "url", str(job_obj))
        company = getattr(job_obj, "company", "Unknown")
        title = getattr(job_obj, "title", "Unknown")
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:32]
        now = datetime.now(timezone.utc).isoformat()
        metadata_json = json.dumps(
            getattr(job_obj, "metadata", None) or {}, default=str, sort_keys=True
        )

        try:
            with self.get_connection() as conn:
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO job_history
                        (url_hash, url, company, title, status, applied_at, session_id, metadata_json)
                    VALUES (?, ?, ?, ?, 'DISCOVERED', ?, ?, ?)
                    """,
                    (url_hash, url, company, title, now, session_id, metadata_json),
                )
                return cursor.rowcount > 0
        except sqlite3.Error as exc:
            logger.error("Failed to record job discovery | error=%s", exc)
            return False

    def record_application(
        self, url: str, session_id: str, status: str = "APPLIED"
    ) -> None:
        """Updates a job history record to reflect an application attempt.

        Args:
            url: The job URL that was applied to.
            session_id: The current session identifier for auditing.
            status: The application outcome (APPLIED, FAILED, etc.).
        """
        now = datetime.now(timezone.utc).isoformat()

        with self.get_connection() as conn:
            conn.execute(
                """
                UPDATE job_history
                SET status = ?, applied_at = ?, session_id = ?
                WHERE url = ?
                """,
                (status, now, session_id, url),
            )

    def is_job_processed(self, url: str) -> bool:
        """Checks if a URL has already been processed or applied to.

        Args:
            url: The job URL to check.

        Returns:
            True if the URL exists in job history.
        """
        with self.get_connection() as conn:
            cursor = conn.execute(
                "SELECT 1 FROM job_history WHERE url = ?", (url,)
            )
            return cursor.fetchone() is not None

    def was_applied(self, url: str) -> bool:
        """Checks if a specific job URL was already applied to.

        More specific than is_job_processed — only matches APPLIED status.

        Args:
            url: The job URL to check.

        Returns:
            True if this URL has been applied to in any session.
        """
        with self.get_connection() as conn:
            cursor = conn.execute(
                "SELECT 1 FROM job_history WHERE url = ? AND status = 'APPLIED'",
                (url,),
            )
            return cursor.fetchone() is not None

    def get_jobs_for_session(self, session_id: str, status: str | None = None) -> list[Job]:
        """Returns every job recorded for one session, newest first.

        The read side of the C1 ruling: discovery persists with session_id
        populated, so a run's finds are reachable even when the session never
        vets or applies (DISCOVER_ONLY) and even if the process dies before
        the session report is written.

        Attribution is first-seen: a URL carries the session_id of the
        session that recorded it first (url_hash is the job_history primary
        key; later sightings of the same URL are ignored by
        record_job_discovery).

        Args:
            session_id: The session whose discovery history to read.
            status: Optional status filter (e.g. "DISCOVERED" for found-but-
                not-applied jobs). None returns every status for the session.

        Returns:
            Job objects rehydrated from job_history, URLs intact.
        """
        jobs: list[Job] = []
        with self.get_connection() as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM job_history WHERE session_id = ? "
                    "ORDER BY applied_at DESC",
                    (session_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM job_history WHERE session_id = ? "
                    "AND status = ? ORDER BY applied_at DESC",
                    (session_id, status),
                ).fetchall()
        for row in rows:
            metadata = _row_metadata(row["metadata_json"])
            jobs.append(Job(
                title=row["title"],
                company=row["company"] or "Unknown",
                url=row["url"],
                source=metadata.get("provider") or "history",
                metadata=metadata,
            ))
        return jobs


#: How strongly an outcome claims the site received the application. A
#: blocking row is only ever replaced by an equal or stronger claim.
_RECEIPT_RANK: dict[str, int] = {
    "SUBMITTED": 3,
    "PROBABLY_SUBMITTED": 2,
    "AMBIGUOUS": 1,
    "UNKNOWN": 1,
}


def _may_replace(existing: str, offered: str) -> bool:
    """May ``offered`` replace the row's ``existing`` outcome?"""
    if existing not in BLOCKING_OUTCOMES:
        return True
    if offered == existing:
        return True
    return _RECEIPT_RANK.get(offered, 0) > _RECEIPT_RANK.get(existing, 0)


#: Version of the day-one record's rows (field_review_log,
#: outcome_channel_log, validation_event_log). Bump on any change of meaning.
DAY_ONE_SCHEMA_VERSION = 1


def _key_hash(question_key: str) -> str:
    """A question key as stored: SHA-256, first 16 hex digits. Keys can hold
    label text, which the day-one record never stores; the hash still joins
    one question's rows across runs. Not an identity of a person, a company
    or a posting."""
    return hashlib.sha256(str(question_key).encode("utf-8")).hexdigest()[:16]
