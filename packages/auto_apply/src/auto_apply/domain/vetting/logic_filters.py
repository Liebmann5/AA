"""Provides deterministic, logic-based filters for job vetting and pre-screening.

This module implements lightweight filters that rely solely on Python's standard
library string manipulation, token-boundary matching, and fuzzy matching so
every profile blocklist (`blocked_companies`, `blocked_locations`,
`blocked_job_titles`) runs deterministically on any hardware with zero SpaCy
dependency.
"""

from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from typing import Any

from auto_apply.domain.models.job import Job
from auto_apply.domain.vetting.base_filter import BaseVettingFilter
from auto_apply.domain.vetting.title_targets import names_role, target_titles

logger = logging.getLogger(__name__)


def _matches_blocked_phrase(candidate: str | None, blocked_entry: str) -> bool:
    """Return True when `blocked_entry` matches `candidate` along word/token boundaries."""
    if not candidate or not blocked_entry:
        return False
    cand = " ".join(candidate.lower().split())
    needle = " ".join(blocked_entry.lower().split())
    if not cand or not needle:
        return False
    if cand == needle:
        return True
    pattern = r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])"
    return re.search(pattern, cand) is not None


def match_profile_blocklist(
    profile: Any,
    job: Job,
    *,
    fields: tuple[str, ...] = (
        "blocked_companies",
        "blocked_locations",
        "blocked_job_titles",
    ),
    emit_log: bool = True,
) -> tuple[str, str] | None:
    """Check `job` against the profile's deterministic blocklists without SpaCy.

    Returns `(field_name, matched_value)` on the first match and logs the pinned
    INFO line when `emit_log` is True; returns `None` when allowed.
    """
    prefs = getattr(profile, "search_preferences", None)
    if prefs is None:
        return None

    field_targets: dict[str, str | None] = {
        "blocked_companies": (
            None
            if (getattr(job, "company", None) or "").strip().lower() == "unknown"
            else getattr(job, "company", None)
        ),
        "blocked_locations": getattr(job, "location", None),
        "blocked_job_titles": getattr(job, "title", None),
    }

    for field_name in fields:
        entries = getattr(prefs, field_name, None) or []
        candidate = field_targets.get(field_name)
        for raw_entry in entries:
            entry_str = str(raw_entry).strip()
            if not entry_str:
                continue
            # If the user explicitly blocked the literal string "unknown", honour it.
            target = (
                getattr(job, "company", None)
                if field_name == "blocked_companies" and entry_str.lower() == "unknown"
                else candidate
            )
            if _matches_blocked_phrase(target, entry_str):
                if emit_log:
                    logger.info(
                        "Blocked by profile blocklist | field=%s match=%s",
                        field_name,
                        entry_str,
                    )
                return field_name, entry_str
    return None


class TitleLogicFilter(BaseVettingFilter):
    """Filters jobs based on blocked titles, negative seniority keywords, and title similarity."""

    def filter(self, job: Job) -> tuple[bool, str]:
        blocked = match_profile_blocklist(
            self.profile, job, fields=("blocked_job_titles",)
        )
        if blocked is not None:
            return False, f"Blocked Job Title: '{blocked[1]}'"

        title = (job.title or "").lower()

        # 1. Negative Keyword Check (The "Hard Block")
        experience_level = (
            self.profile.search_preferences.experience_level or []
        ).copy()

        blacklist: list[str] = []
        if any("entry" in lvl.lower() for lvl in experience_level):
            blacklist = [
                "senior",
                "lead",
                "principal",
                "staff",
                "manager",
                "head of",
                "director",
            ]

        for bad_word in blacklist:
            if f" {bad_word} " in f" {title} ":
                return False, f"Negative Keyword Detected: '{bad_word}'"

        # 2. Fuzzy Matching (The "Soft Check")
        desired_titles = [t.lower() for t in target_titles(self.profile, job)]

        best_score = 0.0
        for desired in desired_titles:
            score = SequenceMatcher(None, desired, title).ratio()
            if names_role(title, desired):
                score = 1.0
            best_score = max(best_score, score)

        if best_score < 0.4:
            return False, f"Low Relevance Score ({best_score:.2f})"

        return True, "Title Match"


class CompanyBlacklistFilter(BaseVettingFilter):
    """Filters jobs from blocked companies and non-compete employers."""

    def filter(self, job: Job) -> tuple[bool, str]:
        blocked = match_profile_blocklist(
            self.profile, job, fields=("blocked_companies",)
        )
        if blocked is not None:
            return False, f"Company Blocked: {blocked[1]}"

        blacklist = [c.lower() for c in self.profile.legal_info.non_compete_agreements]
        if (job.company or "").lower() in blacklist:
            return False, f"Company Blacklisted (Non-Compete): {job.company}"

        return True, "Company Allowed"


class LocationLogicFilter(BaseVettingFilter):
    """Filters jobs based on blocked locations and preferred location matching."""

    def filter(self, job: Job) -> tuple[bool, str]:
        blocked = match_profile_blocklist(
            self.profile, job, fields=("blocked_locations",)
        )
        if blocked is not None:
            return False, f"Location Blocked: {blocked[1]}"

        preferred = self.profile.search_preferences.preferred_locations
        if not preferred:
            return True, "No Location Preference Set"

        if not job.location:
            return True, "Unknown Location (Allowed for Review)"

        job_loc = job.location.lower()

        if "remote" in job_loc and any("remote" in p.lower() for p in preferred):
            return True, "Remote Match"

        for pref in preferred:
            if pref.lower() in job_loc:
                return True, f"Location Match: {pref}"

        return False, f"Location Mismatch: {job.location}"
