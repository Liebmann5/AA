"""Pure standard-library fail-closed validator for policy dictionaries.

Validates raw policy mappings from OS stores or JSON/plist files against
OPTION_CATALOG value types, bounds, choices, domain/tool/platform rules, and
unknown-key rules without external imports, mutable globals, or direct clock reads.
"""

from __future__ import annotations

import difflib
import ipaddress
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Mapping
from urllib.parse import urlparse

from auto_apply.domain.options.catalog import (
    OPTION_CATALOG_BY_KEY,
    build_policy_schema_keys,
)
from auto_apply.domain.options.models import (
    OptionSpec,
    PolicySchemaError,
    PolicySyntaxError,
    UnknownPolicyKeyRecord,
)

_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "$schema",
        "allow_unknown_future_keys",
        "config_overrides",
        "created_at",
        "created_by",
        "enforcement_tier",
        "policy_source",
        "policy_version",
    }
)

_BOOL_POLICY_KEYS: frozenset[str] = frozenset(
    {
        "allow_audit_discovery",
        "allow_custom_browser_binaries",
        "allow_debug_unredacted_console",
        "allow_environment_overrides",
        "allow_plaintext_export",
        "disable_research_collection",
        "force_headless",
        "force_humanization",
        "force_respect_robots_txt",
    }
)

_INT_POLICY_KEYS: frozenset[str] = frozenset(
    {
        "daily_application_limit",
        "max_applications_per_session",
    }
)

_FLOAT_POLICY_KEYS: frozenset[str] = frozenset(
    {
        "max_external_spending_cap_usd",
        "min_action_delay_seconds",
    }
)

_LIST_STR_POLICY_KEYS: frozenset[str] = frozenset(
    {
        "allowed_browsers",
        "allowed_domains",
        "blocked_domains",
        "blocked_tools",
        "search_platforms",
    }
)

VALID_BROWSER_NAMES: frozenset[str] = frozenset(
    {"chrome", "chromium", "edge", "firefox", "safari", "webkit"}
)
_KNOWN_BROWSER_NAMES: frozenset[str] = VALID_BROWSER_NAMES

VALID_FRAMEWORK_NAMES: frozenset[str] = frozenset(
    {"camoufox", "playwright", "selenium"}
)

VALID_BLOCKABLE_TOOLS: frozenset[str] = frozenset(
    {
        "camoufox",
        "gpt4all",
        "playwright",
        "selenium",
        "spacy",
        "undetected_chromedriver",
    }
)

VALID_AUTOMATABLE_PLATFORMS: frozenset[str] = frozenset(
    {
        "ashby",
        "greenhouse",
        "jobvite",
        "lever",
        "smartrecruiters",
        "workable",
        "workday",
    }
)

KNOWN_UNVERIFIED_PLATFORMS: frozenset[str] = frozenset(
    {
        "adp",
        "bamboohr",
        "careers_page",
        "catsone",
        "comeet",
        "crelate",
        "dayforce",
        "dover",
        "eightfold",
        "freshteam",
        "gohire",
        "gusto",
        "homerun",
        "icims",
        "jazzhr",
        "jobscore",
        "keka",
        "loxo",
        "oasisrecruit",
        "paylocity",
        "pinpointhq",
        "recruitee",
        "recruiterflow",
        "rippling",
        "saashr",
        "taleo",
        "zohorecruit",
    }
)

_VALID_MOTION_PROFILES: frozenset[str] = frozenset({"instant", "human", "careful"})
_VALID_ROBOTS_MODES: frozenset[str] = frozenset(
    {"compliant", "respectful", "user-directed", "custom"}
)

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


@dataclass(frozen=True)
class ValidatedPolicyMapping:
    """Immutable validated policy fields and any stripped unknown-key records."""

    cleaned_fields: Mapping[str, Any]
    policy: SimpleNamespace
    ignored_unknown_keys: tuple[UnknownPolicyKeyRecord, ...]


