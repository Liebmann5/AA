"""Secondary HTTP probe and archive download helpers.

Holds the thin outbound HTTP callables injected into `InstallEngine`,
`SessionController`, and `NetworkAuditor` so `application/` imports zero
`urllib.request` or `requests` modules directly.
"""

from __future__ import annotations

import logging
import shutil
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)


def download_url_to_file(url: str, dest: Path, timeout: float = 60.0) -> None:
    """Download *url* over HTTPS into *dest* with a bounded timeout."""
    with urllib.request.urlopen(url, timeout=timeout) as response, open(dest, "wb") as fh:
        shutil.copyfileobj(response, fh)


def head_probe_url(
    url: str,
    *,
    user_agent: str = "connectivity-check/1.0",
    timeout: float = 5.0,
) -> bool:
    """Send a bounded `HEAD` connectivity probe to *url*; return True on success."""
    req = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": user_agent},
    )
    with urllib.request.urlopen(req, timeout=timeout):
        return True


def resolve_external_ip(timeout: float = 3.0) -> str:
    """Resolve the current external IP address, returning `'Unknown'` on failure."""
    try:
        import requests  # noqa: PLC0415

        response = requests.get("https://api.ipify.org?format=json", timeout=timeout)
        if response.status_code == 200:
            ip = response.json().get("ip")
            return str(ip) if ip else "Unknown"
    except Exception as exc:
        logger.debug("NetworkAudit: Could not resolve external IP: %s", exc)
    return "Unknown"


__all__ = ["download_url_to_file", "head_probe_url", "resolve_external_ip"]
