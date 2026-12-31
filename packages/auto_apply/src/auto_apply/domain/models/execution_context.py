"""Pure domain value objects for execution-context detection and trust tiers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

from auto_apply.domain.options.models import InstallTrustTier

FactConfidence: TypeAlias = Literal["high", "medium", "unknown"]


@dataclass(frozen=True)
class DetectionFact:
    """One probed host/environment fact with its supporting evidence."""

    value: str
    evidence: str
    confidence: FactConfidence = "high"


@dataclass(frozen=True)
class ExecutionContextSnapshot:
    """Immutable snapshot of the host, container/VM, display, media, and trust."""

    os_name: DetectionFact
    os_version: DetectionFact
    os_arch: DetectionFact
    container: DetectionFact
    wsl: DetectionFact
    vm: DetectionFact
    display: DetectionFact
    storage_medium: DetectionFact
    synced_folder: DetectionFact
    running_as_admin_or_root: DetectionFact
    isolated_python: DetectionFact
    code_root_protected: DetectionFact
    interpreter_protected: DetectionFact
    trust_tier: InstallTrustTier


def classify_install_trust_tier(
    *,
    code_root_admin_only: bool,
    interpreter_admin_only: bool,
    isolated_python: bool,
    is_git_checkout: bool,
    is_portable_or_removable: bool,
    running_as_unverified_root: bool,
) -> InstallTrustTier:
    """Classify the running AutoApply installation strictly from measured facts."""
    if (
        code_root_admin_only
        and interpreter_admin_only
        and isolated_python
        and not is_git_checkout
        and not is_portable_or_removable
        and not running_as_unverified_root
    ):
        return InstallTrustTier.OS_ENFORCED
    if is_portable_or_removable:
        return InstallTrustTier.PORTABLE_OWNER
    if is_git_checkout:
        return InstallTrustTier.DEV_CHECKOUT
    return InstallTrustTier.HOST_PERSONAL


__all__ = (
    "DetectionFact",
    "ExecutionContextSnapshot",
    "FactConfidence",
    "InstallTrustTier",
    "classify_install_trust_tier",
)
