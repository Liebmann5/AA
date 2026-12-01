"""Phase 1 pins for the step engine: a "Next" that submits (N33), the first
page of an application, and the one page signature.

TEETH unless labelled otherwise: each fails against 965299d (Phase 0) for
the reason its docstring names. The in-memory form and tool are the ones
``test_form_engine`` uses; these pins hold decisions, live runs are proof.
"""

from __future__ import annotations

from typing import Any

from auto_apply.application.services import form_engine
from auto_apply.application.services.form_engine import (
    NO_FORM,
    READY_TO_SUBMIT,
    FormRunContext,
)
from auto_apply.domain.applications.answers import AnswerContext
from auto_apply.domain.applications.form_model import (
    REQUIRED,
    FormQuestion,
    FormStep,
    QuestionKind,
)

from .test_form_engine import (
    Form,
    _button,
    _engine,
    _text,
    _wizard,
    _wizard_engine,
    approving,
)

# Read by name so that, run against Phase 0, each pin fails on what the
# engine does rather than on a missing import.
POSSIBLE_SUBMIT = getattr(form_engine, "POSSIBLE_SUBMIT", "POSSIBLE_SUBMIT")


def _ctx(**kw: Any) -> FormRunContext:
    return FormRunContext(
        answers=AnswerContext(job_title="Data Analyst", company="Northwind", host="jobs.example"),
        gate=approving(), **kw,
    )


# ── N33: a click that moved the form on, then a confirmation or no form ────


def test_a_next_that_lands_on_a_confirmation_stops_the_run() -> None:
    """TEETH: at 965299d a confirmation after "Next" went unnoticed while the
    next page still held a form, and the engine went on filling it."""
    form = Form()
    _wizard(form)
    result = _wizard_engine(form).run(_ctx(watch_action=lambda: lambda: {"confirmation": 120}))
    assert result.status == POSSIBLE_SUBMIT
    assert "confirmation appeared" in result.reason
    assert result.dispatch_evidence == (("confirmation", 120),)
    assert result.steps[-1].advanced_by == "Next"
    # Nothing on the second step was touched.
    assert not any("sponsorship" in entry for entry in form.log)


def test_a_next_after_which_the_form_is_gone_is_a_possible_submission() -> None:
    """TEETH: at 965299d the engine read the empty page as the next step and
    ended NO_FORM; the possibility that the click sent the application was
    left to the workflow to infer."""
    form = Form()
    _wizard(form)
    # The second step never shows: "Next" leads to a page with no form.
    form.steps = form.steps[:1]
    result = _wizard_engine(form).run(_ctx())
    assert result.status == POSSIBLE_SUBMIT
    assert "form went away" in result.reason


def test_an_ordinary_next_without_new_evidence_carries_on() -> None:
    """GUARD: no confirmation and a form on the next step — the wizard is
    walked as before."""
    form = Form()
    _wizard(form)
    result = _wizard_engine(form).run(_ctx(watch_action=lambda: lambda: {"departure": 50}))
    assert result.status == READY_TO_SUBMIT


# ── The first page of an application must ask who you are ──────────────────


def _search_only(form: Form) -> None:
    search = _text(form, "Search products, whitepapers & more", "text")
    menu = _text(form, "Products", "text", kind=QuestionKind.COMBOBOX)
    form.steps.append(([search, menu], [_button(form, "Search", "submit", final=True)], ""))


def test_a_site_search_reached_without_an_apply_control_is_not_an_application() -> None:
    """TEETH: at 965299d a page the route reached with no apply control was
    filled as an application whatever its form asked (MongoDB's site search,
    live run 2026-11-30)."""
    form = Form()
    _search_only(form)
    result = _engine(form).run(_ctx(entry_requires_identity=True))
    assert result.status == NO_FORM
    assert "does not ask who you are" in result.reason
    assert form.log == [], "nothing was typed or clicked"


def test_a_form_that_asks_who_you_are_is_the_application() -> None:
    """GUARD: an identity question (here an email box) makes the page the
    application even when no apply control led to it."""
    form = Form()
    email = _text(form, "Email *", "email", required=REQUIRED)
    form.steps.append(([email], [_button(form, "Submit", "submit", final=True)], ""))
    result = _engine(form).run(_ctx(entry_requires_identity=True))
    assert result.status == READY_TO_SUBMIT


def test_a_page_reached_through_an_apply_control_may_open_with_screening() -> None:
    """GUARD: without the flag (an apply control led here) a first step of
    screening questions is still the application."""
    form = Form()
    _search_only(form)
    result = _engine(form).run(_ctx())
    assert result.status != NO_FORM


# ── The one page signature, as the engine uses it ──────────────────────────


def _step(keys: tuple[str, ...], label: str = "") -> FormStep:
    qs = tuple(FormQuestion(key=k, label=k, kind=QuestionKind.TEXT, field_type="text",
                            controls=()) for k in keys)
    return FormStep("https://jobs.example/apply", "Apply", "application", qs, (), "fp",
                    step_label=label)


def test_question_keys_that_contain_the_separator_never_collide() -> None:
    """TEETH: at 965299d the engine's step fingerprint joined keys with "|",
    so the keys ("a|b",) and ("a", "b") read as the same step — a new step
    could be taken for a loop, or a loop for progress."""
    form = Form()
    engine = _engine(form)
    engine._states = lambda step: {q.key: _visible() for q in step.questions}  # type: ignore[method-assign]
    assert engine._visible_fingerprint(_step(("a|b",))) != \
        engine._visible_fingerprint(_step(("a", "b")))


def _visible() -> Any:
    from auto_apply.domain.applications.form_model import ControlState
    return ControlState(present=True, visible=True)


def test_read_step_and_missing_required_are_public() -> None:
    """TEETH: at 965299d the engine had no public read; the workflow could
    not re-read the form before arming (the pre-submit re-check)."""
    form = Form()
    email = _text(form, "Email *", "email", required=REQUIRED)
    form.steps.append(([email], [_button(form, "Submit", "submit", final=True)], ""))
    engine = _engine(form)
    step = engine.read_step()
    assert step is not None and step.questions[0].key == "Email *"
    assert engine.missing_required(step, ["Email *"]) == ["Email *"]
    form.state(email.primary).value = "ada@example.org"
    assert engine.missing_required(step, ["Email *"]) == []
