"""Pure domain helper seeding brand-new user profiles from recommended policy.

Recommended policies provide editable organisation defaults for newly created
profiles while never locking UI controls and never modifying existing saved
profiles on disk.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.profile import UserProfile

_PROFILE_BROWSER_CHOICES: frozenset[str] = frozenset(
    {"chrome", "firefox", "edge", "safari"}
)


def _map_browser_to_profile_choice(raw_browser: str) -> str | None:
    clean = raw_browser.strip().lower()
    if clean == "chromium":
        return "chrome"
    if clean in _PROFILE_BROWSER_CHOICES:
        return clean
    return None


def apply_recommended_defaults_to_profile_dict(
    profile_data: Mapping[str, Any],
    recommended_policy: AdminPolicy | None,
) -> dict[str, Any]:
    """Overlay editable recommended-policy defaults onto a new profile mapping.

    Used strictly when creating a brand-new profile (first-run template seed,
    CLI setup wizard, CLI new-profile menu, or GUI first-run onboarding).
    Existing saved profiles are never passed through this function.
    """
    out: dict[str, Any] = copy.deepcopy(dict(profile_data))
    if not isinstance(recommended_policy, AdminPolicy) or recommended_policy.is_mandatory:
        return out

    app_cfg: dict[str, Any] = dict(out.get("app_config") or {})
    pol_cfg: dict[str, Any] = dict(out.get("politeness_settings") or {})
    a11y_cfg: dict[str, Any] = dict(out.get("accessibility_preferences") or {})
    ans_cfg: dict[str, Any] = dict(out.get("answer_preferences") or {})
    search_cfg: dict[str, Any] | None = (
        dict(out["search_preferences"])
        if isinstance(out.get("search_preferences"), Mapping)
        else None
    )

    ov = (
        recommended_policy.config_overrides
        if isinstance(recommended_policy.config_overrides, Mapping)
        else {}
    )

    if isinstance(ov.get("headless_mode"), bool):
        app_cfg["headless_mode"] = ov["headless_mode"]
        app_cfg.pop("run_headless", None)
        if search_cfg is not None:
            search_cfg.pop("run_headless", None)

    raw_daily = ov.get("daily_application_limit")
    if isinstance(raw_daily, int) and not isinstance(raw_daily, bool) and raw_daily >= 0:
        app_cfg["daily_application_limit"] = int(raw_daily)

    raw_sess = ov.get("max_applications_per_session")
    if isinstance(raw_sess, int) and not isinstance(raw_sess, bool) and raw_sess >= 0:
        app_cfg["max_applications_per_session"] = int(raw_sess)

    if isinstance(ov.get("enable_behavior_humanization"), bool):
        app_cfg["enable_behavior_humanization"] = ov["enable_behavior_humanization"]

    raw_delay_ms = ov.get("min_action_delay_ms")
    if (
        isinstance(raw_delay_ms, (int, float))
        and not isinstance(raw_delay_ms, bool)
        and float(raw_delay_ms) >= 0.0
    ):
        pol_cfg["default_delay"] = float(raw_delay_ms) / 1000.0

    raw_b_order = ov.get("preferred_browser_order")
    if isinstance(raw_b_order, (list, tuple)) and raw_b_order:
        mapped = _map_browser_to_profile_choice(str(raw_b_order[0]))
        if mapped is not None:
            app_cfg["preferred_browser"] = mapped

    m_ov = ov.get("motion")
    if isinstance(m_ov, Mapping):
        if isinstance(m_ov.get("profile"), str) and m_ov["profile"] in {
            "instant",
            "human",
            "careful",
        }:
            app_cfg["motion_profile"] = m_ov["profile"]
        if isinstance(m_ov.get("overrides"), Mapping):
            app_cfg["motion_overrides"] = dict(m_ov["overrides"])

    d_ov = ov.get("discovery")
    if isinstance(d_ov, Mapping) and isinstance(d_ov.get("ats_platforms"), (list, tuple)):
        app_cfg["search_platforms"] = [
            str(p).strip().lower() for p in d_ov["ats_platforms"] if str(p).strip()
        ]

    ax_ov = ov.get("accessibility")
    if isinstance(ax_ov, Mapping):
        for k in (
            "time_limits",
            "answer_in_aa",
            "focus_asked_field",
            "screen_reader_mode",
            "reduced_motion",
        ):
            if k in ax_ov:
                a11y_cfg[k] = ax_ov[k]
        raw_fs = ax_ov.get("font_scale")
        if isinstance(raw_fs, (int, float)) and not isinstance(raw_fs, bool):
            fs = float(raw_fs)
            if 0.8 <= fs <= 3.0:
                a11y_cfg["font_scale"] = fs
        if isinstance(ax_ov.get("high_contrast"), bool):
            a11y_cfg["prefers_high_contrast"] = ax_ov["high_contrast"]
        if isinstance(ax_ov.get("audio_challenge_hint"), bool):
            a11y_cfg["prefers_audio_captchas"] = ax_ov["audio_challenge_hint"]

    apps_ov = ov.get("applications")
    if isinstance(apps_ov, Mapping):
        if apps_ov.get("answer_trust") in {"never", "own_words", "matched", "drafts"}:
            ans_cfg["trust"] = apps_ov["answer_trust"]
        if apps_ov.get("review_timing") in {"each", "page", "end"}:
            ans_cfg["review_timing"] = apps_ov["review_timing"]
        if isinstance(apps_ov.get("generated_answers"), bool):
            ans_cfg["drafts_enabled"] = apps_ov["generated_answers"]

    if recommended_policy.force_headless is True:
        app_cfg["headless_mode"] = True
        app_cfg.pop("run_headless", None)
        if search_cfg is not None:
            search_cfg.pop("run_headless", None)

    if recommended_policy.daily_application_limit is not None:
        app_cfg["daily_application_limit"] = int(recommended_policy.daily_application_limit)

    if recommended_policy.max_applications_per_session is not None:
        app_cfg["max_applications_per_session"] = int(
            recommended_policy.max_applications_per_session
        )

    if recommended_policy.min_action_delay_seconds is not None:
        pol_cfg["default_delay"] = float(recommended_policy.min_action_delay_seconds)

    if recommended_policy.force_humanization is True:
        if app_cfg.get("motion_profile") in (None, "", "instant"):
            app_cfg["motion_profile"] = "human"

    if recommended_policy.motion_profile is not None:
        app_cfg["motion_profile"] = str(recommended_policy.motion_profile)

    if recommended_policy.search_platforms is not None:
        app_cfg["search_platforms"] = [
            str(p).strip().lower()
            for p in recommended_policy.search_platforms
            if str(p).strip()
        ]

    if recommended_policy.allowed_browsers:
        mapped_top = _map_browser_to_profile_choice(
            str(recommended_policy.allowed_browsers[0])
        )
        if mapped_top is not None:
            app_cfg["preferred_browser"] = mapped_top

    if app_cfg or "app_config" in out:
        out["app_config"] = app_cfg
    if pol_cfg or "politeness_settings" in out:
        out["politeness_settings"] = pol_cfg
    if a11y_cfg or "accessibility_preferences" in out:
        out["accessibility_preferences"] = a11y_cfg
    if ans_cfg or "answer_preferences" in out:
        out["answer_preferences"] = ans_cfg
    if search_cfg is not None:
        out["search_preferences"] = search_cfg

    return out


def apply_recommended_defaults_to_profile(
    profile: UserProfile,
    recommended_policy: AdminPolicy | None,
) -> UserProfile:
    """Return a newly created UserProfile with recommended policy defaults applied."""
    if not isinstance(recommended_policy, AdminPolicy) or recommended_policy.is_mandatory:
        return profile
    seeded = apply_recommended_defaults_to_profile_dict(
        profile.model_dump(by_alias=True),
        recommended_policy,
    )
    return UserProfile(**seeded)


__all__ = (
    "apply_recommended_defaults_to_profile",
    "apply_recommended_defaults_to_profile_dict",
)
