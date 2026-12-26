"""Timeless configuration and policy resolver with per-option provenance.

Resolves runtime defaults, recommended policy defaults, stored profile settings,
environment-variable requests, explicit command-line requests, active policy
locks, and low-resource hardware safety caps into a single immutable result
without reading the system clock or writing to disk.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.options.catalog import (
    EXTERNAL_PROVIDER_CATALOG,
    OPTION_CATALOG,
    OPTION_CATALOG_BY_KEY,
    build_defaults_mapping,
)
from auto_apply.domain.options.models import (
    OptionSourceLayer,
    PolicyLockConflictError,
    ResolvedOptionValue,
    UNPROTECTED_APP_FOLDER_POLICY_SOURCE,
)
from auto_apply.domain.options.requests import CLIOptionRequest, EnvOptionRequest


@dataclass(frozen=True)
class ClampedNotice:
    """Notice emitted when a stored profile setting is clamped in memory by policy."""

    key: str
    stored_value: Any
    effective_value: Any
    policy_key: str
    policy_source: str

    def format_log_line(self) -> str:
        """Render the exact pinned INFO log line for a clamped stored setting."""
        return (
            f"Policy lock clamped stored setting | "
            f"key={self.key} stored={self.stored_value} effective={self.effective_value}"
        )


@dataclass(frozen=True)
class IgnoredEnvNotice:
    """Notice emitted when an environment-variable override is ignored under policy."""

    env_var: str
    option_key: str
    reason: str


@dataclass(frozen=True)
class ResolvedConfig:
    """Complete output of PolicyResolver.resolve()."""

    effective_config: dict[str, Any]
    provenance: Mapping[str, ResolvedOptionValue]
    clamped_notices: tuple[ClampedNotice, ...]
    ignored_env_notices: tuple[IgnoredEnvNotice, ...]


def _get_dotted(mapping: Mapping[str, Any], dotted_key: str, fallback: Any = None) -> tuple[bool, Any]:
    parts = dotted_key.split(".")
    cursor: Any = mapping
    for part in parts[:-1]:
        if not isinstance(cursor, Mapping) or part not in cursor:
            return False, fallback
        cursor = cursor[part]
    if not isinstance(cursor, Mapping) or parts[-1] not in cursor:
        return False, fallback
    return True, cursor[parts[-1]]


def _set_dotted(mapping: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = dotted_key.split(".")
    cursor = mapping
    for part in parts[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[parts[-1]] = value


def _deep_merge_dicts(target: dict[str, Any], incoming: Mapping[str, Any]) -> None:
    for key, val in incoming.items():
        existing = target.get(key)
        if isinstance(existing, dict) and isinstance(val, Mapping):
            _deep_merge_dicts(existing, val)
        else:
            target[key] = copy.deepcopy(val)


def _record_leaf_keys(
    prefix: str,
    incoming: Mapping[str, Any],
    dest: dict[str, Any],
) -> None:
    for key, val in incoming.items():
        full = f"{prefix}.{key}" if prefix else key
        if full in OPTION_CATALOG_BY_KEY:
            dest[full] = copy.deepcopy(val)
        elif isinstance(val, Mapping):
            _record_leaf_keys(full, val, dest)


class PolicyResolver:
    """Pure, timeless configuration and policy lock resolver."""

    @classmethod
    def validate_cli_requests(
        cls,
        cli_requests: Sequence[CLIOptionRequest],
        admin_policy: AdminPolicy | None,
    ) -> None:
        """Raise PolicyLockConflictError if any explicit CLI flag conflicts with a lock."""
        if admin_policy is None or admin_policy.enforcement_tier == "recommended":
            return
        for req in cli_requests:
            cls._check_single_cli_request(req, admin_policy)

    @staticmethod
    def _check_single_cli_request(req: CLIOptionRequest, policy: AdminPolicy) -> None:
        key = req.option_key
        val = req.value

        if key == "headless_mode" and policy.force_headless is True:
            if bool(val) is not True:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="force_headless",
                    locked_value=True,
                )

        if key == "enable_research_collection" and policy.disable_research_collection is True:
            if bool(val) is not False:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="disable_research_collection",
                    locked_value=False,
                )

        if (
            key == "max_applications_per_session"
            and policy.max_applications_per_session is not None
        ):
            if int(val) > policy.max_applications_per_session:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="max_applications_per_session",
                    locked_value=policy.max_applications_per_session,
                )

        if (
            key == "daily_application_limit"
            and policy.daily_application_limit is not None
        ):
            if int(val) > policy.daily_application_limit:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="daily_application_limit",
                    locked_value=policy.daily_application_limit,
                )

        if policy.force_humanization is True:
            if key in {"enable_human_timing", "enable_behavior_humanization"} and bool(val) is not True:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="force_humanization",
                    locked_value=True,
                )
            if key in {"motion.profile", "motion_profile"} and str(val) == "instant":
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="force_humanization",
                    locked_value=True,
                )

        if policy.force_respect_robots_txt is True:
            if key == "respect_robots_txt" and bool(val) is not True:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="force_respect_robots_txt",
                    locked_value=True,
                )
            if key == "egress.robots_mode":
                if isinstance(val, bool):
                    if val is not True:
                        raise PolicyLockConflictError(
                            flag=req.flag,
                            policy_key="force_respect_robots_txt",
                            locked_value=True,
                        )
                elif str(val) not in {"compliant", "respectful"}:
                    raise PolicyLockConflictError(
                        flag=req.flag,
                        policy_key="force_respect_robots_txt",
                        locked_value=True,
                    )

        if policy.robots_mode is not None and key == "egress.robots_mode":
            if str(val) != policy.robots_mode:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="robots_mode",
                    locked_value=policy.robots_mode,
                )

        if (
            policy.min_action_delay_seconds is not None
            and key in {"min_action_delay_ms", "applications.inter_action_delay_ms"}
        ):
            floor_ms = int(round(policy.min_action_delay_seconds * 1000))
            if int(val) < floor_ms:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="min_action_delay_seconds",
                    locked_value=policy.min_action_delay_seconds,
                )

        if (
            policy.motion_profile is not None
            and key in {"motion.profile", "motion_profile"}
        ):
            if str(val) != policy.motion_profile:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="motion_profile",
                    locked_value=policy.motion_profile,
                )

        if (
            policy.search_platforms is not None
            and key in {"discovery.ats_platforms", "search_platforms"}
        ):
            requested = [str(p).lower() for p in (val if isinstance(val, (list, tuple)) else [val])]
            locked = [str(p).lower() for p in policy.search_platforms]
            if requested != locked:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="search_platforms",
                    locked_value=list(policy.search_platforms),
                )

        if (
            policy.max_external_spending_cap_usd is not None
            and (key == "providers.max_spending_cap_usd" or key.endswith(".spending_cap_usd"))
        ):
            if float(val) > float(policy.max_external_spending_cap_usd):
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="max_external_spending_cap_usd",
                    locked_value=policy.max_external_spending_cap_usd,
                )

        if (
            policy.allow_environment_overrides is not None
            and key == "policy.allow_environment_overrides"
            and bool(val) != policy.allow_environment_overrides
        ):
            raise PolicyLockConflictError(
                flag=req.flag,
                policy_key="allow_environment_overrides",
                locked_value=policy.allow_environment_overrides,
            )

        if (
            policy.allow_custom_browser_binaries is not None
            and key == "policy.allow_custom_browser_binaries"
            and bool(val) != policy.allow_custom_browser_binaries
        ):
            raise PolicyLockConflictError(
                flag=req.flag,
                policy_key="allow_custom_browser_binaries",
                locked_value=policy.allow_custom_browser_binaries,
            )

        if (
            policy.allow_debug_unredacted_console is not None
            and key == "policy.allow_debug_unredacted_console"
            and bool(val) != policy.allow_debug_unredacted_console
        ):
            raise PolicyLockConflictError(
                flag=req.flag,
                policy_key="allow_debug_unredacted_console",
                locked_value=policy.allow_debug_unredacted_console,
            )

        if (
            policy.allow_plaintext_export is not None
            and key == "policy.allow_plaintext_export"
            and bool(val) != policy.allow_plaintext_export
        ):
            raise PolicyLockConflictError(
                flag=req.flag,
                policy_key="allow_plaintext_export",
                locked_value=policy.allow_plaintext_export,
            )

        if policy.allowed_domains is not None and key == "policy.allowed_domains":
            requested_a = [
                str(d).lower()
                for d in (val if isinstance(val, (list, tuple)) else [val])
            ]
            locked_a = [str(d).lower() for d in policy.allowed_domains]
            if requested_a != locked_a:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="allowed_domains",
                    locked_value=list(policy.allowed_domains),
                )

        if policy.blocked_domains is not None and key == "policy.blocked_domains":
            requested_b = [
                str(d).lower()
                for d in (val if isinstance(val, (list, tuple)) else [val])
            ]
            locked_b = [str(d).lower() for d in policy.blocked_domains]
            if requested_b != locked_b:
                raise PolicyLockConflictError(
                    flag=req.flag,
                    policy_key="blocked_domains",
                    locked_value=list(policy.blocked_domains),
                )

        if key in policy.config_overrides and policy.config_overrides[key] != val:
            raise PolicyLockConflictError(
                flag=req.flag,
                policy_key=key,
                locked_value=policy.config_overrides[key],
            )

    @classmethod
    def resolve(
        cls,
        *,
        runtime_defaults: Mapping[str, Any] | None = None,
        user_settings: Mapping[str, Any] | None = None,
        admin_policy: AdminPolicy | None = None,
        is_low_resource: bool = False,
        cli_requests: Sequence[CLIOptionRequest] = (),
        env_requests: Sequence[EnvOptionRequest] = (),
    ) -> ResolvedConfig:
        """Resolve all configuration tiers, policy locks, and provenance."""
        cls.validate_cli_requests(cli_requests, admin_policy)

        if runtime_defaults is None:
            merged: dict[str, Any] = build_defaults_mapping()
            partial_defaults = False
        else:
            merged = copy.deepcopy(dict(runtime_defaults))
            partial_defaults = True

        source_by_key: dict[str, OptionSourceLayer] = {
            spec.key: "default" for spec in OPTION_CATALOG
        }
        stored_by_key: dict[str, Any] = {}
        from_cli_keys: set[str] = set()
        clamped_by_key: dict[str, str] = {}
        clamped_notices: list[ClampedNotice] = []
        ignored_env_notices: list[IgnoredEnvNotice] = []

        # ── Optional recommended-tier policy defaults (below stored profile) ──
        if admin_policy is not None and admin_policy.enforcement_tier == "recommended":
            cls._apply_recommended_defaults(merged, admin_policy, source_by_key)

        # ── Stored user profile settings ─────────────────────────────────────
        raw_user = copy.deepcopy(dict(user_settings)) if user_settings else {}
        if raw_user:
            browser_pick = raw_user.get("preferred_browser")
            raw_user.pop("preferred_browser", None)
            if browser_pick and browser_pick != "any":
                order = list(merged.get("preferred_browser_order", []))
                new_order = [browser_pick] + [b for b in order if b != browser_pick]
                merged["preferred_browser_order"] = new_order
                stored_by_key["preferred_browser_order"] = list(new_order)
                source_by_key["preferred_browser_order"] = "stored_profile"

            motion_pick = raw_user.get("motion_profile")
            raw_user.pop("motion_profile", None)
            motion_user_overrides = raw_user.get("motion_overrides")
            raw_user.pop("motion_overrides", None)
            if motion_user_overrides is not None and not isinstance(motion_user_overrides, dict):
                raise ValueError(
                    "motion_overrides must be a mapping of MotionProfile "
                    f"field names to values, got {type(motion_user_overrides).__name__}"
                )
            if motion_pick or motion_user_overrides:
                motion_section = dict(merged.get("motion") or {})
                if motion_pick:
                    motion_section["profile"] = str(motion_pick)
                    stored_by_key["motion.profile"] = str(motion_pick)
                    source_by_key["motion.profile"] = "stored_profile"
                if motion_user_overrides:
                    ov = dict(motion_section.get("overrides") or {})
                    ov.update(motion_user_overrides)
                    motion_section["overrides"] = ov
                    stored_by_key["motion.overrides"] = dict(ov)
                    source_by_key["motion.overrides"] = "stored_profile"
                merged["motion"] = motion_section

            if "search_platforms" in raw_user:
                platforms_pick = raw_user.pop("search_platforms")
                if platforms_pick is not None:
                    if not isinstance(platforms_pick, list):
                        raise ValueError(
                            "search_platforms must be a list of platform names, got "
                            f"{type(platforms_pick).__name__}"
                        )
                    disc = dict(merged.get("discovery") or {})
                    disc["ats_platforms"] = list(platforms_pick)
                    disc["use_ats_site_search"] = bool(platforms_pick)
                    merged["discovery"] = disc
                    stored_by_key["discovery.ats_platforms"] = list(platforms_pick)
                    source_by_key["discovery.ats_platforms"] = "stored_profile"
                    stored_by_key["discovery.use_ats_site_search"] = bool(platforms_pick)
                    source_by_key["discovery.use_ats_site_search"] = "stored_profile"

            a11y_keys = [k for k in raw_user if k.startswith("accessibility_")]
            if a11y_keys:
                a11y_section = dict(merged.get("accessibility") or {})
                for k in a11y_keys:
                    sub = k[len("accessibility_") :]
                    val = raw_user.pop(k)
                    a11y_section[sub] = val
                    full_k = f"accessibility.{sub}"
                    if full_k in OPTION_CATALOG_BY_KEY:
                        stored_by_key[full_k] = copy.deepcopy(val)
                        source_by_key[full_k] = "stored_profile"
                merged["accessibility"] = a11y_section

            ans_keys = [k for k in raw_user if k.startswith("answers_")]
            if ans_keys:
                apps_section = dict(merged.get("applications") or {})
                ans_map = {
                    "trust": "answer_trust",
                    "review_timing": "review_timing",
                    "drafts_enabled": "generated_answers",
                }
                for k in ans_keys:
                    sub = k[len("answers_") :]
                    val = raw_user.pop(k)
                    if sub in ans_map:
                        mapped_name = ans_map[sub]
                        apps_section[mapped_name] = val
                        full_k = f"applications.{mapped_name}"
                        stored_by_key[full_k] = copy.deepcopy(val)
                        source_by_key[full_k] = "stored_profile"
                merged["applications"] = apps_section

            leaf_stored: dict[str, Any] = {}
            _record_leaf_keys("", raw_user, leaf_stored)
            for k, v in leaf_stored.items():
                stored_by_key[k] = v
                source_by_key[k] = "stored_profile"
            _deep_merge_dicts(merged, raw_user)

        # ── Environment option requests ──────────────────────────────────────
        mandatory_policy = (
            admin_policy
            if (admin_policy is not None and admin_policy.enforcement_tier != "recommended")
            else None
        )
        allow_env = True
        allow_custom_bins = True
        if mandatory_policy is not None:
            if mandatory_policy.allow_environment_overrides is False:
                allow_env = False
            if mandatory_policy.allow_custom_browser_binaries is False:
                allow_custom_bins = False

        for env_req in env_requests:
            if env_req.env_var in {
                "AA_BROWSER_BINARY_PATH",
                "AA_FIREFOX_BINARY_PATH",
                "AA_CHROMEDRIVER_PATH",
            } and (not allow_env or not allow_custom_bins):
                reason = (
                    "allow_environment_overrides=False"
                    if not allow_env
                    else "allow_custom_browser_binaries=False"
                )
                ignored_env_notices.append(
                    IgnoredEnvNotice(
                        env_var=env_req.env_var,
                        option_key=env_req.option_key,
                        reason=reason,
                    )
                )
                continue

            if not allow_env:
                if env_req.is_accessibility_hint:
                    a11y_locked = (
                        mandatory_policy is not None
                        and "accessibility.screen_reader_mode"
                        in mandatory_policy.config_overrides
                    )
                    if not a11y_locked:
                        _set_dotted(merged, env_req.option_key, bool(env_req.parsed_value))
                        if env_req.option_key in source_by_key:
                            source_by_key[env_req.option_key] = "environment"
                        continue
                ignored_env_notices.append(
                    IgnoredEnvNotice(
                        env_var=env_req.env_var,
                        option_key=env_req.option_key,
                        reason="allow_environment_overrides=False",
                    )
                )
                continue

            _set_dotted(merged, env_req.option_key, copy.deepcopy(env_req.parsed_value))
            if env_req.option_key in source_by_key:
                source_by_key[env_req.option_key] = "environment"

        # ── Explicit CLI requests (already validated against locks) ──────────
        for cli_req in cli_requests:
            if cli_req.option_key == "discovery.ats_platforms":
                platforms_list = list(cli_req.value)
                disc = dict(merged.get("discovery") or {})
                disc["ats_platforms"] = platforms_list
                disc["use_ats_site_search"] = bool(platforms_list)
                merged["discovery"] = disc
                source_by_key["discovery.ats_platforms"] = "cli_flag"
                from_cli_keys.add("discovery.ats_platforms")
                source_by_key["discovery.use_ats_site_search"] = "cli_flag"
                from_cli_keys.add("discovery.use_ats_site_search")
            else:
                _set_dotted(merged, cli_req.option_key, copy.deepcopy(cli_req.value))
                if cli_req.option_key in source_by_key:
                    source_by_key[cli_req.option_key] = "cli_flag"
                    from_cli_keys.add(cli_req.option_key)

        # ── Active mandatory policy locks ────────────────────────────────────
        if mandatory_policy is not None:
            policy_source = (
                mandatory_policy.policy_source or UNPROTECTED_APP_FOLDER_POLICY_SOURCE
            )

            def apply_lock(
                opt_key: str,
                new_val: Any,
                policy_key: str,
                *,
                always_write: bool = True,
            ) -> None:
                found, cur_val = _get_dotted(merged, opt_key)
                if not found and opt_key in OPTION_CATALOG_BY_KEY:
                    cur_val = copy.deepcopy(OPTION_CATALOG_BY_KEY[opt_key].default)
                if opt_key in stored_by_key and stored_by_key[opt_key] != new_val:
                    clamped_notices.append(
                        ClampedNotice(
                            key=opt_key,
                            stored_value=stored_by_key[opt_key],
                            effective_value=new_val,
                            policy_key=policy_key,
                            policy_source=policy_source,
                        )
                    )
                    clamped_by_key[opt_key] = policy_source
                elif found and cur_val != new_val:
                    clamped_by_key[opt_key] = policy_source
                if always_write or found:
                    _set_dotted(merged, opt_key, copy.deepcopy(new_val))
                if opt_key in source_by_key:
                    source_by_key[opt_key] = "policy_lock"

            # Apply arbitrary config_overrides first so named fields outrank them.
            if mandatory_policy.config_overrides:
                leaf_overrides: dict[str, Any] = {}
                _record_leaf_keys("", mandatory_policy.config_overrides, leaf_overrides)
                _deep_merge_dicts(merged, mandatory_policy.config_overrides)
                for k, v in leaf_overrides.items():
                    if k in stored_by_key and stored_by_key[k] != v:
                        clamped_notices.append(
                            ClampedNotice(
                                key=k,
                                stored_value=stored_by_key[k],
                                effective_value=v,
                                policy_key="config_overrides",
                                policy_source=policy_source,
                            )
                        )
                        clamped_by_key[k] = policy_source
                    source_by_key[k] = "policy_lock"

            if mandatory_policy.allowed_browsers is not None:
                allowed_low = {b.lower() for b in mandatory_policy.allowed_browsers}
                cur_order = list(merged.get("preferred_browser_order", []))
                filtered_order = [b for b in cur_order if b.lower() in allowed_low]
                apply_lock("preferred_browser_order", filtered_order, "allowed_browsers")

            if mandatory_policy.max_applications_per_session is not None:
                cap = int(mandatory_policy.max_applications_per_session)
                _, cur = _get_dotted(merged, "max_applications_per_session", 25)
                if int(cur) > cap:
                    apply_lock(
                        "max_applications_per_session",
                        cap,
                        "max_applications_per_session",
                    )
                else:
                    source_by_key["max_applications_per_session"] = source_by_key.get(
                        "max_applications_per_session", "default"
                    )

            if mandatory_policy.daily_application_limit is not None:
                cap_d = int(mandatory_policy.daily_application_limit)
                _, cur_d = _get_dotted(merged, "daily_application_limit", 50)
                if int(cur_d) > cap_d:
                    apply_lock("daily_application_limit", cap_d, "daily_application_limit")

            if mandatory_policy.force_headless is True:
                apply_lock("headless_mode", True, "force_headless")

            if mandatory_policy.disable_research_collection is True:
                apply_lock(
                    "enable_research_collection",
                    False,
                    "disable_research_collection",
                )

            if mandatory_policy.force_humanization is True:
                apply_lock("enable_human_timing", True, "force_humanization")
                apply_lock("enable_behavior_humanization", True, "force_humanization")
                _, cur_motion = _get_dotted(merged, "motion.profile", "human")
                if cur_motion == "instant":
                    apply_lock("motion.profile", "human", "force_humanization")

            if mandatory_policy.force_respect_robots_txt is True:
                apply_lock("respect_robots_txt", True, "force_respect_robots_txt")
                _, cur_rmode = _get_dotted(merged, "egress.robots_mode", "compliant")
                if str(cur_rmode) not in {"compliant", "respectful"}:
                    apply_lock(
                        "egress.robots_mode",
                        "compliant",
                        "force_respect_robots_txt",
                    )

            if mandatory_policy.robots_mode is not None:
                apply_lock("egress.robots_mode", mandatory_policy.robots_mode, "robots_mode")
                if mandatory_policy.robots_mode in {"compliant", "respectful"}:
                    apply_lock("respect_robots_txt", True, "robots_mode")

            if mandatory_policy.min_action_delay_seconds is not None:
                floor_ms = int(round(mandatory_policy.min_action_delay_seconds * 1000))
                _, cur_min = _get_dotted(merged, "min_action_delay_ms", 500)
                if int(cur_min) < floor_ms:
                    apply_lock("min_action_delay_ms", floor_ms, "min_action_delay_seconds")
                _, cur_max = _get_dotted(merged, "max_action_delay_ms", 2000)
                if int(cur_max) < floor_ms:
                    _set_dotted(merged, "max_action_delay_ms", floor_ms)
                    source_by_key["max_action_delay_ms"] = "policy_lock"
                    clamped_by_key["max_action_delay_ms"] = policy_source
                _, cur_inter = _get_dotted(
                    merged, "applications.inter_action_delay_ms", 400
                )
                if int(cur_inter) < floor_ms:
                    apply_lock(
                        "applications.inter_action_delay_ms",
                        floor_ms,
                        "min_action_delay_seconds",
                    )

            if mandatory_policy.motion_profile is not None:
                motion_section = dict(merged.get("motion") or {})
                motion_section["overrides"] = {}
                merged["motion"] = motion_section
                apply_lock(
                    "motion.profile",
                    mandatory_policy.motion_profile,
                    "motion_profile",
                )

            if mandatory_policy.search_platforms is not None:
                locked_platforms = list(mandatory_policy.search_platforms)
                disc = dict(merged.get("discovery") or {})
                disc["use_ats_site_search"] = bool(locked_platforms)
                merged["discovery"] = disc
                apply_lock(
                    "discovery.ats_platforms",
                    locked_platforms,
                    "search_platforms",
                )

            if mandatory_policy.max_external_spending_cap_usd is not None:
                cap_usd = float(mandatory_policy.max_external_spending_cap_usd)
                _, cur_gcap = _get_dotted(merged, "providers.max_spending_cap_usd", 0.0)
                if float(cur_gcap) >= cap_usd:
                    apply_lock(
                        "providers.max_spending_cap_usd",
                        cap_usd,
                        "max_external_spending_cap_usd",
                    )
                for provider in EXTERNAL_PROVIDER_CATALOG:
                    pkey = f"providers.{provider.provider_id}.spending_cap_usd"
                    found_p, cur_pcap = _get_dotted(merged, pkey, 0.0)
                    if float(cur_pcap) > cap_usd:
                        apply_lock(
                            pkey,
                            cap_usd,
                            "max_external_spending_cap_usd",
                            always_write=not partial_defaults or found_p,
                        )

            if mandatory_policy.allow_environment_overrides is not None:
                apply_lock(
                    "policy.allow_environment_overrides",
                    bool(mandatory_policy.allow_environment_overrides),
                    "allow_environment_overrides",
                )

            if mandatory_policy.allow_custom_browser_binaries is not None:
                apply_lock(
                    "policy.allow_custom_browser_binaries",
                    bool(mandatory_policy.allow_custom_browser_binaries),
                    "allow_custom_browser_binaries",
                )

            if mandatory_policy.allow_debug_unredacted_console is not None:
                apply_lock(
                    "policy.allow_debug_unredacted_console",
                    bool(mandatory_policy.allow_debug_unredacted_console),
                    "allow_debug_unredacted_console",
                )

            if mandatory_policy.allow_plaintext_export is not None:
                apply_lock(
                    "policy.allow_plaintext_export",
                    bool(mandatory_policy.allow_plaintext_export),
                    "allow_plaintext_export",
                )

            if mandatory_policy.allowed_domains is not None:
                apply_lock(
                    "policy.allowed_domains",
                    list(mandatory_policy.allowed_domains),
                    "allowed_domains",
                    always_write=not partial_defaults,
                )

            if mandatory_policy.blocked_domains is not None:
                apply_lock(
                    "policy.blocked_domains",
                    list(mandatory_policy.blocked_domains),
                    "blocked_domains",
                    always_write=not partial_defaults,
                )

        # ── Final low-resource hardware safety pass ──────────────────────────
        if is_low_resource:
            cur_timeout = int(merged.get("browser_timeout_seconds", 120))
            if cur_timeout < 120 or not partial_defaults:
                new_timeout = max(cur_timeout, 120)
                if new_timeout != cur_timeout:
                    source_by_key["browser_timeout_seconds"] = "low_resource_clamp"
                    clamped_by_key.setdefault("browser_timeout_seconds", "low_resource_clamp")
                merged["browser_timeout_seconds"] = new_timeout

            cur_sess = int(merged.get("max_applications_per_session", 25))
            new_sess = min(cur_sess, 25)
            if new_sess != cur_sess:
                source_by_key["max_applications_per_session"] = "low_resource_clamp"
                clamped_by_key.setdefault("max_applications_per_session", "low_resource_clamp")
            merged["max_applications_per_session"] = new_sess

            cur_disc = int(merged.get("max_discovery_results_per_query", 30))
            new_disc = min(cur_disc, 15)
            if new_disc != cur_disc:
                source_by_key["max_discovery_results_per_query"] = "low_resource_clamp"
                clamped_by_key.setdefault(
                    "max_discovery_results_per_query", "low_resource_clamp"
                )
            merged["max_discovery_results_per_query"] = new_disc

            cur_min_d = int(merged.get("min_action_delay_ms", 500))
            new_min_d = max(cur_min_d, 800)
            if new_min_d != cur_min_d:
                source_by_key["min_action_delay_ms"] = "low_resource_clamp"
                clamped_by_key.setdefault("min_action_delay_ms", "low_resource_clamp")
            merged["min_action_delay_ms"] = new_min_d

            if "max_action_delay_ms" in merged and int(merged["max_action_delay_ms"]) < new_min_d:
                merged["max_action_delay_ms"] = new_min_d

            cur_spoof = merged.get("enable_fingerprint_spoofing", False)
            if cur_spoof is not False:
                source_by_key["enable_fingerprint_spoofing"] = "low_resource_clamp"
                clamped_by_key.setdefault("enable_fingerprint_spoofing", "low_resource_clamp")
            merged["enable_fingerprint_spoofing"] = False

        # ── Build complete per-option provenance mapping ─────────────────────
        provenance_dict: dict[str, ResolvedOptionValue] = {}
        for spec in OPTION_CATALOG:
            found_eff, eff_val = _get_dotted(merged, spec.key)
            if not found_eff:
                eff_val = cls._thaw(spec.default)
            has_stored = spec.key in stored_by_key
            stored_val = stored_by_key.get(spec.key)
            clamp_src = clamped_by_key.get(spec.key)
            provenance_dict[spec.key] = ResolvedOptionValue(
                key=spec.key,
                effective_value=eff_val,
                source_layer=source_by_key.get(spec.key, "default"),
                stored_value=stored_val,
                has_stored_value=has_stored,
                from_explicit_cli_flag=spec.key in from_cli_keys,
                was_clamped=clamp_src is not None,
                clamped_by_policy_source=(
                    None if clamp_src == "low_resource_clamp" else clamp_src
                ),
                status=spec.status,
            )

        return ResolvedConfig(
            effective_config=merged,
            provenance=MappingProxyType(provenance_dict),
            clamped_notices=tuple(clamped_notices),
            ignored_env_notices=tuple(ignored_env_notices),
        )

    @staticmethod
    def _thaw(value: Any) -> Any:
        if isinstance(value, tuple):
            return [PolicyResolver._thaw(v) for v in value]
        if isinstance(value, MappingProxyType):
            return {k: PolicyResolver._thaw(v) for k, v in value.items()}
        return value

    @staticmethod
    def _apply_recommended_defaults(
        merged: dict[str, Any],
        policy: AdminPolicy,
        source_by_key: dict[str, OptionSourceLayer],
    ) -> None:
        if policy.config_overrides:
            leaf_rec: dict[str, Any] = {}
            _record_leaf_keys("", policy.config_overrides, leaf_rec)
            _deep_merge_dicts(merged, policy.config_overrides)
            for k in leaf_rec:
                source_by_key[k] = "recommended_policy"
        if policy.force_headless is True:
            merged["headless_mode"] = True
            source_by_key["headless_mode"] = "recommended_policy"
        if policy.max_applications_per_session is not None:
            merged["max_applications_per_session"] = int(policy.max_applications_per_session)
            source_by_key["max_applications_per_session"] = "recommended_policy"
        if policy.daily_application_limit is not None:
            merged["daily_application_limit"] = int(policy.daily_application_limit)
            source_by_key["daily_application_limit"] = "recommended_policy"


__all__ = (
    "ClampedNotice",
    "IgnoredEnvNotice",
    "PolicyResolver",
    "ResolvedConfig",
)
