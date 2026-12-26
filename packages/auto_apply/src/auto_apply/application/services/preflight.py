"""Timeless pre-session policy and option-provenance summary service.

Summarizes clamped settings, explicit command-line overrides, and active
policy sources prior to session execution or plan preview without performing
direct I/O or reading the system clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from auto_apply.domain.options.models import ResolvedOptionValue


@dataclass(frozen=True)
class PreFlightSummary:
    """Immutable pre-session summary derived from resolved option provenance."""

    clamped_keys: tuple[str, ...]
    cli_override_keys: tuple[str, ...]
    policy_sources: tuple[str, ...]


class SessionPreFlight:
    """Summarizes resolved option provenance before launching a session or preview."""

    @staticmethod
    def summarize_provenance(
        provenance: Mapping[str, ResolvedOptionValue],
    ) -> PreFlightSummary:
        """Compute deterministic pre-flight metadata from option provenance."""
        clamped: list[str] = []
        cli_keys: list[str] = []
        sources: set[str] = set()
        for key, record in provenance.items():
            if record.was_clamped:
                clamped.append(key)
            if record.from_explicit_cli_flag:
                cli_keys.append(key)
            if record.clamped_by_policy_source:
                sources.add(record.clamped_by_policy_source)
        return PreFlightSummary(
            clamped_keys=tuple(sorted(clamped)),
            cli_override_keys=tuple(sorted(cli_keys)),
            policy_sources=tuple(sorted(sources)),
        )


__all__ = (
    "PreFlightSummary",
    "SessionPreFlight",
)