def _is_valid_dns_hostname(host: str) -> bool:
    if not host or len(host) > 253:
        return False
    if host == "localhost":
        return True
    if "." not in host:
        return False
    labels = host.split(".")
    if labels[-1].isdigit():
        return False
    return all(bool(_DNS_LABEL_RE.match(lbl)) for lbl in labels)


def _validate_domain_rule_entry(
    raw_entry: str,
    *,
    field_label: str,
    policy_source: str,
) -> str:
    """Validate one bare hostname or IP rule for allowed_domains / blocked_domains.

    Malformed domain patterns (wildcards like '*.lever.co' or URLs like
    'https://lever.co/jobs') are never valid in any version and would match
    nothing at runtime, so they always raise PolicySchemaError regardless of
    allow_unknown_future_keys.
    """
    raw = raw_entry.strip()
    if not raw:
        raise PolicySchemaError(
            f"Empty domain rule in {field_label} ({policy_source}): expected a bare "
            "hostname such as 'lever.co'",
            policy_source=policy_source,
        )

    if "://" in raw:
        suggested = (urlparse(raw).hostname or "").strip().lower().lstrip("*.").strip(".")
        hint = f" — write {suggested!r} instead" if _is_valid_dns_hostname(suggested) else ""
        raise PolicySchemaError(
            f"Invalid domain rule {raw_entry!r} in {field_label} ({policy_source}): "
            f"domain rules match bare hostnames without URL scheme, port, or path{hint}",
            policy_source=policy_source,
        )

    if "*" in raw:
        cand = raw.lower()
        while cand.startswith("*.") or cand.startswith("."):
            cand = cand[2:] if cand.startswith("*.") else cand[1:]
        cand = cand.split("/", 1)[0].split(":", 1)[0].strip(".")
        hint = f" — write {cand!r} instead" if _is_valid_dns_hostname(cand) else ""
        raise PolicySchemaError(
            f"Invalid domain rule {raw_entry!r} in {field_label} ({policy_source}): "
            "wildcard prefixes ('*.') are not used because bare domain rules match "
            f"the domain and all subdomains automatically{hint}",
            policy_source=policy_source,
        )

    if any(ch in raw for ch in ("/", "?", "#", "@", "\\")) or any(
        ch.isspace() for ch in raw
    ):
        cand_url = (urlparse(f"https://{raw}").hostname or "").strip().lower().strip(".")
        hint = f" — write {cand_url!r} instead" if _is_valid_dns_hostname(cand_url) else ""
        raise PolicySchemaError(
            f"Invalid domain rule {raw_entry!r} in {field_label} ({policy_source}): "
            f"expected a bare hostname without path, query, credentials, or spaces{hint}",
            policy_source=policy_source,
        )

    if raw.startswith(".") or raw.endswith("."):
        cand_dot = raw.strip(".").lower()
        hint = f" — write {cand_dot!r} instead" if _is_valid_dns_hostname(cand_dot) else ""
        raise PolicySchemaError(
            f"Invalid domain rule {raw_entry!r} in {field_label} ({policy_source}): "
            f"leading or trailing dots are not permitted{hint}",
            policy_source=policy_source,
        )

    ip_candidate = raw[1:-1] if (raw.startswith("[") and raw.endswith("]")) else raw
    try:
        parsed_ip = ipaddress.ip_address(ip_candidate)
        return str(parsed_ip).lower()
    except ValueError:
        pass

    if ":" in raw:
        host_part = raw.split(":", 1)[0].strip().lower()
        hint = f" — write {host_part!r} instead" if _is_valid_dns_hostname(host_part) else ""
        raise PolicySchemaError(
            f"Invalid domain rule {raw_entry!r} in {field_label} ({policy_source}): "
            f"domain rules match hostnames without ports{hint}",
            policy_source=policy_source,
        )

    lowered = raw.lower()
    if not _is_valid_dns_hostname(lowered):
        raise PolicySchemaError(
            f"Invalid domain rule {raw_entry!r} in {field_label} ({policy_source}): "
            "expected a valid bare domain such as 'lever.co' or 'jobs.lever.co'",
            policy_source=policy_source,
        )
    return lowered


