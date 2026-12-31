"""Deterministic enterprise policy template generator derived from OPTION_CATALOG.

Generates byte-identical JSON Schema, Windows Group Policy ADMX/ADML, and macOS
MDM .mobileconfig templates using only Python's standard library, zero clock
reads, and deterministic UUIDv5 identifiers. Planned locks (whose runtime
consumers are not yet active) are marked deprecated/planned in JSON Schema and
excluded from active GPO and MDM enforcement templates.
"""

from __future__ import annotations

import json
import plistlib
import uuid
from types import MappingProxyType
from typing import Any, Mapping
from xml.sax.saxutils import escape as xml_escape

from auto_apply.domain.options.catalog import OPTION_CATALOG
from auto_apply.domain.options.models import OptionSpec

_BUNDLE_ID: str = "org.autoapply.AutoApply"
_UUID_NAMESPACE: uuid.UUID = uuid.uuid5(uuid.NAMESPACE_DNS, _BUNDLE_ID)

# Explicit policy-key value kinds where the policy field shape differs from the
# underlying option value_kind (e.g. min_action_delay_seconds is float seconds
# while min_action_delay_ms is int milliseconds; blocked_tools is list_str).
_POLICY_KEY_KIND_OVERRIDES: Mapping[str, str] = MappingProxyType(
    {
        "allowed_browsers": "list_str",
        "allowed_domains": "list_str",
        "blocked_domains": "list_str",
        "blocked_tools": "list_str",
        "search_platforms": "list_str",
        "min_action_delay_seconds": "float",
        "max_external_spending_cap_usd": "float",
        "disable_research_collection": "bool",
        "force_headless": "bool",
        "force_humanization": "bool",
        "force_respect_robots_txt": "bool",
    }
)

_MCX_SAMPLE_VALUES: Mapping[str, Any] = MappingProxyType(
    {
        "allowed_browsers": ("chrome", "firefox", "edge"),
        "blocked_tools": (),
        "max_applications_per_session": 25,
        "daily_application_limit": 50,
        "force_headless": False,
        "force_humanization": True,
        "min_action_delay_seconds": 0.5,
        "allowed_domains": (),
        "blocked_domains": (),
        "motion_profile": "human",
        "search_platforms": (),
        "disable_research_collection": True,
        "allow_environment_overrides": False,
        "allow_custom_browser_binaries": False,
        "allow_debug_unredacted_console": False,
        "allow_plaintext_export": False,
        "allow_audit_discovery": False,
    }
)


def _group_lockable_specs_by_policy_key() -> tuple[dict[str, OptionSpec], dict[str, OptionSpec]]:
    active: dict[str, OptionSpec] = {}
    planned: dict[str, OptionSpec] = {}
    for spec in OPTION_CATALOG:
        if not spec.lockable or spec.policy_key is None:
            continue
        pkey = spec.policy_key
        if spec.status == "active":
            active.setdefault(pkey, spec)
        else:
            if pkey not in active:
                planned.setdefault(pkey, spec)
    for k in list(planned):
        if k in active:
            planned.pop(k, None)
    return active, planned


def _policy_value_kind(policy_key: str, spec: OptionSpec) -> str:
    return _POLICY_KEY_KIND_OVERRIDES.get(policy_key, spec.value_kind)


def _json_schema_for_policy_key(
    policy_key: str,
    spec: OptionSpec,
    *,
    is_planned: bool,
) -> dict[str, Any]:
    kind = _policy_value_kind(policy_key, spec)
    desc_prefix = "[PLANNED — not enforced at runtime] " if is_planned else ""
    description = (
        f"{desc_prefix}Governs option '{spec.key}' ({spec.format_default_label()}). "
        f"{spec.default_safety_reason}"
    )
    entry: dict[str, Any] = {"description": description}
    if is_planned:
        entry["deprecated"] = True

    if kind == "bool":
        entry["type"] = ["boolean", "null"]
    elif kind == "int":
        entry["type"] = ["integer", "null"]
        entry["minimum"] = 0
    elif kind == "float":
        entry["type"] = ["number", "null"]
        entry["minimum"] = 0.0
    elif kind == "str":
        entry["type"] = ["string", "null"]
        if spec.choices is not None:
            entry["enum"] = [*list(spec.choices), None]
    elif kind == "list_str":
        entry["type"] = ["array", "null"]
        entry["items"] = {"type": "string", "minLength": 1}
    else:
        entry["type"] = ["object", "null"]
    return entry


