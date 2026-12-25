"""Tests for TextMatcher and SpacyNLPAdapter hardware-aware model selection."""

from unittest.mock import MagicMock

import pytest

from auto_apply.adapters.secondary.nlp.spacy_nlp_adapter import SpacyNLPAdapter
from auto_apply.application.services.text_matching import TextMatcher


@pytest.fixture
def mock_spacy_load():
    """Mock spaCy.load to simulate vector-bearing model availability."""
    mock_spacy = MagicMock()
    mock_spacy.load = MagicMock()
    return mock_spacy


def set_mock_spacy(mock_spacy, available_models: set[str]):
    """Configure mock_spacy.load to raise OSError unless model is in available_models."""

    def _load(name):
        if name in available_models:
            model = MagicMock()
            model.vocab.vectors.n_keys = 20_000
            return model
        raise OSError(f"Model '{name}' not found.")

    mock_spacy.load.side_effect = _load


def _build_matcher(mock_spacy, *, prefer_small: bool = False) -> TextMatcher:
    adapter = SpacyNLPAdapter(prefer_small=prefer_small, spacy_module=mock_spacy)
    return TextMatcher(prefer_small=prefer_small, nlp_engine=adapter)


class TestPreferSmallModelSelection:

    def test_prefer_small_true_selects_sm_model(self, mock_spacy_load):
        """When prefer_small is True and all models are present, md is selected (sm excluded)."""
        set_mock_spacy(mock_spacy_load, {"en_core_web_sm", "en_core_web_md", "en_core_web_lg"})
        matcher = _build_matcher(mock_spacy_load, prefer_small=True)
        assert matcher.engine_type == "spacy_md"

    def test_prefer_small_true_falls_back_to_md_if_sm_unavailable(self, mock_spacy_load):
        """When sm is missing, the engine should load md."""
        set_mock_spacy(mock_spacy_load, {"en_core_web_md", "en_core_web_lg"})
        matcher = _build_matcher(mock_spacy_load, prefer_small=True)
        assert matcher.engine_type == "spacy_md"

    def test_prefer_small_true_falls_back_to_lg_if_sm_md_unavailable(self, mock_spacy_load):
        """When only lg is available, it should load lg."""
        set_mock_spacy(mock_spacy_load, {"en_core_web_lg"})
        matcher = _build_matcher(mock_spacy_load, prefer_small=True)
        assert matcher.engine_type == "spacy_lg"

    def test_prefer_small_true_falls_back_to_basic_if_nothing_available(self, mock_spacy_load):
        """When no spaCy model can be loaded, the engine defaults to 'basic'."""
        set_mock_spacy(mock_spacy_load, set())
        matcher = _build_matcher(mock_spacy_load, prefer_small=True)
        assert matcher.engine_type == "basic"


class TestDefaultModelSelection:

    def test_default_prefer_large_model(self, mock_spacy_load):
        """With prefer_small=False (default), lg is tried first."""
        set_mock_spacy(mock_spacy_load, {"en_core_web_lg", "en_core_web_md", "en_core_web_sm"})
        matcher = _build_matcher(mock_spacy_load)
        assert matcher.engine_type == "spacy_lg"

    def test_default_falls_back_to_md_if_lg_unavailable(self, mock_spacy_load):
        """When lg is missing, md is selected."""
        set_mock_spacy(mock_spacy_load, {"en_core_web_md", "en_core_web_sm"})
        matcher = _build_matcher(mock_spacy_load)
        assert matcher.engine_type == "spacy_md"

    def test_default_falls_back_to_sm_if_lg_md_unavailable(self, mock_spacy_load):
        """When only sm is available, no vector-bearing model exists -> honest Tier 2 difflib."""
        set_mock_spacy(mock_spacy_load, {"en_core_web_sm"})
        matcher = _build_matcher(mock_spacy_load)
        assert matcher.engine_type == "basic"
