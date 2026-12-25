"""Audits network compliance, connectivity, and identity.

Outbound IP resolution is injected from `adapters/secondary/network/http_probes.py`
via `composition_root` so this application-layer module imports zero HTTP client
libraries directly.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

_default_ip_resolver: Callable[[], str] | None = None


def set_default_ip_resolver(resolver: Callable[[], str] | None) -> None:
    """Register the external-IP probe callable wired by `composition_root`."""
    global _default_ip_resolver  # noqa: PLW0603
    _default_ip_resolver = resolver


class NetworkAuditor:
    """Inspects network configuration and compliance."""

    def __init__(
        self,
        throttler: Any = None,
        *,
        ip_resolver: Callable[[], str] | None = None,
    ) -> None:
        self.throttler = throttler
        self._ip_resolver = ip_resolver

    def check_url_compliance(self, url: str) -> dict[str, Any]:
        """Check if a URL passes compliance rules and snapshot network identity."""
        is_allowed = True
        configured_delay = 0.0
        if self.throttler:
            is_allowed = self.throttler.is_allowed(url)
            configured_delay = self.throttler.get_configured_delay(url)

        detected_ip = "Unknown"
        resolver = self._ip_resolver or _default_ip_resolver
        if resolver is not None:
            try:
                detected_ip = resolver() or "Unknown"
            except Exception as exc:
                logger.debug("NetworkAudit: Could not resolve external IP: %s", exc)

        proxy_configured = False

        return {
            "target_url": url,
            "robots_txt_allowed": is_allowed,
            "crawl_delay_seconds": configured_delay,
            "external_ip": detected_ip,
            "proxy_active_in_config": proxy_configured,
        }