def _validate_vocabulary_items(
    items: Sequence[str],
    *,
    valid_set: frozenset[str],
    field_label: str,
    vocab_noun: str,
    allow_unknown: bool,
    policy_source: str,
    unknown_out: list[UnknownPolicyKeyRecord],
    known_unverified: frozenset[str] = frozenset(),
    forbid_all_stripped_when_non_empty: bool = False,
) -> list[str]:
    valid_sorted = sorted(valid_set)
    accepted: list[str] = []
    for raw_item in items:
        norm = raw_item.strip().lower()
        if norm in valid_set:
            accepted.append(norm)
            continue

        if allow_unknown and norm not in known_unverified:
            unknown_out.append(
                UnknownPolicyKeyRecord(
                    key=f"{field_label}[{raw_item!r}]",
                    policy_source=policy_source,
                )
            )
            continue

        if norm in known_unverified:
            raise PolicySchemaError(
                f"Unverified {vocab_noun} {raw_item!r} in {field_label} ({policy_source}): "
                f"{raw_item!r} is registered as 'unverified' and cannot be planned by "
                f"automated search. Valid automatable {vocab_noun}s: {valid_sorted}",
                policy_source=policy_source,
            )

        close = difflib.get_close_matches(
            norm.replace("-", "_"),
            valid_sorted,
            n=1,
            cutoff=0.6,
        ) or difflib.get_close_matches(norm, valid_sorted, n=1, cutoff=0.6)
        hint = f" — did you mean {close[0]!r}?" if close else ""
        raise PolicySchemaError(
            f"Unknown {vocab_noun} {raw_item!r} in {field_label} ({policy_source}){hint}. "
            f"Valid {vocab_noun}s: {valid_sorted}",
            policy_source=policy_source,
        )

    if forbid_all_stripped_when_non_empty and items and not accepted:
        raise PolicySchemaError(
            f"No valid {vocab_noun} remained in {field_label} ({policy_source}) after "
            f"ignoring unknown entries {list(items)!r}. Valid {vocab_noun}s: {valid_sorted}",
            policy_source=policy_source,
        )
    return accepted


