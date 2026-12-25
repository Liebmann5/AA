"""Driven port for NLP text similarity, NER, and sentence splitting (`NLPEnginePort`).

Allows `TextMatcher` and application workflows to operate identically across
Tier 1 (`SpacyNLPAdapter` when vector-bearing SpaCy models are installed) and
Tier 2 (`RuleBasedNLPAdapter` stdlib `difflib` + regex fallback) without
importing `spacy` inside `application/` or `domain/`.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class NLPEnginePort(Protocol):
    """Contract for progressive-enhancement text similarity and entity extraction."""

    @property
    def engine_type(self) -> str:
        """Active engine tier: `'spacy_lg'`, `'spacy_md'`, or `'basic'`."""
        ...

    @property
    def vectors_verified(self) -> bool:
        """True iff a vector-bearing NLP model passed load-time verification."""
        ...

    @property
    def fallback_reason(self) -> str | None:
        """Reason Tier 2 is active (`'spacy_not_installed'`, `'no_model_installed'`,
        or `'no_vector_bearing_model'`), or None when Tier 1 is active."""
        ...

    def get_similarity(self, text_a: str, text_b: str) -> float:
        """Compute similarity between *text_a* and *text_b* in `[0.0, 1.0]`."""
        ...

    def extract_entities(self, text: str) -> dict[str, list[str]]:
        """Extract `skills`, `locations`, `organizations`, and `experience_years`."""
        ...

    def split_sentences(self, text: str) -> list[str]:
        """Split *text* into non-empty sentence strings."""
        ...

    def load_skills_vocabulary(self, skills: list[str]) -> None:
        """Load *skills* into the engine's phrase matcher when supported."""
        ...


__all__ = ["NLPEnginePort"]
