"""Automation candidates for browser cascade."""

from dataclasses import dataclass
from typing import List, Optional, Dict


@dataclass(frozen=True)
class AutomationCandidate:
    framework: str
    browser_type: str
    source: str  # "bundled", "os", or "none"


CANDIDATE_PRIORITY: List[AutomationCandidate] = [
    AutomationCandidate("playwright", "chromium", "bundled"),
    AutomationCandidate("playwright", "firefox", "bundled"),
    AutomationCandidate("playwright", "webkit", "bundled"),
    AutomationCandidate("selenium", "chrome", "os"),
    AutomationCandidate("selenium", "firefox", "os"),
    AutomationCandidate("selenium", "edge", "os"),
    AutomationCandidate("selenium", "safari", "os"),
    AutomationCandidate("static", "none", "none"),
]


# Default framework preference. Overridable per-machine via the ``framework_order``
# config key (runtime_defaults.yaml) or an admin policy override, so the cascade's
# framework tier is parametric rather than hardcoded. Frameworks are agnostic and
# swappable: adding one to CANDIDATE_PRIORITY and naming it here (or in config) slots
# it in with no change to the ordering logic.
DEFAULT_FRAMEWORK_ORDER: List[str] = ["playwright", "selenium", "camoufox"]


def _order_frameworks(
    framework_order: Optional[List[str]], present: List[str]
) -> List[str]:
    """Resolve the framework emission order: configured order first (minus
    ``static``, which is always the final fallback), then any present framework
    not named in the config (safety), preserving CANDIDATE_PRIORITY order for the
    remainder. Deterministic for a given input."""
    order = framework_order or DEFAULT_FRAMEWORK_ORDER
    resolved = [f for f in order if f != "static" and f in present]
    resolved += [f for f in present if f not in resolved]
    return resolved


def _browser_preference_rank(
    browser_type: str,
    preferred_browser_order: Optional[List[str]],
    fallback_index: int,
) -> tuple[int, int]:
    """Rank ``browser_type`` by ``preferred_browser_order``, falling back to ``CANDIDATE_PRIORITY``."""
    if not preferred_browser_order:
        return (0, fallback_index)
    normalized = [str(b).strip().lower() for b in preferred_browser_order if str(b).strip()]
    if not normalized:
        return (0, fallback_index)
    b_low = browser_type.lower()
    aliases = ("chromium", "chrome") if b_low == "chromium" else (b_low,)
    best: int | None = None
    for idx, pref in enumerate(normalized):
        if pref in aliases:
            best = idx
            break
    if best is not None:
        return (best, fallback_index)
    return (len(normalized), fallback_index)


def build_filtered_candidates(
    available_frameworks: List[str],
    os_browsers: List[str],
    framework_native_map: Dict[str, List[str]],
    admin_policy: Optional[object],
    framework_order: Optional[List[str]] = None,
    preferred_browser_order: Optional[List[str]] = None,
) -> List[AutomationCandidate]:
    """Filter the candidate priority list against actual environment capabilities.

    Args:
        available_frameworks: Framework names that are installed/available.
        os_browsers: OS-installed browsers that are allowed by policy.
        framework_native_map: Mapping from framework to its bundled browser IDs.
        admin_policy: Optional admin policy object with an ``allowed_browsers``
            attribute (list of allowed browser names).
        framework_order: Optional ordered framework preference list.
        preferred_browser_order: Optional ordered browser preference list
            applied within each framework tier while keeping ``CANDIDATE_PRIORITY``
            as tie-breaker for unlisted browsers.

    Returns:
        Filtered list in priority order, removing candidates whose framework
        or browser is unavailable or blocked.
    """
    def _is_browser_allowed(browser: str) -> bool:
        if (
            admin_policy
            and getattr(admin_policy, "is_mandatory", True)
            and hasattr(admin_policy, "allowed_browsers")
            and admin_policy.allowed_browsers
        ):
            allowed_low = {str(b).lower() for b in admin_policy.allowed_browsers}
            return browser.lower() in allowed_low
        return True

    # Group the (framework, browser, source) template by framework so the framework
    # tier can be reordered by config, and within each framework honour any explicit
    # preferred_browser_order while preserving CANDIDATE_PRIORITY tie-breaking.
    non_static = [c for c in CANDIDATE_PRIORITY if c.framework != "static"]
    static_candidates = [c for c in CANDIDATE_PRIORITY if c.framework == "static"]
    seen_fw: set[str] = set()
    frameworks_present: list[str] = []
    for c in non_static:
        if c.framework not in seen_fw:
            seen_fw.add(c.framework)
            frameworks_present.append(c.framework)

    os_browsers_low = {b.lower() for b in os_browsers}
    result = []
    for framework in _order_frameworks(framework_order, frameworks_present):
        if framework not in available_frameworks:
            continue
        fw_candidates = [
            c for c in non_static if c.framework == framework
        ]
        ordered_fw_candidates = [
            cand
            for _idx, cand in sorted(
                enumerate(fw_candidates),
                key=lambda pair: _browser_preference_rank(
                    pair[1].browser_type,
                    preferred_browser_order,
                    pair[0],
                ),
            )
        ]
        for candidate in ordered_fw_candidates:
            if candidate.source == "bundled":
                native_browsers = framework_native_map.get(candidate.framework, [])
                if candidate.browser_type not in native_browsers:
                    continue
                if not _is_browser_allowed(candidate.browser_type):
                    continue
            elif candidate.source == "os":
                if candidate.browser_type.lower() not in os_browsers_low:
                    continue
                # os_browsers already filtered by admin policy; double-check safety
                if not _is_browser_allowed(candidate.browser_type):
                    continue
            else:
                continue  # unknown source, skip

            result.append(candidate)

    result.extend(static_candidates)  # guaranteed final fallback
    return result