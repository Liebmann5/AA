"""Schema-driven UI field descriptors for profile editing.

Derives UI structure from `UserProfile`'s Pydantic v2 JSON schema so that
the GUI and CLI never maintain hardcoded field lists or option enumerations.
Pure domain presentation module: depends strictly on stdlib, Pydantic,
`domain.models.profile`, and `domain.presentation.i18n`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from auto_apply.domain.presentation.i18n import configure_locale, get_text

FieldKind = Literal["text", "number", "select", "multiselect", "path", "bool", "email", "url"]


@dataclass(frozen=True)
class UIField:
    """Descriptor for a single editable profile field."""

    key: str
    label: str
    help: str
    kind: FieldKind
    options: tuple[str, ...] | None
    min: float | None
    max: float | None
    required: bool


_PATH_FIELD_NAMES: frozenset[str] = frozenset({"resume_path", "cover_letter"})

_URL_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "linkedin_url",
        "github_url",
        "portfolio_url",
    }
)


def build_ui_schema(
    profile_cls: type[BaseModel],
    locale: str = "en",
) -> list[UIField]:
    """Build a flat list of `UIField` descriptors from a Pydantic model's JSON schema."""
    configure_locale(language=locale)
    schema = profile_cls.model_json_schema()
    defs = schema.get("$defs", {})

    fields: list[UIField] = []
    _walk_properties(
        properties=schema.get("properties", {}),
        required_set=set(schema.get("required", [])),
        defs=defs,
        prefix="",
        fields=fields,
    )
    return fields


def _walk_properties(
    properties: dict[str, Any],
    required_set: set[str],
    defs: dict[str, Any],
    prefix: str,
    fields: list[UIField],
) -> None:
    for prop_name, prop_schema in properties.items():
        key = f"{prefix}{prop_name}" if prefix else prop_name
        resolved = _resolve_ref(prop_schema, defs)

        if resolved.get("type") == "object" or "$ref" in prop_schema:
            sub_required = set(resolved.get("required", []))
            sub_props = resolved.get("properties", {})
            if sub_props:
                _walk_properties(sub_props, sub_required, defs, f"{key}.", fields)
                continue

        field = _make_field(key, prop_name, prop_schema, resolved, required_set)
        if field is not None:
            fields.append(field)


def _make_field(
    key: str,
    prop_name: str,
    raw_schema: dict[str, Any],
    resolved: dict[str, Any],
    required_set: set[str],
) -> UIField | None:
    kind, options = _classify_field(prop_name, resolved)
    if kind is None:
        return None

    title = resolved.get("title") or raw_schema.get("title") or _snake_to_title(prop_name)
    description = resolved.get("description") or raw_schema.get("description") or ""
    label = _try_get_text(prop_name) or title

    min_val = resolved.get("minimum") or resolved.get("minLength")
    max_val = resolved.get("maximum") or resolved.get("maxLength")

    return UIField(
        key=key,
        label=label,
        help=description,
        kind=kind,
        options=options,
        min=float(min_val) if min_val is not None else None,
        max=float(max_val) if max_val is not None else None,
        required=prop_name in required_set,
    )


def _classify_field(
    prop_name: str,
    schema: dict[str, Any],
) -> tuple[FieldKind | None, tuple[str, ...] | None]:
    if "anyOf" in schema:
        non_null = [s for s in schema["anyOf"] if s.get("type") != "null"]
        if non_null:
            return _classify_field(prop_name, non_null[0])
        return None, None

    schema_type = schema.get("type")
    enum_vals = schema.get("enum")
    fmt = schema.get("format", "")

    if enum_vals:
        return "select", tuple(str(v) for v in enum_vals)

    if schema_type == "array":
        items = schema.get("items", {})
        item_enum = items.get("enum") or (
            items.get("anyOf", [{}])[0].get("enum") if items.get("anyOf") else None
        )
        if item_enum:
            return "multiselect", tuple(str(v) for v in item_enum)
        return "text", None

    if schema_type == "boolean":
        return "bool", None

    if schema_type in ("integer", "number"):
        return "number", None

    if schema_type == "string":
        if prop_name in _PATH_FIELD_NAMES:
            return "path", None
        if prop_name in _URL_FIELD_NAMES or fmt in ("uri", "url"):
            return "url", None
        if fmt == "email":
            return "email", None
        return "text", None

    if schema_type == "object":
        return None, None

    return "text", None


def _resolve_ref(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref", "")
    if ref.startswith("#/$defs/"):
        name = ref.split("/")[-1]
        return defs.get(name, schema)
    return schema


def _snake_to_title(name: str) -> str:
    return name.replace("_", " ").title()


def _try_get_text(key: str) -> str | None:
    for ns in ("wizard", "settings", "profile", "gui"):
        full_key = f"{ns}.field_{key}"
        result = get_text(full_key)
        if result != full_key:
            return result
    return None


ABOUT_YOU_EXTRA_KEYS: tuple[str, ...] = (
    "legal_info.has_work_authorization",
    "legal_info.requires_sponsorship",
    "legal_info.non_compete_agreements",
    "search_preferences.desired_job_titles",
)

DOCUMENTS_TAB_KEYS: frozenset[str] = frozenset(
    {"personal_info.resume_path", "personal_info.cover_letter"}
)


def about_you_field_keys() -> list[str]:
    """Return the schema-driven field keys rendered in the 'About you' tab."""
    keys: list[str] = []
    from auto_apply.domain.models.profile import UserProfile  # noqa: PLC0415

    try:
        schema = build_ui_schema(UserProfile, "en")
    except Exception:
        schema = []
    for field in schema:
        if field.key == "career_summary":
            keys.append(field.key)
        elif field.key.startswith("personal_info."):
            if field.key not in DOCUMENTS_TAB_KEYS:
                keys.append(field.key)
        elif field.key in ABOUT_YOU_EXTRA_KEYS:
            keys.append(field.key)
    return keys
