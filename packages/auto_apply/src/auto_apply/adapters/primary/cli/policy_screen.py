"""Offline --check-policy inspector and startup policy-refusal CLI renderer.

Primary CLI adapter depending strictly on ``auto_apply.domain.*``. Renders
install trust tier, Python isolated mode, checked OS policy stores (including
fail-closed diagnostics when a mandatory store is broken), pre-profile active
options with ``" (default)"`` labels, and a clearly separated bottom section
for planned options that have no runtime effect yet.
"""

from __future__ import annotations

import sys
from typing import Any

from auto_apply.domain.models.execution_context import (
    ExecutionContextSnapshot,
    InstallTrustTier,
)
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.options.catalog import OPTION_CATALOG
from auto_apply.domain.options.models import (
    OptionSpec,
    POLICY_CONFLICT_EXIT_CODE,
    ResolvedOptionValue,
)
from auto_apply.domain.ports.policy_source_port import PolicyBundle, PolicySourceStatus
from auto_apply.domain.presentation.policy_wording import describe_policy_source


def _format_value_with_default(
    spec: OptionSpec,
    value: Any,
    trust_tier: InstallTrustTier,
) -> str:
    default_val = spec.effective_default_for_tier(trust_tier)
    if isinstance(default_val, tuple):
        is_def = list(default_val) == value or default_val == value
    elif hasattr(default_val, "items"):
        is_def = dict(default_val) == value
    else:
        is_def = value == default_val
    rendered = str(list(value)) if isinstance(value, tuple) else str(value)
    return f"{rendered} (default)" if is_def else rendered


def _format_source_cell(
    prov: ResolvedOptionValue,
    bundle: PolicyBundle | None,
) -> str:
    layer = prov.source_layer
    if layer == "policy_lock":
        src_id = (
            prov.clamped_by_policy_source
            or (bundle.mandatory.policy_source if bundle and bundle.mandatory else "mandatory_policy")
        )
        return f"mandatory_policy ({src_id})"
    if layer == "recommended_policy":
        rec_id = (
            bundle.recommended.policy_source
            if bundle and bundle.recommended
            else "recommended_policy"
        )
        return f"recommended_policy ({rec_id})"
    return layer


def _format_enforced_mandatory_rule_lines(policy: AdminPolicy) -> list[str]:
    """Return one human-readable line per active (and planned) rule set on *policy*."""
    rule_lines: list[str] = []
    active_pairs: list[tuple[str, Any]] = [
        ("allowed_browsers", policy.allowed_browsers),
        ("blocked_tools", policy.blocked_tools),
        (
            "max_applications_per_session",
            f"<= {policy.max_applications_per_session}"
            if policy.max_applications_per_session is not None
            else None,
        ),
        (
            "daily_application_limit",
            f"<= {policy.daily_application_limit}"
            if policy.daily_application_limit is not None
            else None,
        ),
        ("force_headless", True if policy.force_headless is True else None),
        ("force_humanization", True if policy.force_humanization is True else None),
        (
            "min_action_delay_seconds",
            f">= {policy.min_action_delay_seconds}s"
            if policy.min_action_delay_seconds is not None
            else None,
        ),
        ("allowed_domains", policy.allowed_domains),
        ("blocked_domains", policy.blocked_domains),
        ("motion_profile", policy.motion_profile),
        ("search_platforms", policy.search_platforms),
        (
            "disable_research_collection",
            True if policy.disable_research_collection is True else None,
        ),
        ("allow_environment_overrides", policy.allow_environment_overrides),
        ("allow_custom_browser_binaries", policy.allow_custom_browser_binaries),
        ("allow_debug_unredacted_console", policy.allow_debug_unredacted_console),
        ("allow_plaintext_export", policy.allow_plaintext_export),
        ("allow_audit_discovery", policy.allow_audit_discovery),
        ("config_overrides", policy.config_overrides or None),
    ]
    for name, val in active_pairs:
        if val is not None:
            rule_lines.append(f"  {name}: {val} (enforced_lock)")

    planned_pairs: list[tuple[str, Any]] = [
        (
            "force_respect_robots_txt",
            True if policy.force_respect_robots_txt is True else None,
        ),
        ("robots_mode", policy.robots_mode),
        ("max_external_spending_cap_usd", policy.max_external_spending_cap_usd),
    ]
    for pname, pval in planned_pairs:
        if pval is not None:
            rule_lines.append(
                f"  {pname}: {pval} (planned — not yet enforced at runtime)"
            )
    return rule_lines


