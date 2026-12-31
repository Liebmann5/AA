"""Pure standard-library CLI and environment option-request parsers.

Translates command-line argument sequences and environment-variable mappings
into typed request objects that PolicyResolver can accept, clamp, or refuse.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class CLIOptionRequest:
    """One explicit command-line option override requested by the caller."""

    flag: str
    option_key: str
    value: Any


@dataclass(frozen=True)
class EnvOptionRequest:
    """One environment-variable option override discovered in a process mapping."""

    env_var: str
    option_key: str
    raw_value: str
    parsed_value: Any
    is_accessibility_hint: bool = False


# Pre-resolver bootstrap or installer/path variables evaluated before session
# option resolution (path roots, install archives, or local research salt).
BOOTSTRAP_PRE_RESOLVER_ENV_VARS: frozenset[str] = frozenset(
    {
        "AA_ARCHIVE_ASSET",
        "AA_BROWSER_PROFILE_DIR",
        "AA_DATA_DIR",
        "AA_GECKO_PROFILE_ROOT",
        "AA_INSTALL_ROOT",
        "AA_MANAGED_ROOT",
        "AA_RELEASE_REPO",
        "AA_RESEARCH_SALT",
        "AA_TEMP_DIR",
    }
)

# Session-scope environment variables routed through PolicyResolver and gated by
# policy.allow_environment_overrides (with AA_SCREEN_READER treated as an
# accessibility accommodation hint unless screen_reader_mode itself is locked).
REGISTERED_ENV_VARS: Mapping[str, str] = MappingProxyType(
    {
        "AA_ALLOW_SYNCED_PROFILE": "storage.allow_synced_profile",
        "AA_BROWSER_BINARY_PATH": "browser.custom_binary_path",
        "AA_CHROMEDRIVER_PATH": "browser.custom_chromedriver_path",
        "AA_FIREFOX_BINARY_PATH": "browser.custom_firefox_binary_path",
        "AA_RANDOM_SEED": "session.random_seed",
        "AA_SCREEN_READER": "accessibility.screen_reader_mode",
        "AUDIT_DISCOVERY": "developer.audit_discovery",
        "GPT4ALL_MODELS_DIR": "gpt4all.models_dir",
    }
)

_TRUTHY_STRINGS: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY_STRINGS: frozenset[str] = frozenset({"0", "false", "no", "off"})


def _parse_bool_str(raw: str) -> bool | None:
    lowered = raw.strip().lower()
    if lowered in _TRUTHY_STRINGS:
        return True
    if lowered in _FALSY_STRINGS:
        return False
    return None


def extract_env_option_requests(
    environ: Mapping[str, str],
) -> tuple[EnvOptionRequest, ...]:
    """Extract active registered environment requests from a mapping."""
    requests: list[EnvOptionRequest] = []
    for env_var, option_key in REGISTERED_ENV_VARS.items():
        raw = environ.get(env_var)
        if raw is None or not raw.strip():
            continue
        stripped = raw.strip()
        parsed: Any = stripped
        is_a11y = env_var == "AA_SCREEN_READER"
        if env_var in {"AA_ALLOW_SYNCED_PROFILE", "AA_SCREEN_READER", "AUDIT_DISCOVERY"}:
            b = _parse_bool_str(stripped)
            if b is None:
                continue
            parsed = b
        elif env_var == "AA_RANDOM_SEED":
            try:
                parsed = int(stripped)
            except ValueError:
                continue
        requests.append(
            EnvOptionRequest(
                env_var=env_var,
                option_key=option_key,
                raw_value=raw,
                parsed_value=parsed,
                is_accessibility_hint=is_a11y,
            )
        )
    return tuple(requests)


def extract_cli_option_requests(argv: Sequence[str]) -> tuple[CLIOptionRequest, ...]:
    """Parse explicit policy-relevant CLI option requests from raw argv tokens."""
    requests: list[CLIOptionRequest] = []
    idx = 0
    total = len(argv)
    while idx < total:
        tok = argv[idx]
        if tok == "--platforms" or tok.startswith("--platforms="):
            if "=" in tok:
                raw_val = tok.split("=", 1)[1]
            elif idx + 1 < total:
                idx += 1
                raw_val = argv[idx]
            else:
                raw_val = ""
            platforms = [p.strip().lower() for p in raw_val.split(",") if p.strip()]
            requests.append(
                CLIOptionRequest(
                    flag="--platforms",
                    option_key="discovery.ats_platforms",
                    value=platforms,
                )
            )
        elif tok == "--seed" or tok.startswith("--seed="):
            if "=" in tok:
                raw_seed = tok.split("=", 1)[1]
            elif idx + 1 < total:
                idx += 1
                raw_seed = argv[idx]
            else:
                raw_seed = ""
            try:
                seed_val: Any = int(raw_seed)
            except ValueError:
                seed_val = raw_seed
            requests.append(
                CLIOptionRequest(
                    flag="--seed",
                    option_key="session.random_seed",
                    value=seed_val,
                )
            )
        elif tok == "--debug":
            requests.append(
                CLIOptionRequest(
                    flag="--debug",
                    option_key="policy.allow_debug_unredacted_console",
                    value=True,
                )
            )
        elif tok == "--portable":
            requests.append(
                CLIOptionRequest(
                    flag="--portable",
                    option_key="policy.allow_environment_overrides",
                    value=True,
                )
            )
        elif tok == "--research":
            requests.append(
                CLIOptionRequest(
                    flag="--research",
                    option_key="enable_research_collection",
                    value=True,
                )
            )
        elif tok == "--audit-discovery":
            requests.append(
                CLIOptionRequest(
                    flag="--audit-discovery",
                    option_key="developer.audit_discovery",
                    value=True,
                )
            )
        elif tok.startswith("--headless="):
            parsed_b = _parse_bool_str(tok.split("=", 1)[1])
            if parsed_b is not None:
                requests.append(
                    CLIOptionRequest(
                        flag=tok,
                        option_key="headless_mode",
                        value=parsed_b,
                    )
                )
        elif tok == "--headless":
            requests.append(
                CLIOptionRequest(
                    flag="--headless",
                    option_key="headless_mode",
                    value=True,
                )
            )
        elif tok == "--no-headless":
            requests.append(
                CLIOptionRequest(
                    flag="--no-headless",
                    option_key="headless_mode",
                    value=False,
                )
            )
        idx += 1
    return tuple(requests)


__all__ = (
    "BOOTSTRAP_PRE_RESOLVER_ENV_VARS",
    "CLIOptionRequest",
    "EnvOptionRequest",
    "REGISTERED_ENV_VARS",
    "extract_cli_option_requests",
    "extract_env_option_requests",
)
