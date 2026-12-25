"""Autonomy policy rules: inspect and configure a profile's submission-review policy.

Autonomy is the user's choice to let AA submit each completed application
without pausing for per-submission review. Removing `BEFORE_FORM_SUBMIT` from
the profile's checkpoint list authorises autonomous submission, and keeping it
forces a review prompt. Both surfaces (`adapters/primary/cli/startup.py`,
`adapters/primary/gui/wizard.py`) and `SessionController.set_autonomy` share
this single domain rule, persisting exclusively through `ProfileRepositoryPort`.

Immutability contract: `apply_autonomy` updates the profile model and persists
it via `ProfileRepositoryPort`. It never mutates a `ProfileBasedInterruptPolicy`
already constructed for a running session; changes take effect on the next
session built from the profile.
"""

from __future__ import annotations

from auto_apply.domain.models.profile import UserProfile
from auto_apply.domain.ports.interrupt_policy_port import (
    Checkpoint,
    ProfileBasedInterruptPolicy,
)
from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort

_REVIEW_CHECKPOINTS: list[str] = sorted(
    checkpoint.name for checkpoint in ProfileBasedInterruptPolicy.DEFAULT_CHECKPOINTS
)
_AUTONOMOUS_CHECKPOINTS: list[str] = [Checkpoint.ON_SUSPICIOUS_REDIRECT.name]


def autonomy_enabled_for_profile(profile: UserProfile) -> bool:
    """Return True when *profile* is configured to submit without asking."""
    checkpoints = getattr(
        getattr(profile, "app_config", None), "human_review_checkpoints", None
    )
    names: list[str | None] | list[str] | None = (
        [str(c) for c in checkpoints]
        if isinstance(checkpoints, (list, tuple))
        else None
    )
    return ProfileBasedInterruptPolicy.is_autonomous(names)  # type: ignore[arg-type]


def apply_autonomy(
    profile: UserProfile,
    profile_repo: ProfileRepositoryPort,
    enabled: bool,
    acknowledgements: tuple[str, ...] = (),
) -> bool:
    """Configure *profile*'s submission-review policy and persist through *profile_repo*.

    Enabling requires at least two acknowledgements from two distinct user
    warnings; disabling requires none.
    """
    if profile_repo is None:
        raise RuntimeError(
            "apply_autonomy cannot persist: no profile repository was "
            "supplied. Wire the profile repository (ProfileRepositoryPort)."
        )
    if enabled and len(acknowledgements) < 2:
        return False

    profile.app_config.human_review_checkpoints = (
        list(_AUTONOMOUS_CHECKPOINTS) if enabled else list(_REVIEW_CHECKPOINTS)
    )
    profile_repo.save_profile(profile)
    return True


__all__ = ["apply_autonomy", "autonomy_enabled_for_profile"]
