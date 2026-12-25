"""Pure domain data shapes, errors, and extra-support rules for install/uninstall.

Shared by `domain/services/lifecycle_wording.py`, primary CLI/GUI lifecycle
surfaces, and the application-layer install and uninstall engines. Contains
zero OS probes, zero filesystem I/O, and zero UI toolkit dependencies.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


class InstallError(RuntimeError):
    """The install cannot proceed — said in plain words, before side effects
    whenever possible."""


class UninstallRefused(RuntimeError):
    """The uninstall cannot proceed as asked — said before anything happens."""


#: Optional extras and whether they can install on a given machine.
#: Measured against uv.lock: torch's only macOS wheels are arm64/macOS 14+;
#: vosk has no macOS wheel; undetected-chromedriver and srt are pure-Python
#: sdists (no compiler needed).
EXTRA_ORDER: tuple[str, ...] = (
    "nlp",
    "semantic",
    "browser",
    "ai",
    "captcha",
    "stealth",
    "research",
)


def extra_support(
    system: str,
    machine: str,
    macos_version: tuple[int, int] | None,
    python_version: tuple[int, int] | None = None,
) -> dict[str, tuple[bool, str]]:
    """Return `(installable, plain-words reason)` per extra for this machine and Python.

    `system`: `"darwin"` | `"linux"` | `"win32"`. `macos_version`: `(14, 0)` etc.,
    or `None` on non-Macs. `python_version`: `(major, minor)` of the target Python,
    or `None` when only platform constraints are known.
    """
    table = {name: (True, "") for name in EXTRA_ORDER}
    if system == "darwin":
        arm = machine.lower() in ("arm64", "aarch64")
        recent = macos_version is not None and macos_version >= (14, 0)
        if not (arm and recent):
            table["semantic"] = (
                False,
                "PyTorch publishes macOS wheels only for Apple Silicon on "
                "macOS 14 or newer; this Mac has no wheel to install",
            )
        table["captcha"] = (False, "vosk publishes no macOS wheel")
    if python_version is not None:
        maj, mn = python_version
        ver = f"{maj}.{mn}"
        if python_version >= (3, 12):
            table["stealth"] = (
                False,
                f"undetected-chromedriver 3.5.5 imports distutils, which Python 3.12 removed "
                f"(unavailable on Python {ver}; AutoApply's default Selenium browser works without it)",
            )
        if python_version >= (3, 15):
            table["nlp"] = (
                False,
                f"spaCy and its compiled NLP dependencies have no prebuilt wheels for "
                f"Python {ver} in this release; AutoApply core works without it",
            )
            if table["semantic"][0]:
                table["semantic"] = (
                    False,
                    f"PyTorch and scikit-learn have no prebuilt wheels for "
                    f"Python {ver} in this release; AutoApply core works without it",
                )
            table["research"] = (
                False,
                f"pandas and pyarrow have no prebuilt wheels for "
                f"Python {ver} in this release; AutoApply core works without it",
            )
    return table


@dataclass(frozen=True)
class DownloadItem:
    what: str
    url: str
    size_text: str
    dest: Path


@dataclass
class InstallPlan:
    root: Path
    downloads: list[DownloadItem]
    creations: list[str]
    extras_supported: list[str]
    extras_skipped: list[tuple[str, str]]
    needs_download: bool


@dataclass
class InstallReport:
    downloaded: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    extras_installed: list[str] = field(default_factory=list)
    extras_skipped: list[tuple[str, str]] = field(default_factory=list)
    shortcut: Path | None = None
    launcher: Path | None = None
    notes: list[str] = field(default_factory=list)


GROUP_AA = "aa"
GROUP_PREEXISTING = "preexisting"
GROUP_RESEARCH = "research"
GROUP_INSTALL = "install"

PROMISE_TEXT = (
    "AutoApply removed everything it created and left everything that was "
    "there before. It cannot remove copies made by backup tools (Time "
    "Machine, OneDrive, File History). It cannot remove OS-level records "
    "(shell history, search indexes, download quarantine records). It cannot "
    "guarantee forensic erasure on SSDs; encrypted data is protected by key "
    "destruction."
)


@dataclass(frozen=True)
class RetentionHold:
    """A research retention hold (45 CFR 46.115(b) protocols outlive the tool).

    `hold_until`: ISO date, or `"until-released"`. An unparseable value reads as
    ACTIVE — a garbled hold must fail toward preservation, never toward
    destruction.
    """

    hold_until: str
    note: str = ""

    def active(self, today: str) -> bool:
        """`today`: ISO date string, injected for determinism."""
        if not self.hold_until:
            return False
        if self.hold_until == "until-released":
            return True
        return self.hold_until >= today


@dataclass
class PlanItem:
    """One thing the uninstaller found, classified."""

    path: Path
    group: str  # GROUP_AA | GROUP_PREEXISTING | GROUP_RESEARCH | GROUP_INSTALL
    size_bytes: int
    origin: str = "aa"
    note: str = ""


@dataclass
class UninstallPlan:
    """Everything `execute()` will act on, produced by `build_plan()`."""

    run_mode: str
    data_root: Path
    install_root: Path | None
    items: list[PlanItem]
    research_items: list[PlanItem]
    running_pids: list[int]
    hold: RetentionHold | None
    discovery_mode: bool
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ResearchDecision:
    """What to do with research data. `None` = keep in place (never destroy,
    never guess a location)."""

    action: str | None = None  # None | "keep" | "export" | "delete" | "keep-in-place"
    dest: Path | None = None
    fmt: str = "csv"


@dataclass(frozen=True)
class UninstallDecision:
    confirm: bool
    research: ResearchDecision = ResearchDecision()


@dataclass
class Leftover:
    path: str
    reason: str


@dataclass
class UninstallReport:
    """The honest account: removed, kept (with why), failed, leftovers."""

    run_mode: str
    dry_run: bool
    removed: list[str] = field(default_factory=list)
    kept: list[Leftover] = field(default_factory=list)
    failed: list[Leftover] = field(default_factory=list)
    stopped_pids: list[int] = field(default_factory=list)
    scheduled_for_reboot: list[str] = field(default_factory=list)
    research_action: str = "none"
    research_detail: str = ""
    withdrawals_documented_at: str = ""
    leftovers: list[Leftover] = field(default_factory=list)
    promise: str = PROMISE_TEXT

    @property
    def clean(self) -> bool:
        """True when nothing failed and nothing unexpected remains."""
        return not self.failed and not self.leftovers

    def to_json_bytes(self) -> bytes:
        """The machine-readable report, UTF-8, trailing newline."""

        def _default(obj: object) -> str:
            if isinstance(obj, Path):
                return str(obj)
            raise TypeError(type(obj).__name__)

        return (
            json.dumps(asdict(self), indent=2, sort_keys=True, default=_default) + "\n"
        ).encode("utf-8")


__all__ = [
    "DownloadItem",
    "EXTRA_ORDER",
    "GROUP_AA",
    "GROUP_INSTALL",
    "GROUP_PREEXISTING",
    "GROUP_RESEARCH",
    "InstallError",
    "InstallPlan",
    "InstallReport",
    "Leftover",
    "PROMISE_TEXT",
    "PlanItem",
    "ResearchDecision",
    "RetentionHold",
    "UninstallDecision",
    "UninstallPlan",
    "UninstallRefused",
    "UninstallReport",
    "extra_support",
]