def render_policies_json_schema() -> str:
    """Render JSON Schema Draft 2020-12 for policies.json / aa_policy.json."""
    active, planned = _group_lockable_specs_by_policy_key()
    properties: dict[str, Any] = {
        "$schema": {
            "type": "string",
            "description": "Optional JSON Schema URI reference.",
        },
        "allow_unknown_future_keys": {
            "type": "boolean",
            "default": False,
            "description": (
                "Safest default: False (default). When False, any unknown policy key "
                "halts startup with exit code 78 so typos never fail open."
            ),
        },
        "enforcement_tier": {
            "type": "string",
            "enum": ["mandatory", "recommended"],
            "description": (
                "Effective enforcement tier is verified by AutoApply from OS store "
                "permissions at load time; files may opt down to 'recommended'."
            ),
        },
        "policy_version": {
            "type": "string",
            "default": "1.0.0",
            "description": "Schema version tag for administrator audit records.",
        },
        "created_at": {"type": ["string", "null"]},
        "created_by": {"type": ["string", "null"]},
        "config_overrides": {
            "type": "object",
            "description": "Optional dotted/nested overrides validated against OPTION_CATALOG.",
        },
    }
    for pkey in sorted(active):
        properties[pkey] = _json_schema_for_policy_key(pkey, active[pkey], is_planned=False)
    for pkey in sorted(planned):
        properties[pkey] = _json_schema_for_policy_key(pkey, planned[pkey], is_planned=True)

    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://github.com/Liebmann5/AA/schemas/policies.schema.json",
        "title": "AutoApply Administrator Policy Schema",
        "description": (
            "Validated fail-closed policy schema generated from OPTION_CATALOG. "
            "Mandatory stores: Windows HKLM\\SOFTWARE\\Policies\\AutoApply, macOS "
            "/Library/Managed Preferences/org.autoapply.AutoApply.plist or "
            "/Library/Application Support/AutoApply/policies/policies.json, and "
            "Linux /etc/auto_apply/policies/policies.json."
        ),
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
    }
    return json.dumps(schema, indent=2, sort_keys=False) + "\n"


def render_windows_admx_and_adml() -> tuple[str, str]:
    """Render deterministic Windows Group Policy AutoApply.admx and en-US/AutoApply.adml."""
    active, _ = _group_lockable_specs_by_policy_key()
    reg_key = r"SOFTWARE\Policies\AutoApply"

    admx_lines: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<policyDefinitions xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'revision="1.0" schemaVersion="1.0" '
        'xmlns="http://schemas.microsoft.com/GroupPolicy/2006/07/PolicyDefinitions">',
        "  <policyNamespaces>",
        '    <target prefix="autoapply" namespace="AutoApply.Policies.AutoApply" />',
        '    <using prefix="windows" namespace="Microsoft.Policies.Windows" />',
        "  </policyNamespaces>",
        '  <resources minRequiredRevision="1.0" />',
        "  <categories>",
        '    <category name="AutoApplyCategory" displayName="$(string.AutoApplyCategory)" />',
        "  </categories>",
        "  <policies>",
    ]

    adml_string_lines: list[str] = [
        '      <string id="AutoApplyCategory">AutoApply</string>',
        '      <string id="SupportedOnWindows">Windows 10 / Windows Server 2019 or later</string>',
    ]
    adml_presentation_lines: list[str] = []

    for pkey in sorted(active):
        spec = active[pkey]
        kind = _policy_value_kind(pkey, spec)
        explain = xml_escape(
            f"Option {spec.key} — safest default: {spec.format_default_label()}. "
            f"{spec.default_safety_reason}"
        )
        adml_string_lines.append(f'      <string id="{pkey}">{xml_escape(pkey)}</string>')
        adml_string_lines.append(f'      <string id="{pkey}_Explain">{explain}</string>')

        if kind == "bool":
            admx_lines.extend(
                [
                    f'    <policy name="{pkey}" class="Machine" '
                    f'displayName="$(string.{pkey})" explainText="$(string.{pkey}_Explain)" '
                    f'key="{reg_key}" valueName="{pkey}">',
                    '      <parentCategory ref="AutoApplyCategory" />',
                    '      <supportedOn ref="windows:SUPPORTED_Windows10" />',
                    "      <enabledValue><decimal value=\"1\" /></enabledValue>",
                    "      <disabledValue><decimal value=\"0\" /></disabledValue>",
                    "    </policy>",
                ]
            )
        elif kind == "int":
            admx_lines.extend(
                [
                    f'    <policy name="{pkey}" class="Machine" '
                    f'displayName="$(string.{pkey})" explainText="$(string.{pkey}_Explain)" '
                    f'presentation="$(presentation.{pkey}_Pres)" key="{reg_key}">',
                    '      <parentCategory ref="AutoApplyCategory" />',
                    '      <supportedOn ref="windows:SUPPORTED_Windows10" />',
                    "      <elements>",
                    f'        <decimal id="{pkey}_Elem" valueName="{pkey}" minValue="0" maxValue="100000" />',
                    "      </elements>",
                    "    </policy>",
                ]
            )
            adml_presentation_lines.extend(
                [
                    f'      <presentation id="{pkey}_Pres">',
                    f'        <decimalTextBox refId="{pkey}_Elem">{xml_escape(pkey)}</decimalTextBox>',
                    "      </presentation>",
                ]
            )
        elif kind in {"float", "str"}:
            admx_lines.extend(
                [
                    f'    <policy name="{pkey}" class="Machine" '
                    f'displayName="$(string.{pkey})" explainText="$(string.{pkey}_Explain)" '
                    f'presentation="$(presentation.{pkey}_Pres)" key="{reg_key}">',
                    '      <parentCategory ref="AutoApplyCategory" />',
                    '      <supportedOn ref="windows:SUPPORTED_Windows10" />',
                    "      <elements>",
                    f'        <text id="{pkey}_Elem" valueName="{pkey}" required="true" />',
                    "      </elements>",
                    "    </policy>",
                ]
            )
            adml_presentation_lines.extend(
                [
                    f'      <presentation id="{pkey}_Pres">',
                    f'        <textBox refId="{pkey}_Elem"><label>{xml_escape(pkey)}</label></textBox>',
                    "      </presentation>",
                ]
            )
        elif kind == "list_str":
            admx_lines.extend(
                [
                    f'    <policy name="{pkey}" class="Machine" '
                    f'displayName="$(string.{pkey})" explainText="$(string.{pkey}_Explain)" '
                    f'presentation="$(presentation.{pkey}_Pres)" key="{reg_key}">',
                    '      <parentCategory ref="AutoApplyCategory" />',
                    '      <supportedOn ref="windows:SUPPORTED_Windows10" />',
                    "      <elements>",
                    f'        <list id="{pkey}_Elem" key="{reg_key}\\{pkey}" valuePrefix="" />',
                    "      </elements>",
                    "    </policy>",
                ]
            )
            adml_presentation_lines.extend(
                [
                    f'      <presentation id="{pkey}_Pres">',
                    f'        <listBox refId="{pkey}_Elem">{xml_escape(pkey)}</listBox>',
                    "      </presentation>",
                ]
            )

    admx_lines.extend(
        [
            "  </policies>",
            "</policyDefinitions>",
        ]
    )

    adml_lines: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<policyDefinitionResources xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'revision="1.0" schemaVersion="1.0" '
        'xmlns="http://schemas.microsoft.com/GroupPolicy/2006/07/PolicyDefinitions">',
        "  <displayName>AutoApply Enterprise Policy Definitions</displayName>",
        "  <description>Generated from AutoApply OPTION_CATALOG (enforced locks only).</description>",
        "  <resources>",
        "    <stringTable>",
        *adml_string_lines,
        "    </stringTable>",
        "    <presentationTable>",
        *adml_presentation_lines,
        "    </presentationTable>",
        "  </resources>",
        "</policyDefinitionResources>",
    ]
    return "\n".join(admx_lines) + "\n", "\n".join(adml_lines) + "\n"


