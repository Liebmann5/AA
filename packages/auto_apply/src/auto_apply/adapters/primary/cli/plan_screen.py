"""The --print-plan surface and CLI policy-request validation helper.

Composition stays in main.py; every print lives here (the consent-screen
precedent), so main.py's pinned print-site count does not move. Offline by
construction: no browser, no network — the preview is computed from the
session plan and the planner only.
"""

from __future__ import annotations

import logging
from pathlib import Path
import sys

from auto_apply.domain.constants import TEMPLATE_PROFILE_NAME
from auto_apply.domain.models.profile import UserProfile
from auto_apply.domain.models.ui_contract import (
    EntryPoint,
    SessionRequest,
    format_search_plan_preview,
    parse_platform_names,
)
from auto_apply.domain.options.models import (
    POLICY_CONFLICT_EXIT_CODE,
    PolicyLockConflictError,
)
from auto_apply.domain.options.requests import (
    CLIOptionRequest,
    extract_cli_option_requests,
)
from auto_apply.domain.ports.app_services_port import AppServices
from auto_apply.domain.presentation.i18n import configure_locale, get_text

logger = logging.getLogger(__name__)

__all__ = ["run_print_plan", "validate_cli_flags_or_report"]


def _cli_requests_from_args(args) -> tuple[CLIOptionRequest, ...]:
    raw_argv = getattr(args, "explicit_cli_argv", None)
    if raw_argv is not None:
        return extract_cli_option_requests(tuple(raw_argv))

    synthesized: list[CLIOptionRequest] = []
    raw_platforms = getattr(args, "platforms", None)
    if raw_platforms:
        platforms = [p.strip().lower() for p in str(raw_platforms).split(",") if p.strip()]
        synthesized.append(
            CLIOptionRequest(
                flag="--platforms",
                option_key="discovery.ats_platforms",
                value=platforms,
            )
        )
    raw_seed = getattr(args, "seed", None)
    if raw_seed is not None:
        synthesized.append(
            CLIOptionRequest(
                flag="--seed",
                option_key="session.random_seed",
                value=raw_seed,
            )
        )
    if getattr(args, "debug", False):
        synthesized.append(
            CLIOptionRequest(
                flag="--debug",
                option_key="policy.allow_debug_unredacted_console",
                value=True,
            )
        )
    if getattr(args, "research", False):
        synthesized.append(
            CLIOptionRequest(
                flag="--research",
                option_key="enable_research_collection",
                value=True,
            )
        )
    return tuple(synthesized)


def validate_cli_flags_or_report(args, app_services: AppServices) -> int | None:
    """Validate explicit CLI flags against active policy locks.

    Returns ``POLICY_CONFLICT_EXIT_CODE`` (78) after logging and printing the
    pinned refusal message when a conflict exists, or ``None`` when valid.
    """
    cli_requests = _cli_requests_from_args(args)
    if not cli_requests:
        return None
    try:
        app_services.validate_cli_requests(cli_requests)
    except PolicyLockConflictError as exc:
        logger.error("%s", exc)
        print(str(exc), file=sys.stderr)  # noqa: T201
        return POLICY_CONFLICT_EXIT_CODE
    return None


def _resolve_requested_profile(args, app_services: AppServices) -> tuple[UserProfile | None, bool]:
    """Load the explicitly requested ``--profile`` or default non-template profile.

    Returns ``(profile, explicit_was_missing)``.
    """
    profile_repo = app_services.profile_repo
    explicit_profile = getattr(args, "profile", None)
    if explicit_profile:
        target = str(explicit_profile).strip()
        profile: UserProfile | None = None
        try:
            candidate_path = Path(target).expanduser()
            if candidate_path.suffix.lower() == ".json" and candidate_path.is_file():
                profile = UserProfile.from_json(
                    candidate_path.read_text(encoding="utf-8")
                )
            else:
                name = (
                    candidate_path.stem
                    if candidate_path.suffix.lower() == ".json"
                    else target
                )
                profile = profile_repo.load_profile(name)
        except Exception:
            profile = None
        if profile is None:
            print(f"Profile not found: {target}", file=sys.stderr)  # noqa: T201
            return None, True
        return profile, False

    try:
        names = [n for n in profile_repo.list_profiles() if n != TEMPLATE_PROFILE_NAME]
        chosen = names[0] if names else TEMPLATE_PROFILE_NAME
        return profile_repo.load_profile(chosen), False
    except Exception:
        return None, False


def run_print_plan(args, app_services: AppServices) -> int:
    """Render the plan preview for the given flags. Returns the exit code."""
    configure_locale(language=None)
    conflict_code = validate_cli_flags_or_report(args, app_services)
    if conflict_code is not None:
        return conflict_code

    profile, explicit_missing = _resolve_requested_profile(args, app_services)
    if explicit_missing:
        return 1
    if profile is None:
        print(get_text("searchplan.cli.no_profile"))  # noqa: T201
        return 1
    request = SessionRequest(
        entry=EntryPoint.SEARCH,
        platforms=parse_platform_names(getattr(args, "platforms", None)),
    )
    preview = app_services.build_search_plan_preview(profile, request)
    for line in format_search_plan_preview(preview, translate=get_text):
        print(line)  # noqa: T201
    return 0
