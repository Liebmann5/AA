"""Shared multilingual vocabulary and text-folding/matching logic.

Moved from ``domain/applications/`` because Discovery, Vetting, and
Applications all share one language data source (ADR-025).
"""

from __future__ import annotations

from auto_apply.domain.language.lexicon import (
    FIELD_TYPES,
    LANGUAGE_ALIASES,
    LEXICON,
    LEXICON_VERSION,
    NUMBER_WORDS,
    PERMISSIVE_CLASSES,
    REVIEW,
    SAFETY_CLASSES,
    SCRIPT_LANGUAGES,
)
from auto_apply.domain.language.matching import (
    UNSPACED_SCRIPTS,
    LanguageContext,
    best_class,
    field_type_of,
    fold,
    is_decline,
    is_placeholder,
    polar_word,
    polarity,
    primary_tag,
    resolve,
    says,
    script_of,
    step_position,
    which,
)

__all__ = [
    "FIELD_TYPES",
    "LANGUAGE_ALIASES",
    "LEXICON",
    "LEXICON_VERSION",
    "NUMBER_WORDS",
    "PERMISSIVE_CLASSES",
    "REVIEW",
    "SAFETY_CLASSES",
    "SCRIPT_LANGUAGES",
    "UNSPACED_SCRIPTS",
    "LanguageContext",
    "best_class",
    "field_type_of",
    "fold",
    "is_decline",
    "is_placeholder",
    "polar_word",
    "polarity",
    "primary_tag",
    "resolve",
    "says",
    "script_of",
    "step_position",
    "which",
]
