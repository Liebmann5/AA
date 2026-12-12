"""Provides rate-limiting logic based on company history and daily quotas.

This module implements a hierarchical decision engine to determine whether the
user has room left in their local-calendar-day and per-company application
quotas, and whether a company is currently inside a cooldown period.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone, tzinfo

from auto_apply.domain.models.job import Job
from auto_apply.domain.models.profile import UserProfile
from auto_apply.domain.ports.repository_port import JobRepositoryPort

logger = logging.getLogger(__name__)


def local_midnight_utc(
    *,
    clock: Callable[[], datetime] | None = None,
    local_zone: tzinfo | None = None,
) -> datetime:
    """Return 00:00:00 of the current local calendar day, converted to UTC.

    Built from the local calendar date ``(year, month, day)`` plus the local
    zone's own offset rules at ``00:00:00`` on that date — never by reusing the
    current instant's UTC offset — so spring-forward and fall-back daylight-saving
    change days compute exact local midnight.

    Args:
        clock: Injectable clock returning the current instant (naive assumed UTC,
            or timezone-aware). Defaults to ``datetime.now(timezone.utc)``.
        local_zone: Injectable PEP 495 ``tzinfo`` defining local wall-clock rules.
            When ``None``, queries the host OS C runtime's local timezone rules
            at ``00:00:00`` on the current local calendar date.
    """
    now_raw = clock() if clock is not None else datetime.now(timezone.utc)
    now_utc = (
        now_raw.replace(tzinfo=timezone.utc)
        if now_raw.tzinfo is None
        else now_raw.astimezone(timezone.utc)
    )
    if local_zone is not None:
        local_date = now_utc.astimezone(local_zone).date()
        midnight_local = datetime(
            local_date.year,
            local_date.month,
            local_date.day,
            0,
            0,
            0,
            fold=0,
            tzinfo=local_zone,
        )
        return midnight_local.astimezone(timezone.utc)

    local_date = now_utc.astimezone().date()
    return datetime(
        local_date.year,
        local_date.month,
        local_date.day,
        0,
        0,
        0,
    ).astimezone(timezone.utc)


class ThrottlingFilter:
    """Gatekeeper that enforces application limits and cooldown periods.

    Enforcement order:

    0.  Daily quota (user-global). Runs first because it does not depend on
        the job's company, and therefore also gates jobs whose company is
        unknown. The window starts at ``00:00:00`` in the user's local timezone
        converted to UTC (``local_midnight_utc``), while ``applied_at`` is
        persisted in UTC. Setting ``daily_application_limit = 0`` means zero
        applications allowed (never unlimited).
    1.  Per-company application cap.
    2.  Per-company cooldown, resolved by the hierarchy:
        company mandate -> user preference -> system default.

    Naming note: the daily-limit attribute is deliberately named
    ``_daily_limit`` because ``test_daily_limit_is_read_after_being_computed``
    (tests/domain/test_application_caps.py) asserts by AST that this exact
    attribute name is read.
    """

    def __init__(
        self,
        profile: UserProfile,
        job_repo: JobRepositoryPort,
        *,
        cooldown_days_default: int,
        daily_application_limit: int,
        max_applications_per_company: int,
        clock: Callable[[], datetime] | None = None,
        local_zone: tzinfo | None = None,
    ) -> None:
        """Initialize the filter with injected effective limits and optional clock/zone."""
        self._profile = profile
        self._job_repo = job_repo
        self._cooldown_days_default = cooldown_days_default
        self._daily_limit = daily_application_limit
        self._max_applications_per_company = max_applications_per_company
        self._clock = clock
        self._local_zone = local_zone

    def filter(self, job: Job) -> tuple[bool, str]:
        """Evaluate whether a new application is allowed right now."""
        boundary_utc = local_midnight_utc(
            clock=self._clock,
            local_zone=self._local_zone,
        )
        applied_today = self._job_repo.count_applications_since(boundary_utc)
        if applied_today >= self._daily_limit:
            boundary_iso = boundary_utc.isoformat()
            logger.info(
                "Daily application limit reached | applied_today=%d daily_application_limit=%d local_midnight_utc=%s",
                applied_today,
                self._daily_limit,
                boundary_iso,
            )
            return False, (
                f"Daily application limit reached "
                f"({applied_today}/{self._daily_limit} since local midnight {boundary_iso})"
            )

        company_name = job.company
        if not company_name or company_name.lower() == "unknown":
            return True, "Unknown Company (Pass Open)"

        app_count = self._job_repo.count_applications_for_company(company_name)
        if app_count >= self._max_applications_per_company:
            return False, (
                f"Max applications ({self._max_applications_per_company}) "
                f"reached for {company_name}"
            )

        last_applied_date = self._job_repo.get_last_applied_date(company_name)
        if not last_applied_date:
            return True, "No previous history"

        cooldown_days = self._calculate_cooldown_authority(company_name)
        now_utc = (
            self._clock().astimezone(timezone.utc)
            if self._clock is not None
            else datetime.now(timezone.utc)
        )
        days_since = (now_utc - last_applied_date).days

        if days_since < cooldown_days:
            remaining = cooldown_days - days_since
            return False, f"Cooldown Active ({remaining} days remaining)"

        return True, "Cooldown Expired"

    def _calculate_cooldown_authority(self, company_name: str) -> int:
        """Determine the authoritative cooldown period for a company."""
        company_mandate = self._job_repo.get_company_mandate_cooldown(company_name)
        if company_mandate:
            return int(company_mandate)

        preferences = getattr(self._profile, "application_preferences", None)
        user_pref = getattr(preferences, "cooldown_days", None)
        if user_pref is not None:
            return int(user_pref)

        return self._cooldown_days_default

    def _today_local_midnight_utc(self) -> datetime:
        """Return today's local midnight converted to UTC."""
        return local_midnight_utc(
            clock=self._clock,
            local_zone=self._local_zone,
        )

    def check(self, job: Job) -> tuple[bool, str]:
        """Preferred API alias for filter() — called by VettingWorkflow."""
        return self.filter(job)