def _validate_option_value(
    spec: OptionSpec,
    value: Any,
    *,
    field_label: str,
    policy_source: str,
    allow_unknown: bool = False,
    unknown_out: list[UnknownPolicyKeyRecord] | None = None,
) -> Any:
    kind = spec.value_kind
    if kind == "bool":
        if not isinstance(value, bool):
            raise PolicySchemaError(
                f"Invalid type for {field_label} in {policy_source}: expected bool, "
                f"got {type(value).__name__}",
                policy_source=policy_source,
            )
        val_out: Any = value
    elif kind == "int":
        if not isinstance(value, int) or isinstance(value, bool):
            raise PolicySchemaError(
                f"Invalid type for {field_label} in {policy_source}: expected int "
                f"(not bool), got {type(value).__name__}",
                policy_source=policy_source,
            )
        val_out = value
    elif kind == "float":
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
        ):
            raise PolicySchemaError(
                f"Invalid type for {field_label} in {policy_source}: expected finite "
                f"number, got {type(value).__name__}",
                policy_source=policy_source,
            )
        val_out = float(value)
    elif kind == "str":
        if not isinstance(value, str):
            raise PolicySchemaError(
                f"Invalid type for {field_label} in {policy_source}: expected str, "
                f"got {type(value).__name__}",
                policy_source=policy_source,
            )
        val_out = value
    elif kind == "list_str":
        if not isinstance(value, (list, tuple)) or any(
            not isinstance(item, str) or not item.strip() for item in value
        ):
            raise PolicySchemaError(
                f"Invalid {field_label} in {policy_source}: expected list of non-empty strings",
                policy_source=policy_source,
            )
        str_items = [str(item).strip() for item in value]
        unk_sink = unknown_out if unknown_out is not None else []
        if spec.key in {"policy.allowed_domains", "policy.blocked_domains"}:
            val_out = [
                _validate_domain_rule_entry(
                    item,
                    field_label=field_label,
                    policy_source=policy_source,
                )
                for item in str_items
            ]
        elif spec.key == "policy.blocked_tools":
            val_out = _validate_vocabulary_items(
                str_items,
                valid_set=VALID_BLOCKABLE_TOOLS,
                field_label=field_label,
                vocab_noun="tool",
                allow_unknown=allow_unknown,
                policy_source=policy_source,
                unknown_out=unk_sink,
            )
        elif spec.key == "preferred_browser_order":
            val_out = _validate_vocabulary_items(
                str_items,
                valid_set=VALID_BROWSER_NAMES,
                field_label=field_label,
                vocab_noun="browser",
                allow_unknown=allow_unknown,
                policy_source=policy_source,
                unknown_out=unk_sink,
            )
        elif spec.key == "framework_order":
            val_out = _validate_vocabulary_items(
                str_items,
                valid_set=VALID_FRAMEWORK_NAMES,
                field_label=field_label,
                vocab_noun="framework",
                allow_unknown=allow_unknown,
                policy_source=policy_source,
                unknown_out=unk_sink,
            )
        elif spec.key == "discovery.ats_platforms":
            val_out = _validate_vocabulary_items(
                str_items,
                valid_set=VALID_AUTOMATABLE_PLATFORMS,
                field_label=field_label,
                vocab_noun="platform",
                allow_unknown=allow_unknown,
                policy_source=policy_source,
                unknown_out=unk_sink,
                known_unverified=KNOWN_UNVERIFIED_PLATFORMS,
                forbid_all_stripped_when_non_empty=True,
            )
        else:
            val_out = str_items
    elif kind == "list_float":
        if not isinstance(value, (list, tuple)) or any(
            not isinstance(item, (int, float)) or isinstance(item, bool)
            for item in value
        ):
            raise PolicySchemaError(
                f"Invalid type for {field_label} in {policy_source}: expected list[float]",
                policy_source=policy_source,
            )
        val_out = [float(item) for item in value]
    elif kind == "mapping":
        if not isinstance(value, Mapping):
            raise PolicySchemaError(
                f"Invalid type for {field_label} in {policy_source}: expected mapping",
                policy_source=policy_source,
            )
        val_out = dict(value)
    else:
        val_out = value

    if spec.choices is not None and val_out not in spec.choices:
        raise PolicySchemaError(
            f"Invalid value {val_out!r} for {field_label} in {policy_source}: "
            f"must be one of {list(spec.choices)}",
            policy_source=policy_source,
        )
    if isinstance(val_out, (int, float)) and not isinstance(val_out, bool):
        if spec.min_value is not None and float(val_out) < spec.min_value:
            raise PolicySchemaError(
                f"Out-of-range value {val_out!r} for {field_label} in {policy_source}: "
                f"minimum is {spec.min_value}",
                policy_source=policy_source,
            )
        if spec.max_value is not None and float(val_out) > spec.max_value:
            raise PolicySchemaError(
                f"Out-of-range value {val_out!r} for {field_label} in {policy_source}: "
                f"maximum is {spec.max_value}",
                policy_source=policy_source,
            )
    return val_out


def _validate_config_overrides(
    prefix: str,
    raw_map: Mapping[str, Any],
    *,
    allow_unknown: bool,
    policy_source: str,
    unknown_out: list[UnknownPolicyKeyRecord],
) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for k, v in raw_map.items():
        if not isinstance(k, str) or not k.strip():
            raise PolicySchemaError(
                f"Invalid non-string key inside config_overrides in {policy_source}",
                policy_source=policy_source,
            )
        dotted = f"{prefix}.{k}" if prefix else k
        if dotted in OPTION_CATALOG_BY_KEY:
            spec = OPTION_CATALOG_BY_KEY[dotted]
            cleaned[k] = _validate_option_value(
                spec,
                v,
                field_label=f"config_overrides.{dotted}",
                policy_source=policy_source,
                allow_unknown=allow_unknown,
                unknown_out=unknown_out,
            )
        elif isinstance(v, Mapping) and any(
            opt_key.startswith(f"{dotted}.") for opt_key in OPTION_CATALOG_BY_KEY
        ):
            sub = _validate_config_overrides(
                dotted,
                v,
                allow_unknown=allow_unknown,
                policy_source=policy_source,
                unknown_out=unknown_out,
            )
            if sub:
                cleaned[k] = sub
        else:
            if not allow_unknown:
                raise PolicySchemaError(
                    f"Unknown option key 'config_overrides.{dotted}' in {policy_source} "
                    "(allow_unknown_future_keys is False (default))",
                    policy_source=policy_source,
                )
            unknown_out.append(
                UnknownPolicyKeyRecord(
                    key=f"config_overrides.{dotted}",
                    policy_source=policy_source,
                )
            )
    return cleaned


