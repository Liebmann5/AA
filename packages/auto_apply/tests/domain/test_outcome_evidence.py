"""The first-arrival outcome model and the page signature (Phase 1; §6, §9).

Pure-function pins. The numbers below are the model's own arithmetic from
its stated pessimistic priors, not measurements: the pins hold that the
verdict follows from the priors as documented, so a change to either is
visible. Workflow-level teeth live in
``tests/workflows/test_phase1_outcome_and_route.py``.
"""

from __future__ import annotations

import math

import pytest

from auto_apply.domain.services.outcome_evidence import (
    ARRIVALS_NEEDED,
    CONFIRMATION,
    DEPARTURE,
    PESSIMISTIC_PRIORS,
    REJECTION,
    SUBMITTED_AT,
    FirstArrival,
    page_channels,
    posterior,
    stop_reason,
    verdict,
    watch_window_ms,
)
from auto_apply.domain.services.page_signature import (
    left_page,
    place,
    signature_of,
)

T = 15_000


@pytest.mark.parametrize(("fired", "word", "p"), [
    ({}, "AMBIGUOUS", 0.385),
    ({CONFIRMATION: 1}, "PROBABLY_SUBMITTED", 0.922),
    ({DEPARTURE: 1}, "PROBABLY_SUBMITTED", 0.789),
    ({CONFIRMATION: 1, DEPARTURE: 1}, "SUBMITTED", 0.986),
    ({CONFIRMATION: 1, DEPARTURE: 1, REJECTION: 1}, "AMBIGUOUS", 0.714),
    ({CONFIRMATION: 1, REJECTION: 1}, "AMBIGUOUS", 0.294),
])
def test_the_verdicts_the_priors_were_chosen_for(fired, word, p) -> None:
    """At the end of the window. The docstring's guarantees: no single group
    reaches SUBMITTED; two independent positive groups do; an error vetoes;
    silence stays below even."""
    got = posterior(fired, T, T)
    assert got == pytest.approx(p, abs=0.001)
    assert verdict(got) == word


