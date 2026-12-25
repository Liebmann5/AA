"""Intelligent text matching and NLP services for Vetting and Application workflows.

Delegates NLP operations through `NLPEnginePort` (`SpacyNLPAdapter` on Tier 1,
`RuleBasedNLPAdapter` stdlib `difflib` on Tier 2) so `application/` imports
zero `spacy` modules directly and carries one production execution path.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from difflib import SequenceMatcher

from auto_apply.domain.ports.nlp_engine_port import NLPEnginePort

logger = logging.getLogger(__name__)

_YEAR_PATTERN = re.compile(
    r"(\d+\+?)\s*(?:to\s*\d+\s*)?years?",
    re.IGNORECASE,
)

_default_nlp_factory: Callable[[bool], NLPEnginePort] | None = None


def set_default_nlp_factory(factory: Callable[[bool], NLPEnginePort] | None) -> None:
    """Register the default `NLPEnginePort` factory wired by `composition_root`."""
    global _default_nlp_factory  # noqa: PLW0603
    _default_nlp_factory = factory


class _StdlibBasicEngine:
    """Stdlib Tier 2 fallback satisfying `NLPEnginePort` structurally when unconfigured."""

    @property
    def engine_type(self) -> str:
        return "basic"

    @property
    def vectors_verified(self) -> bool:
        return False

    @property
    def fallback_reason(self) -> str | None:
        return "spacy_not_installed"

    def get_similarity(self, text_a: str, text_b: str) -> float:
        if not text_a or not text_b:
            return 0.0
        return SequenceMatcher(None, text_a.lower(), text_b.lower()).ratio()

    def extract_entities(self, text: str) -> dict[str, list[str]]:
        return {
            "skills": [],
            "locations": [],
            "organizations": [],
            "experience_years": _YEAR_PATTERN.findall(text),
        }

    def split_sentences(self, text: str) -> list[str]:
        parts = re.split(r"(?<=[.!?])\s+", text)
        return [p.strip() for p in parts if p.strip()]

    def load_skills_vocabulary(self, skills: list[str]) -> None:
        logger.debug("TextMatcher.load_skills_vocabulary: SpaCy unavailable, no-op.")


class TextMatcher:
    """Unified interface for text similarity, entity extraction, and NLP utilities."""

    def __init__(
        self,
        prefer_small: bool = False,
        *,
        nlp_engine: NLPEnginePort | None = None,
    ) -> None:
        if nlp_engine is not None:
            self._engine: NLPEnginePort = nlp_engine
        elif _default_nlp_factory is not None:
            self._engine = _default_nlp_factory(prefer_small)
        else:
            logger.info(
                "TextMatcher: SpaCy not installed - using stdlib difflib (Tier 2)"
            )
            self._engine = _StdlibBasicEngine()

    @property
    def engine_type(self) -> str:
        """Active engine tier: `'spacy_lg'` | `'spacy_md'` | `'basic'` (difflib)."""
        return self._engine.engine_type

    @property
    def vectors_verified(self) -> bool:
        """True iff a vector-bearing SpaCy model passed the load-time check."""
        return self._engine.vectors_verified

    @property
    def fallback_reason(self) -> str | None:
        """Why Tier 2 is active, when it is: `'spacy_not_installed'` |
        `'no_model_installed'` | `'no_vector_bearing_model'`. None on Tier 1."""
        return self._engine.fallback_reason

    def get_similarity(self, text_a: str, text_b: str) -> float:
        if not text_a or not text_b:
            return 0.0
        return self._engine.get_similarity(text_a, text_b)

    def find_best_match(self, query: str, candidates: list[str]) -> tuple[str, float]:
        best_score = -1.0
        best_match = ""
        for candidate in candidates:
            score = self.get_similarity(query, candidate)
            if score > best_score:
                best_score = score
                best_match = candidate
        return best_match, best_score

    def extract_entities(self, text: str) -> dict[str, list[str]]:
        return self._engine.extract_entities(text)

    def split_sentences(self, text: str) -> list[str]:
        return self._engine.split_sentences(text)

    def load_skills_vocabulary(self, skills: list[str]) -> None:
        self._engine.load_skills_vocabulary(skills)