def render_check_policy_report(diagnostic: Any) -> tuple[str, int]:
    """Format the complete --check-policy output and exit code (0 or 78)."""
    ctx: ExecutionContextSnapshot = diagnostic.context
    bundle: PolicyBundle | None = diagnostic.policy_bundle
    failure: Exception | None = diagnostic.failure
    failure_statuses: tuple[PolicySourceStatus, ...] = tuple(
        diagnostic.failure_statuses or ()
    )
    resolved: Any | None = diagnostic.pre_profile_resolved

    isolated_str = "active" if ctx.isolated_python.value == "true" else "inactive"
    if failure is not None:
        mandatory_header = "error (refused)"
        exit_code = getattr(failure, "exit_code", POLICY_CONFLICT_EXIT_CODE)
    elif bundle is not None and bundle.mandatory is not None:
        mandatory_header = "active"
        exit_code = 0
    else:
        mandatory_header = "none"
        exit_code = 0

    lines: list[str] = [
        f"Install Trust Tier: {ctx.trust_tier.value}",
        f"Python Isolated Mode (-I): {isolated_str}",
        f"Mandatory OS Policy: {mandatory_header}",
    ]
    if bundle is not None and bundle.mandatory is not None:
        src_desc = describe_policy_source(
            bundle.mandatory.policy_source,
            is_mandatory=True,
        )
        lines.append(f"Mandatory Policy Store: {src_desc} ({bundle.mandatory.policy_source})")
        if bundle.mandatory_policy_hash:
            lines.append(f"Mandatory Policy SHA-256: {bundle.mandatory_policy_hash}")
        if ctx.trust_tier != InstallTrustTier.OS_ENFORCED:
            lines.append(
                "Code Integrity Note: Mandatory OS policy is active, but this "
                f"installation is {ctx.trust_tier.value} (application code or "
                "Python runtime is not OS-enforced with -I)."
            )

    statuses = (
        failure_statuses
        if failure is not None
        else (bundle.source_statuses if bundle is not None else ())
    )
    if statuses:
        lines.append("")
        lines.append("Checked Policy Stores:")
        for st in statuses:
            detail_part = f" — {st.detail}" if st.detail else ""
            lines.append(
                f"  [{st.tier}] {st.source_id} ({st.location}): "
                f"{st.status} (stage={st.stage_reached}){detail_part}"
            )

    if bundle is not None:
        for lim in bundle.limitation_notes:
            lines.append(f"Note: {lim}")
        for dem in bundle.demoted_notices:
            lines.append(f"Warning: {dem}")
        if bundle.mandatory is not None:
            rule_lines = _format_enforced_mandatory_rule_lines(bundle.mandatory)
            if rule_lines:
                lines.append("")
                lines.append("Enforced Mandatory Rules:")
                lines.extend(rule_lines)
        if bundle.ignored_unknown_keys:
            lines.append("")
            lines.append("Unknown Policy Keys (allow_unknown_future_keys=True):")
            for uk in bundle.ignored_unknown_keys:
                lines.append(f"  IGNORED_UNKNOWN: {uk.key} (from {uk.policy_source})")

    if failure is not None:
        lines.append("")
        lines.append(f"Policy Validation Refused (exit code {exit_code}):")
        lines.append(f"  {failure}")
        lines.append(
            "  No mandatory or partial policy was applied. Fix the policy store "
            "above and re-run --check-policy."
        )
        return "\n".join(lines) + "\n", int(exit_code)

    lines.append("")
    lines.append(
        "Pre-Profile Notice: --check-policy loads no user profile and creates no "
        "files. Values below are Pre-Profile Values (defaults, policy, environment, "
        "and CLI flags only). To see what a session will actually run with your "
        "saved profile, run: python -m auto_apply --print-plan --profile <name>"
    )

    if resolved is not None and resolved.recommended_outcomes:
        lines.append("")
        lines.append("Recommended Policy Key Disposition (pre-profile):")
        for out in resolved.recommended_outcomes:
            lines.append(f"  {out.policy_key}: {out.status} — {out.reason}")

    if resolved is not None:
        prov_map = resolved.provenance
        active_specs = [s for s in OPTION_CATALOG if s.status == "active"]
        planned_specs = [s for s in OPTION_CATALOG if s.status == "planned"]

        lines.append("")
        lines.append("Active Options (enforced / acting at runtime):")
        lines.append(
            f"  {'Option Key':<46} | {'Pre-Profile Value':<32} | {'Source':<34} | Enforcement"
        )
        lines.append("  " + "-" * 130)
        for spec in active_specs:
            prov = prov_map[spec.key]
            val_str = _format_value_with_default(
                spec,
                prov.effective_value,
                ctx.trust_tier,
            )
            src_str = _format_source_cell(prov, bundle)
            if prov.source_layer == "policy_lock":
                enf_str = "enforced_lock"
            elif prov.source_layer == "recommended_policy":
                enf_str = "editable_suggestion"
            elif spec.lockable:
                enf_str = "unlocked (lockable)"
            else:
                enf_str = "active"
            lines.append(
                f"  {spec.key:<46} | {val_str:<32} | {src_str:<34} | {enf_str}"
            )

        lines.append("")
        lines.append("Planned / Not Yet Connected Options (no runtime effect today):")
        lines.append(
            f"  {'Option Key':<46} | {'Catalog Default':<32} | {'Planned Owner'}"
        )
        lines.append("  " + "-" * 130)
        for spec in planned_specs:
            def_str = spec.format_default_label(ctx.trust_tier)
            owner_str = spec.planned_owner or "planned"
            lines.append(f"  {spec.key:<46} | {def_str:<32} | {owner_str}")

    return "\n".join(lines) + "\n", 0