def render_macos_mobileconfig() -> str:
    """Render deterministic macOS MDM .mobileconfig profile (enforced locks only)."""
    active, _ = _group_lockable_specs_by_policy_key()
    mcx_settings: dict[str, Any] = {}
    for pkey in sorted(active):
        val = _MCX_SAMPLE_VALUES.get(pkey)
        if isinstance(val, tuple):
            mcx_settings[pkey] = list(val)
        else:
            mcx_settings[pkey] = val

    outer_uuid = str(uuid.uuid5(_UUID_NAMESPACE, "profile.root.v1")).upper()
    inner_uuid = str(uuid.uuid5(_UUID_NAMESPACE, "payload.mcx.v1")).upper()

    profile_dict: dict[str, Any] = {
        "PayloadContent": [
            {
                "PayloadContent": {
                    _BUNDLE_ID: {
                        "Forced": [
                            {
                                "mcx_preference_settings": mcx_settings,
                            }
                        ]
                    }
                },
                "PayloadDescription": "Enforces active AutoApply workstation policies.",
                "PayloadDisplayName": "AutoApply Managed Preferences",
                "PayloadEnabled": True,
                "PayloadIdentifier": f"{_BUNDLE_ID}.mcx",
                "PayloadType": "com.apple.ManagedClient.preferences",
                "PayloadUUID": inner_uuid,
                "PayloadVersion": 1,
            }
        ],
        "PayloadDescription": (
            "Baseline AutoApply device configuration profile generated from "
            "OPTION_CATALOG (edit mcx_preference_settings before deploying via MDM)."
        ),
        "PayloadDisplayName": "AutoApply Workstation Policy",
        "PayloadIdentifier": f"{_BUNDLE_ID}.policy",
        "PayloadOrganization": "AutoApply",
        "PayloadRemovalDisallowed": True,
        "PayloadScope": "System",
        "PayloadType": "Configuration",
        "PayloadUUID": outer_uuid,
        "PayloadVersion": 1,
    }
    return plistlib.dumps(profile_dict, sort_keys=True).decode("utf-8")


def render_all_policy_templates() -> dict[str, str]:
    """Render all four enterprise policy template files deterministically."""
    admx, adml = render_windows_admx_and_adml()
    return {
        "policies.schema.json": render_policies_json_schema(),
        "AutoApply.admx": admx,
        "en-US/AutoApply.adml": adml,
        "org.autoapply.AutoApply.mobileconfig": render_macos_mobileconfig(),
    }


__all__ = (
    "render_all_policy_templates",
    "render_macos_mobileconfig",
    "render_policies_json_schema",
    "render_windows_admx_and_adml",
)
