"""Secondary NLP engine adapters implementing `NLPEnginePort`.

`SpacyNLPAdapter` loads vector-verified SpaCy models (`en_core_web_lg` /
`en_core_web_md`; vectorless models are rejected) with lazy `spacy` imports so
importing this module never loads `spacy` into `sys.modules` until an adapter
is actively constructed on a machine where `spacy` is installed.

`RuleBasedNLPAdapter` provides the zero-dependency Tier 2 stdlib
`difflib.SequenceMatcher` + regex fallback.
"""

from __future__ import annotations

import importlib.util
import logging
import re
from difflib import SequenceMatcher
from typing import Any

from auto_apply.domain.ports.nlp_engine_port import NLPEnginePort

logger = logging.getLogger("auto_apply.application.services.text_matching")

_YEAR_PATTERN = re.compile(
    r"(\d+\+?)\s*(?:to\s*\d+\s*)?years?",
    re.IGNORECASE,
)


def _basic_similarity(text_a: str, text_b: str) -> float:
    return SequenceMatcher(None, text_a.lower(), text_b.lower()).ratio()


def _basic_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text)
    return [p.strip() for p in parts if p.strip()]


class RuleBasedNLPAdapter(NLPEnginePort):
    """Zero-dependency Tier 2 NLP adapter using `difflib` and regexes."""

    def __init__(self, *, fallback_reason: str = "spacy_not_installed") -> None:
        self._fallback_reason = fallback_reason

    @property
    def engine_type(self) -> str:
        return "basic"

    @property
    def vectors_verified(self) -> bool:
        return False

    @property
    def fallback_reason(self) -> str | None:
        return self._fallback_reason

    def get_similarity(self, text_a: str, text_b: str) -> float:
        if not text_a or not text_b:
            return 0.0
        return _basic_similarity(text_a, text_b)

    def extract_entities(self, text: str) -> dict[str, list[str]]:
        return {
            "skills": [],
            "locations": [],
            "organizations": [],
            "experience_years": _YEAR_PATTERN.findall(text),
        }

    def split_sentences(self, text: str) -> list[str]:
        return _basic_sentences(text)

    def load_skills_vocabulary(self, skills: list[str]) -> None:
        logger.debug("TextMatcher.load_skills_vocabulary: SpaCy unavailable, no-op.")


