"""Port contract for OS-native mandatory and recommended policy stores."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, TypeAlias

from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.options.models import UnknownPolicyKeyRecord

PolicyStoreStatusKind: TypeAlias = Literal[
    "APPLIED",
    "NONE",
    "DEMOTED_TO_RECOMMENDED",
    "IGNORED_UNTRUSTED",
    "UNREADABLE",
    "ERROR",
    "REFUSED",
]


@dataclass(frozen=True)
class PolicySourceStatus:
    """Inspection record for one mandatory or recommended policy location."""

    source_id: str
    location: str
    tier: Literal["mandatory", "recommended"]
    status: PolicyStoreStatusKind
    stage_reached: str
    detail: str | None = None


@dataclass(frozen=True)
class PolicyBundle:
    """Loaded mandatory and recommended policies with provenance and diagnostics."""

    mandatory: AdminPolicy | None
    recommended: AdminPolicy | None
    source_statuses: tuple[PolicySourceStatus, ...] = ()
    ignored_unknown_keys: tuple[UnknownPolicyKeyRecord, ...] = ()
    mandatory_policy_hash: str | None = None
    demoted_notices: tuple[str, ...] = ()
    limitation_notes: tuple[str, ...] = ()


class PolicySourcePort(Protocol):
    """Driven port loading OS mandatory and recommended policies."""

    def load_policy_bundle(self) -> PolicyBundle:
        """Load and validate all applicable mandatory and recommended stores."""
        ...


__all__ = (
    "PolicyBundle",
    "PolicySourcePort",
    "PolicySourceStatus",
    "PolicyStoreStatusKind",
)