def run_check_policy_screen(diagnostic: Any) -> int:
    """Print the --check-policy report to stdout (errors also echoed to stderr) and return exit code."""
    text, code = render_check_policy_report(diagnostic)
    print(text, end="")  # noqa: T201
    if code != 0 and diagnostic.failure is not None:
        print(str(diagnostic.failure), file=sys.stderr)  # noqa: T201
    return code


def print_policy_refusal_stderr(exc: Exception) -> None:
    """Print a fail-closed startup policy refusal message to stderr."""
    print(f"Policy refusal: {exc}", file=sys.stderr)  # noqa: T201


def print_policy_notices_stderr(notices: tuple[str, ...]) -> None:
    """Print one-time startup policy demotion or migration notices to stderr."""
    for notice in notices:
        print(f"Notice: {notice}", file=sys.stderr)  # noqa: T201


def print_portable_banner(data_dir: Any) -> None:
    """Print the portable-mode data directory banner."""
    print(f"[Portable mode] Data directory: {data_dir}")  # noqa: T201


def print_check_config_context_lines(
    context: ExecutionContextSnapshot | None,
    bundle: PolicyBundle | None,
) -> None:
    """Render execution-context and recommended-policy lines inside --check-config."""
    if context is not None:
        iso = "active" if context.isolated_python.value == "true" else "inactive"
        print(f" Install trust     : {context.trust_tier.value} (python -I: {iso})")  # noqa: T201
        print(  # noqa: T201
            f" Execution context : container={context.container.value} "
            f"wsl={context.wsl.value} vm={context.vm.value} "
            f"display={context.display.value} media={context.storage_medium.value}"
        )
    if bundle is not None and bundle.recommended is not None:
        rec_desc = describe_policy_source(
            bundle.recommended.policy_source,
            is_mandatory=False,
        )
        print(f" Recommended policy: {rec_desc} (editable defaults)")  # noqa: T201


__all__ = (
    "print_check_config_context_lines",
    "print_policy_notices_stderr",
    "print_policy_refusal_stderr",
    "print_portable_banner",
    "render_check_policy_report",
    "run_check_policy_screen",
)
