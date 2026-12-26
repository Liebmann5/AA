"""Runtime policy action guard for domain navigation, submission, and exports.

Provides synchronous per-action boundary checks against active AdminPolicy
constraints, resolved effective configuration, and session execution mode
with zero clock reads or direct I/O. Every method on this class is wired to
live production call sites.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping
from urllib.parse import urlparse

from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.session_plan import SessionExecutionMode
from auto_apply.domain.options.models import PolicyViolationError

logger = logging.getLogger(__name__)


def _domain_matches(host: str, rule: str) -> bool:
    clean_host = host.strip().lower().rstrip(".")
    clean_rule = rule.strip().lower().lstrip(".").rstrip(".")
    if not clean_host or not clean_rule:
        return False
    return clean_host == clean_rule or clean_host.endswith(f".{clean_rule}")


class RuntimePolicyGuard:
    """Synchronous per-action policy enforcement guard."""

    def __init__(
        self,
        *,
        admin_policy: AdminPolicy | None = None,
        effective_config: Mapping[str, Any] | None = None,
        execution_mode: SessionExecutionMode | None = None,
    ) -> None:
        self._policy = (
            admin_policy
            if (admin_policy is not None and admin_policy.enforcement_tier != "recommended")
            else None
        )
        self._cfg: Mapping[str, Any] = effective_config or {}
        self._execution_mode = execution_mode

    def check_navigation_url(self, url: str) -> None:
        """Verify that navigating to or landing on *url* complies with domain rules."""
        if not url:
            return
        lowered = url.strip().lower()
        if lowered.startswith(("about:", "data:", "blob:")):
            return
        if self._policy is None:
            return

        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return

        if self._policy.blocked_domains:
            for blocked in self._policy.blocked_domains:
                if _domain_matches(host, blocked):
                    logger.info(
                        "Policy domain rule refused navigation | url=%s host=%s rule=blocked_domains",
                        url,
                        host,
                    )
                    raise PolicyViolationError(
                        f"Navigation to {host!r} refused by policy blocked_domains ({blocked!r})"
                    )

        if self._policy.allowed_domains is not None:
            if not any(_domain_matches(host, allowed) for allowed in self._policy.allowed_domains):
                logger.info(
                    "Policy domain rule refused navigation | url=%s host=%s rule=allowed_domains",
                    url,
                    host,
                )
                raise PolicyViolationError(
                    f"Navigation to {host!r} refused: host is outside policy allowed_domains"
                )

    def check_irreversible_action(self, action: str) -> None:
        """Verify that an irreversible action (such as form submit) is permitted."""
        normalized = action.strip().lower()
        if normalized == "submit":
            if (
                self._execution_mode is not None
                and not self._execution_mode.includes_application
            ):
                raise PolicyViolationError(
                    f"Irreversible action 'submit' refused in execution mode "
                    f"{self._execution_mode.value!r}"
                )

    def check_profile_export(self, *, encrypted: bool) -> None:
        """Verify whether an encrypted or plaintext profile export is allowed."""
        if encrypted:
            return
        policy_section = self._cfg.get("policy")
        cfg_allows = (
            bool(policy_section.get("allow_plaintext_export", True))
            if isinstance(policy_section, Mapping)
            else True
        )
        policy_blocks = (
            self._policy is not None and self._policy.allow_plaintext_export is False
        )
        if not cfg_allows or policy_blocks:
            logger.warning(
                "Policy lock refused plaintext profile export | key=policy.allow_plaintext_export effective=False"
            )
            raise PolicyViolationError(
                "Plaintext profile export is disabled by active policy "
                "(allow_plaintext_export=false). No file was written."
            )


__all__ = (
    "PolicyViolationError",
    "RuntimePolicyGuard",
)