class SpacyNLPAdapter(NLPEnginePort):
    """Tier 1 SpaCy NLP adapter with vector verification and Tier 2 fallback."""

    def __init__(
        self,
        *,
        prefer_small: bool = False,
        spacy_module: Any = None,
        phrase_matcher_cls: Any = None,
    ) -> None:
        self._engine_type: str = "basic"
        self._nlp: Any = None
        self._phrase_matcher: Any = None
        self._phrase_matcher_cls: Any = phrase_matcher_cls
        self._vectors_verified: bool = False
        self._fallback_reason: str | None = None
        self._initialize(prefer_small=prefer_small, spacy_module=spacy_module)

    @property
    def engine_type(self) -> str:
        return self._engine_type

    @property
    def vectors_verified(self) -> bool:
        return self._vectors_verified

    @property
    def fallback_reason(self) -> str | None:
        return self._fallback_reason

    def _initialize(self, *, prefer_small: bool, spacy_module: Any) -> None:
        mod = spacy_module
        if mod is None:
            if importlib.util.find_spec("spacy") is None:
                self._fallback_reason = "spacy_not_installed"
                logger.info(
                    "TextMatcher: SpaCy not installed - using stdlib difflib (Tier 2)"
                )
                return
            try:
                import spacy as imported_spacy  # noqa: PLC0415

                mod = imported_spacy
            except ImportError:
                self._fallback_reason = "spacy_not_installed"
                logger.info(
                    "TextMatcher: SpaCy not installed - using stdlib difflib (Tier 2)"
                )
                return

        model_order = (
            ("en_core_web_md", "en_core_web_lg")
            if prefer_small
            else ("en_core_web_lg", "en_core_web_md")
        )
        saw_load_failure = False
        saw_vectorless_model = False

        for model_name in model_order:
            try:
                candidate = mod.load(model_name)
            except OSError:
                saw_load_failure = True
                continue

            n_keys = getattr(
                getattr(getattr(candidate, "vocab", None), "vectors", None),
                "n_keys",
                0,
            )
            if not n_keys:
                saw_vectorless_model = True
                logger.warning(
                    "TextMatcher: %s loaded but ships no word vectors "
                    "(vocab.vectors.n_keys == 0) - rejecting it; doc.similarity() "
                    "on a vector-less model emits W007 and returns inflated scores.",
                    model_name,
                )
                continue

            self._nlp = candidate
            self._engine_type = f"spacy_{model_name.split('_')[-1]}"
            self._vectors_verified = True
            logger.info(
                "TextMatcher: SpaCy loaded and vector-verified (%s, vectors=%d)",
                model_name,
                n_keys,
            )
            return

        self._fallback_reason = (
            "no_vector_bearing_model" if saw_vectorless_model else "no_model_installed"
        )
        logger.info(
            "TextMatcher: no vector-bearing SpaCy model available (%s) - "
            "using stdlib difflib (Tier 2). Install one with: "
            "python -m spacy download en_core_web_md",
            "models present but vector-less"
            if saw_vectorless_model
            else "none installed"
            if saw_load_failure
            else "no qualifying models",
        )

    def get_similarity(self, text_a: str, text_b: str) -> float:
        if not text_a or not text_b:
            return 0.0
        if self._nlp is None:
            return _basic_similarity(text_a, text_b)
        try:
            doc_a = self._nlp(text_a)
            doc_b = self._nlp(text_b)
            if not doc_a.has_vector or not doc_b.has_vector:
                tokens_a = {t.lower_ for t in doc_a if not t.is_stop and not t.is_punct}
                tokens_b = {t.lower_ for t in doc_b if not t.is_stop and not t.is_punct}
                if not tokens_a or not tokens_b:
                    return 0.0
                return len(tokens_a & tokens_b) / max(len(tokens_a | tokens_b), 1)
            return float(doc_a.similarity(doc_b))
        except Exception as exc:
            logger.warning("TextMatcher._match_spacy failed: %s", exc)
            return _basic_similarity(text_a, text_b)

    def extract_entities(self, text: str) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {
            "skills": [],
            "locations": [],
            "organizations": [],
            "experience_years": _YEAR_PATTERN.findall(text),
        }
        if self._nlp is None:
            return result
        try:
            doc = self._nlp(text[:10_000])
            for ent in doc.ents:
                if ent.label_ in ("GPE", "LOC"):
                    result["locations"].append(ent.text)
                elif ent.label_ == "ORG":
                    result["organizations"].append(ent.text)
            if self._phrase_matcher is not None:
                matches = self._phrase_matcher(doc)
                for _, start, end in matches:
                    result["skills"].append(doc[start:end].text)
            for key in result:
                seen: set[str] = set()
                deduped: list[str] = []
                for item in result[key]:
                    normalized = item.lower()
                    if normalized not in seen:
                        seen.add(normalized)
                        deduped.append(item)
                result[key] = deduped
        except Exception as exc:
            logger.warning("TextMatcher.extract_entities failed: %s", exc)
        return result

    def split_sentences(self, text: str) -> list[str]:
        if self._nlp is not None:
            try:
                doc = self._nlp(text[:5_000])
                return [sent.text.strip() for sent in doc.sents if sent.text.strip()]
            except Exception as exc:
                logger.warning("TextMatcher.split_sentences (spacy) failed: %s", exc)
        return _basic_sentences(text)

    def load_skills_vocabulary(self, skills: list[str]) -> None:
        if self._nlp is None:
            logger.debug(
                "TextMatcher.load_skills_vocabulary: SpaCy unavailable, no-op."
            )
            return
        if not skills:
            return
        try:
            matcher_cls = self._phrase_matcher_cls
            if matcher_cls is None:
                from spacy.matcher import PhraseMatcher  # noqa: PLC0415

                matcher_cls = PhraseMatcher
            self._phrase_matcher = matcher_cls(self._nlp.vocab, attr="LOWER")
            patterns = [self._nlp.make_doc(skill) for skill in skills]
            self._phrase_matcher.add("SKILLS", patterns)
            logger.debug(
                "TextMatcher: PhraseMatcher loaded with %d skill terms.", len(skills)
            )
        except Exception as exc:
            logger.warning("TextMatcher.load_skills_vocabulary failed: %s", exc)
            self._phrase_matcher = None


def build_nlp_engine(*, prefer_small: bool = False) -> NLPEnginePort:
    """Build `SpacyNLPAdapter` when `spacy` is installed, else `RuleBasedNLPAdapter`."""
    if importlib.util.find_spec("spacy") is None:
        logger.info("TextMatcher: SpaCy not installed - using stdlib difflib (Tier 2)")
        return RuleBasedNLPAdapter(fallback_reason="spacy_not_installed")
    return SpacyNLPAdapter(prefer_small=prefer_small)


__all__ = ["RuleBasedNLPAdapter", "SpacyNLPAdapter", "build_nlp_engine"]
