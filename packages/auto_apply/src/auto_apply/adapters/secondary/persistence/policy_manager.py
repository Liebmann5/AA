"""Policy loading facade delegating to OSPolicySourceAdapter.

Preserves the PolicyManager entry point for callers while ensuring:
- ``load_admin_policy()`` returns ONLY verified mandatory policies (never
  returning a recommended-tier policy where callers expect locks);
- ``load_policy_bundle()`` returns the full mandatory + recommended bundle;
- ``search_dir`` overrides used in unit tests evaluate ``<search_dir>/aa_policy.json``
  with incoming ``policy_source`` stripped unless verified by OS store rules.
"""

from __future__ import annotations

import logging
from pathlib import Path

import auto_apply.domain.config as _domain_config
from auto_apply.adapters.secondary.security.os_policy_sources import (
    OSPolicySourceAdapter,
)
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.ports.policy_source_port import PolicyBundle

logger = logging.getLogger(__name__)

_ACTIVE_POLICY_BUNDLE: PolicyBundle | None = None


def set_active_policy_bundle(bundle: PolicyBundle | None) -> None:
    """Cache the startup-resolved PolicyBundle for the running process."""
    global _ACTIVE_POLICY_BUNDLE
    _ACTIVE_POLICY_BUNDLE = bundle


def get_active_policy_bundle() -> PolicyBundle | None:
    """Return the startup-resolved PolicyBundle if bootstrap has run."""
    return _ACTIVE_POLICY_BUNDLE


class PolicyManager:
    """Repository facade for reading verified mandatory and recommended policies."""

    POLICY_FILE_NAME: str = "aa_policy.json"

    @staticmethod
    def load_policy_bundle(search_dir: Path | None = None) -> PolicyBundle:
        """Load the complete mandatory + recommended policy bundle."""
        if search_dir is None and _ACTIVE_POLICY_BUNDLE is not None:
            return _ACTIVE_POLICY_BUNDLE

        app_pol = (
            (search_dir / PolicyManager.POLICY_FILE_NAME)
            if search_dir is not None
            else (_domain_config.APP_ROOT / PolicyManager.POLICY_FILE_NAME)
        )
        adapter = OSPolicySourceAdapter(
            app_root_policy_path=app_pol,
            recommended_paths=() if search_dir is not None else None,
        )
        return adapter.load_policy_bundle()

    @staticmethod
    def load_admin_policy(search_dir: Path | None = None) -> AdminPolicy | None:
        """Return the active mandatory AdminPolicy, or None when no mandatory policy exists."""
        bundle = PolicyManager.load_policy_bundle(search_dir=search_dir)
        return bundle.mandatory

    @staticmethod
    def load_recommended_policy(search_dir: Path | None = None) -> AdminPolicy | None:
        """Return the active recommended-tier policy defaults, or None."""
        bundle = PolicyManager.load_policy_bundle(search_dir=search_dir)
        return bundle.recommended


__all__ = (
    "PolicyManager",
    "get_active_policy_bundle",
    "set_active_policy_bundle",
)