def test_no_single_group_can_reach_submitted_whatever_the_time() -> None:
    for group in (CONFIRMATION, DEPARTURE):
        for t in (0, T // 2, T, 10 * T):
            assert posterior({group: 0}, t, T) < SUBMITTED_AT
    strongest = max(gp.p_sub / gp.p_not for gp in PESSIMISTIC_PRIORS.values())
    assert strongest < SUBMITTED_AT / (1 - SUBMITTED_AT)


def test_first_arrival_ignores_what_was_there_before_the_click() -> None:
    arrival = FirstArrival(baseline=frozenset({"confirmation_phrase", "error_banner"}))
    arrival.observe({"confirmation_phrase", "error_banner", "url_change"}, 300)
    arrival.observe({"url_change", "form_gone"}, 900)
    assert arrival.first_ms == {"url_change": 300, "form_gone": 900}
    assert arrival.groups() == {DEPARTURE: 300}
    assert arrival.first_positive_ms() == 300


def test_the_stopping_rule() -> None:
    assert stop_reason({CONFIRMATION: 1, DEPARTURE: 2}, 10, T) == "decisive"
    assert stop_reason({REJECTION: 1}, 10, T) == "rejected"
    assert stop_reason({REJECTION: 1, DEPARTURE: 3}, 10, T) == ""
    assert stop_reason({}, T - 1, T) == ""
    assert stop_reason({}, T, T) == "window"


def test_59_arrivals_switch_the_measured_window_on() -> None:
    assert ARRIVALS_NEEDED == 59
    assert 0.95 ** 59 < 0.05 <= 0.95 ** 58
    assert ARRIVALS_NEEDED == math.ceil(math.log(0.05) / math.log(0.95))
    assert watch_window_ms(range(58), fallback_ms=T, ceiling_ms=60_000) == (T, "fallback")
    assert watch_window_ms([500] * 58 + [2_500], fallback_ms=T, ceiling_ms=60_000) == \
        (2_500, "measured")
    assert watch_window_ms([90_000] * 59, fallback_ms=T, ceiling_ms=60_000) == \
        (60_000, "measured")


_FORM = "<form><input name=a><input name=b><input name=c></form>"


@pytest.mark.parametrize(("html", "url", "expect"), [
    (_FORM, "https://x/apply", set()),
    (_FORM + "<div role='alert'></div>", "https://x/apply", set()),
    (_FORM + "<div role='alert'>\n   \n</div>", "https://x/apply", set()),
    (_FORM + "<div role='alert'>Email is required</div>", "https://x/apply",
     {"error_banner"}),
    ("<form><input name=a aria-invalid='true'><input name=b><input name=c></form>",
     "https://x/apply", {"error_banner"}),
    ("<h1>Thank you for applying</h1>" + _FORM, "https://x/apply", {"confirmation_phrase"}),
    ("<h1>Thank you for applying</h1>", "https://x/apply",
     {"confirmation_phrase", "form_gone", "success_page"}),
    ("<p>Done</p>", "https://x/thank-you", {"url_change", "url_marker", "form_gone",
                                            "success_page"}),
    ("<p>Gracias por postularte</p>", "https://x/apply",
     {"confirmation_phrase", "form_gone", "success_page"}),
])
def test_page_channels(html: str, url: str, expect: set[str]) -> None:
    """An empty alert region (the kind many sites render all the time) is not
    an error; a confirmation is seen whether or not the form stays."""
    assert page_channels(pre_url="https://x/apply", url=url, html=html) == frozenset(expect)


# ── The page signature ─────────────────────────────────────────────────────


class _Q:
    def __init__(self, key: str, label: str = "", kind: str = "text", required: str = ""):
        self.key, self.label, self.kind, self.required = key, label or key, kind, required


def test_structure_ignores_prompts_and_content_does_not() -> None:
    a = signature_of("https://x/apply", "application", [_Q("q1", "First name")])
    b = signature_of("https://x/apply", "application", [_Q("q1", "First name *")])
    c = signature_of("https://x/apply", "application", [_Q("q1", "First name", required="REQUIRED")])
    assert a.structure_digest() == b.structure_digest() == c.structure_digest()
    assert len({a.content_digest(), b.content_digest(), c.content_digest()}) == 3


def test_prompts_use_the_tokens_text_form() -> None:
    a = signature_of("u", "", [_Q("q", "Maße  \u200bwidth")])
    b = signature_of("u", "", [_Q("q", "MASSE width")])
    c = signature_of("u", "", [_Q("q", "maße width")])
    assert a.content_digest() == c.content_digest()  # case, spacing, zero-width
    assert a.content_digest() != b.content_digest()  # never casefold (ß ≠ ss)


def test_the_framing_is_prefix_free() -> None:
    assert signature_of("u", "", ["a|b"]).structure_digest() != \
        signature_of("u", "", ["a", "b"]).structure_digest()
    assert signature_of("u", "ab", ["c"]).structure_digest() != \
        signature_of("u", "a", ["bc"]).structure_digest()
    # Same question count, so only the per-field length prefix tells these apart.
    assert signature_of("u", "a|", [], "b").structure_digest() != \
        signature_of("u", "a", [], "|b").structure_digest()


def test_visible_restricts_and_order_does_not_matter() -> None:
    full = signature_of("u", "", ["b", "a", "c"], visible=["a", "b"])
    assert full.structure_digest() == signature_of("u", "", ["a", "b"]).structure_digest()


def test_a_question_that_appeared() -> None:
    before = signature_of("u", "", ["Email"])
    after = signature_of("u", "", ["Email", "Consent"])
    assert [q.key for q in after.appeared_since(before)] == ["Consent"]
    assert after.appeared_since(after) == ()


@pytest.mark.parametrize(("url", "where"), [
    ("https://Jobs.Example/Apply/?utm=x#top", "jobs.example/Apply"),
    ("", ""),
    ("not a url", "not a url"),
])
def test_place(url: str, where: str) -> None:
    assert place(url) == where


def test_the_step_address_keeps_its_query() -> None:
    """A wizard that moves by "?step=2" moves; a fragment does not."""
    assert signature_of("https://x/a?step=1", "", []).structure_digest() != \
        signature_of("https://x/a?step=2", "", []).structure_digest()
    assert signature_of("https://x/a#top", "", []).structure_digest() == \
        signature_of("https://x/a", "", []).structure_digest()
    assert not left_page("https://x/a?step=1", "https://x/a?step=2")


# ── Confirmation phrases beyond English ────────────────────────────────────


@pytest.mark.parametrize(("text", "phrase"), [
    ("¡Gracias por postularte! Te contactaremos.", "gracias por postularte"),
    ("Vielen Dank für Ihre Bewerbung.", "vielen dank für ihre bewerbung"),
    ("Nous avons bien reçu votre candidature.", "nous avons bien reçu votre candidature"),
    ("Grazie per la tua candidatura", "grazie per la tua candidatura"),
    ("Recebemos a sua candidatura", "recebemos a sua candidatura"),
    ("Bedankt voor je sollicitatie", "bedankt voor je sollicitatie"),
])
def test_confirmations_beyond_english(text: str, phrase: str) -> None:
    """TEETH: at 965299d only English phrases existed (page_phrases "en")."""
    from auto_apply.domain.services.page_assessment import confirmation_evidence
    phrases, _markers = confirmation_evidence(url="https://x/apply",
                                              html=f"<p>{text}</p>")
    assert phrase in phrases


def test_every_confirmation_language_is_marked_reviewed_or_not() -> None:
    """GUARD: a language added without its review status fails here."""
    from auto_apply.domain.services.page_phrases import (
        CONFIRMATION_PHRASES,
        CONFIRMATION_REVIEW,
    )
    assert set(CONFIRMATION_PHRASES) == set(CONFIRMATION_REVIEW)
    assert CONFIRMATION_REVIEW["en"] == "baseline"
    assert {v for k, v in CONFIRMATION_REVIEW.items() if k != "en"} == {"unreviewed"}


@pytest.mark.parametrize("text", [
    "Thank you for your interest in our company.",
    "Gracias por tu interés. Envía tu solicitud abajo.",
    "Bitte senden Sie Ihre Bewerbung über das Formular.",
    "Envoyez votre candidature avant le 1er mars.",
])
def test_ordinary_posting_and_form_text_never_confirms(text: str) -> None:
    """GUARD: the phrase bar — text that appears on postings and forms."""
    from auto_apply.domain.services.page_assessment import confirmation_evidence
    assert confirmation_evidence(url="https://x/apply", html=f"<p>{text}</p>")[0] == ()