def validate_policy_mapping(
    raw_data: Any,
    *,
    enforcement_tier: str,
    policy_source: str,
) -> ValidatedPolicyMapping:
    """Validate a raw policy dictionary fail-closed against OPTION_CATALOG.

    Incoming ``policy_source`` inside ``raw_data`` is unconditionally ignored so
    no policy file can spoof another store's provenance.
    """
    if not isinstance(raw_data, Mapping):
        raise PolicySyntaxError(
            f"Policy root in {policy_source} must be a JSON/plist object, "
            f"got {type(raw_data).__name__}",
            policy_source=policy_source,
        )

    raw_allow_unk = raw_data.get("allow_unknown_future_keys", False)
    if not isinstance(raw_allow_unk, bool):
        raise PolicySchemaError(
            f"Invalid type for allow_unknown_future_keys in {policy_source}: "
            f"expected bool, got {type(raw_allow_unk).__name__}",
            policy_source=policy_source,
        )
    allow_unknown: bool = raw_allow_unk

    schema_keys = build_policy_schema_keys()
    known_keys = schema_keys | _METADATA_KEYS

    ignored_unknown: list[UnknownPolicyKeyRecord] = []
    cleaned: dict[str, Any] = {
        "allow_unknown_future_keys": allow_unknown,
        "enforcement_tier": enforcement_tier,
        "policy_source": policy_source,
    }

    for key, val in raw_data.items():
        if not isinstance(key, str):
            raise PolicySchemaError(
                f"Policy key {key!r} in {policy_source} must be a string",
                policy_source=policy_source,
            )
        if key in {"$schema", "policy_source", "enforcement_tier", "allow_unknown_future_keys"}:
            continue
        if key not in known_keys:
            if not allow_unknown:
                raise PolicySchemaError(
                    f"Unknown policy key {key!r} in {policy_source} "
                    "(allow_unknown_future_keys is False (default))",
                    policy_source=policy_source,
                )
            ignored_unknown.append(
                UnknownPolicyKeyRecord(key=key, policy_source=policy_source)
            )
            continue

        if key in {"created_at", "created_by", "policy_version"}:
            if val is not None and not isinstance(val, str):
                raise PolicySchemaError(
                    f"Metadata field {key!r} in {policy_source} must be a string",
                    policy_source=policy_source,
                )
            if val is not None:
                cleaned[key] = val
            continue

        if key == "config_overrides":
            if val is None:
                cleaned["config_overrides"] = {}
                continue
            if not isinstance(val, Mapping):
                raise PolicySchemaError(
                    f"config_overrides in {policy_source} must be an object/mapping",
                    policy_source=policy_source,
                )
            cleaned["config_overrides"] = _validate_config_overrides(
                "",
                val,
                allow_unknown=allow_unknown,
                policy_source=policy_source,
                unknown_out=ignored_unknown,
            )
            continue

        if val is None:
            cleaned[key] = None
            continue

        if key in _BOOL_POLICY_KEYS:
            if not isinstance(val, bool):
                raise PolicySchemaError(
                    f"Invalid type for {key!r} in {policy_source}: expected bool, "
                    f"got {type(val).__name__}",
                    policy_source=policy_source,
                )
            cleaned[key] = val
        elif key in _INT_POLICY_KEYS:
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise PolicySchemaError(
                    f"Invalid value for {key!r} in {policy_source}: expected non-negative int "
                    f"(not bool), got {val!r}",
                    policy_source=policy_source,
                )
            cleaned[key] = val
        elif key in _FLOAT_POLICY_KEYS:
            if (
                not isinstance(val, (int, float))
                or isinstance(val, bool)
                or not math.isfinite(float(val))
                or float(val) < 0.0
            ):
                raise PolicySchemaError(
                    f"Invalid value for {key!r} in {policy_source}: expected non-negative "
                    f"number, got {val!r}",
                    policy_source=policy_source,
                )
            cleaned[key] = float(val)
        elif key == "motion_profile":
            if not isinstance(val, str) or val not in _VALID_MOTION_PROFILES:
                raise PolicySchemaError(
                    f"Invalid motion_profile {val!r} in {policy_source}: "
                    f"must be one of {sorted(_VALID_MOTION_PROFILES)}",
                    policy_source=policy_source,
                )
            cleaned[key] = val
        elif key == "robots_mode":
            if not isinstance(val, str) or val not in _VALID_ROBOTS_MODES:
                raise PolicySchemaError(
                    f"Invalid robots_mode {val!r} in {policy_source}: "
                    f"must be one of {sorted(_VALID_ROBOTS_MODES)}",
                    policy_source=policy_source,
                )
            cleaned[key] = val
        elif key in _LIST_STR_POLICY_KEYS:
            if not isinstance(val, (list, tuple)) or any(
                not isinstance(item, str) or not item.strip() for item in val
            ):
                raise PolicySchemaError(
                    f"Invalid {key!r} in {policy_source}: expected non-empty strings in list",
                    policy_source=policy_source,
                )
            str_items = [item.strip() for item in val]
            if key in {"allowed_domains", "blocked_domains"}:
                cleaned[key] = [
                    _validate_domain_rule_entry(
                        item,
                        field_label=key,
                        policy_source=policy_source,
                    )
                    for item in str_items
                ]
            elif key == "allowed_browsers":
                cleaned[key] = _validate_vocabulary_items(
                    str_items,
                    valid_set=VALID_BROWSER_NAMES,
                    field_label=key,
                    vocab_noun="browser",
                    allow_unknown=allow_unknown,
                    policy_source=policy_source,
                    unknown_out=ignored_unknown,
                )
            elif key == "blocked_tools":
                cleaned[key] = _validate_vocabulary_items(
                    str_items,
                    valid_set=VALID_BLOCKABLE_TOOLS,
                    field_label=key,
                    vocab_noun="tool",
                    allow_unknown=allow_unknown,
                    policy_source=policy_source,
                    unknown_out=ignored_unknown,
                )
            elif key == "search_platforms":
                cleaned[key] = _validate_vocabulary_items(
                    str_items,
                    valid_set=VALID_AUTOMATABLE_PLATFORMS,
                    field_label=key,
                    vocab_noun="platform",
                    allow_unknown=allow_unknown,
                    policy_source=policy_source,
                    unknown_out=ignored_unknown,
                    known_unverified=KNOWN_UNVERIFIED_PLATFORMS,
                    forbid_all_stripped_when_non_empty=True,
                )
            else:
                cleaned[key] = str_items

    view_defaults: dict[str, Any] = {k: None for k in schema_keys}
    view_defaults["config_overrides"] = {}
    view_defaults["policy_version"] = "1.0.0"
    view_defaults.update(cleaned)
    policy_view = SimpleNamespace(**view_defaults)
    return ValidatedPolicyMapping(
        cleaned_fields=cleaned,
        policy=policy_view,
        ignored_unknown_keys=tuple(ignored_unknown),
    )


__all__ = (
    "KNOWN_UNVERIFIED_PLATFORMS",
    "VALID_AUTOMATABLE_PLATFORMS",
    "VALID_BLOCKABLE_TOOLS",
    "VALID_BROWSER_NAMES",
    "VALID_FRAMEWORK_NAMES",
    "ValidatedPolicyMapping",
    "validate_policy_mapping",
)
