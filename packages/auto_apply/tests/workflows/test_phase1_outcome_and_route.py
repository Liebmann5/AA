"""Phase 1 pins for the workflow: the outcome watch and verdict (§6), a
"Next" that submitted (N33), the re-check before arming, and the route.

TEETH unless labelled otherwise: each fails against 965299d (Phase 0) for
the reason its docstring names. Pins guard the code; live runs are proof.
"""

from __future__ import annotations

import pathlib
import time
from unittest.mock import MagicMock

import pytest

from auto_apply.application.services.data_processing.submit_intent_journal import (
    SubmitIntentJournal,
)
from auto_apply.application.services.form_engine import (
    NO_FORM,
    FormRunResult,
    StepRecord,
)
from auto_apply.application.services.profile_lock import ProfileLock
from auto_apply.application.workflows import applications_workflow as aw
from auto_apply.domain.applications.form_model import (
    REQUIRED,
    FormQuestion,
    FormStep,
    QuestionKind,
)
from auto_apply.domain.models.application_evidence import ApplicationEvidence
from auto_apply.domain.models.job_key import compute_job_key

from .test_apply_route import _make_route_workflow, _RouteBrowser
from .test_submission_gate import _FORM_PAGE, _JOB, _workflow

FORM = "https://apply.example/acme/j/1/apply/"


def _autonomous() -> MagicMock:
    policy = MagicMock()
    policy.should_pause.return_value = False
    return policy


def _instant_observer() -> MagicMock:
    observer = MagicMock()
    observer.wait_for_dom_stable.return_value = True
    return observer


def _after(before_html: str, after_html: str, *, after_url: str = FORM,
           window_s: float = 0.3) -> tuple[ApplicationEvidence, MagicMock, float]:
    port = MagicMock()
    wf = _workflow(interrupt_policy=_autonomous(), interaction_port=port)
    wf._browser.current_url = FORM
    wf._browser.page_source = before_html
    wf._dom_observer = _instant_observer()
    wf._config = {"applications": {"outcome_watch_s": window_s, "outcome_poll_ms": 50}}

    def click(*a, **k):
        wf._browser.current_url = after_url
        wf._browser.page_source = after_html

    port.click.side_effect = click
    started = time.monotonic()
    ev = wf._submit_application(_JOB, ApplicationEvidence())
    return ev, wf._task_queue, time.monotonic() - started


_THANKS = "<html><body><main>Thank you for applying!</main></body></html>"
_FORM_WITH_THANKS = ("<html><body><p>Thank you for applying!</p><form><input name='a'>"
                     "<input name='b'><input name='c'></form></body></html>")
_FORM_WITH_ERROR = ("<html><body><p>Thank you for applying!</p><form>"
                    "<input name='a' aria-invalid='true'><input name='b'><input name='c'>"
                    "</form></body></html>")


# ── The verdict: first arrival, and the posterior ─────────────────────────


def test_a_confirmation_already_on_the_page_before_the_click_is_not_evidence() -> None:
    """TEETH: at 965299d a page that read "Thank you for applying" before the
    click read as SUBMITTED after it, though the click changed nothing."""
    ev, _q, _t = _after(_THANKS, _THANKS)
    assert ev.outcome == "AMBIGUOUS"


def test_a_confirmation_shown_while_the_form_stays_in_the_page_counts() -> None:
    """TEETH: at 965299d the page verdict checked "is there a form?" first, so
    a single-page site that kept its form in the markup after showing a
    confirmation read AMBIGUOUS. A new phrase alone reads PROBABLY_SUBMITTED
    (never SUBMITTED: one sign is not enough, §6)."""
    ev, _q, _t = _after(_FORM_PAGE, _FORM_WITH_THANKS)
    assert ev.outcome == "PROBABLY_SUBMITTED"


def test_an_error_on_the_form_vetoes_a_confirmation() -> None:
    """TEETH: at 965299d a new address read PROBABLY_SUBMITTED even when the
    form was still there with a field marked invalid; negative evidence now
    outranks positive."""
    ev, _q, _t = _after(_FORM_PAGE, _FORM_WITH_ERROR, after_url=FORM + "step2")
    assert ev.outcome == "AMBIGUOUS"


def test_the_watch_does_not_stop_when_the_page_goes_quiet() -> None:
    """TEETH: at 965299d the watch stopped at the first quiet reading — about
    three seconds after the click on the 2026-11-30 Destinus submission,
    before any confirmation could arrive. With nothing seen it now watches
    the whole window."""
    ev, _q, took = _after(_FORM_PAGE, _FORM_PAGE, window_s=0.4)
    assert took >= 0.35
    assert ev.outcome == "AMBIGUOUS"


def test_a_decisive_outcome_stops_before_the_window() -> None:
    """GUARD: a confirmation and a new address together are decisive; the
    watch does not sit out a long window."""
    ev, _q, took = _after(_FORM_PAGE, _THANKS, after_url=FORM + "thanks", window_s=30.0)
    assert ev.outcome == "SUBMITTED"
    assert took < 5.0


def test_every_watched_submit_is_on_record_with_its_window_and_stop() -> None:
    """TEETH: at 965299d an attempt where nothing fired left no row at all,
    so how long AA watched (the censoring §6 needs) was lost."""
    _ev, queue, _t = _after(_FORM_PAGE, _FORM_PAGE, window_s=0.2)
    kwargs = queue.log_outcome_watch.call_args.kwargs
    assert kwargs["window_ms"] == 200 and kwargs["window_source"] == "fallback"
    assert kwargs["stop_reason"] == "window" and kwargs["end_ms"] >= 150
    assert kwargs["first_positive_ms"] is None and kwargs["verdict"] == "AMBIGUOUS"


# ── The measured window ────────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path, monkeypatch):
    import auto_apply.adapters.secondary.persistence.database as db_module

    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "aa_test.db")
    db_module.DatabaseManager._instance = None
    manager = db_module.DatabaseManager()
    try:
        yield manager
    finally:
        db_module.DatabaseManager._instance = None


def _row(db, *, verdict: str, first: int | None, label: str = "") -> None:
    db.log_outcome_watch(session_id="s", attempt_id="a", journal_id="j", window_ms=15000,
                         window_source="fallback", end_ms=15000, stop_reason="window",
                         posterior_pct=50, verdict=verdict, first_positive_ms=first,
                         person_label=label, evidence_version="v")


def test_the_window_is_measured_once_59_arrivals_exist(db) -> None:
    """TEETH: at 965299d nothing could estimate the window; it was the fixed
    15 s. 58 arrivals keep the fallback; the 59th switches to the largest
    arrival (the 95 %/95 % order-statistic bound, ``outcome_evidence``)."""
    from auto_apply.domain.services.outcome_evidence import watch_window_ms
    for i in range(58):
        _row(db, verdict="SUBMITTED", first=1000 + i)
    assert watch_window_ms(db.outcome_arrivals(), fallback_ms=15000,
                           ceiling_ms=60000) == (15000, "fallback")
    _row(db, verdict="PROBABLY_SUBMITTED", first=4000, label="arrived")
    assert watch_window_ms(db.outcome_arrivals(), fallback_ms=15000,
                           ceiling_ms=60000) == (4000, "measured")


def test_only_attempts_known_to_have_arrived_count(db) -> None:
    """GUARD: a probable verdict without the person's word, a row with no
    arrival time, and anything the person said did not arrive never count."""
    _row(db, verdict="PROBABLY_SUBMITTED", first=900)
    _row(db, verdict="SUBMITTED", first=None)
    _row(db, verdict="SUBMITTED", first=800, label="not_arrived")
    _row(db, verdict="SUBMITTED", first=700)
    assert db.outcome_arrivals() == [700]


# ── N33: a "Next" that submitted is recorded like a submission ─────────────


def _journal(tmp_path: pathlib.Path) -> SubmitIntentJournal:
    return SubmitIntentJournal(tmp_path / "p.journal", "p", ProfileLock(tmp_path / "p.lock"))


def _plain_step() -> FormStep:
    return FormStep(FORM, "Apply", "application", (), (), "fp")


def test_a_next_that_may_have_submitted_is_journalled_and_recorded_under_the_job_key(
        tmp_path) -> None:
    """TEETH: at 965299d the form going away after "Next" was recorded
    AMBIGUOUS in job history only — no journal record and no row under the
    posting's job key — so a crash, or the same posting under another
    address, could let AA apply again."""
    wf = _workflow(interrupt_policy=_autonomous())
    wf._submit_journal = _journal(tmp_path)
    wf._current_job = _JOB
    wf._submit_attempt = aw._SubmitAttempt(job_key=compute_job_key(_JOB).as_string,
                                           url=_JOB.url, company=_JOB.company)
    engine = MagicMock()
    engine.run.return_value = FormRunResult(
        NO_FORM, "no application form on this page", final_step=_plain_step(),
        steps=(StepRecord(0, _plain_step(), (), advanced_by="Next"),))
    wf._form_engine = engine
    wf._reveal_form_content = lambda: None  # type: ignore[method-assign]
    ev = wf._apply_with_step_engine(_JOB, ApplicationEvidence())
    assert ev.outcome in ("UNKNOWN", "AMBIGUOUS")
    kwargs = wf._task_queue.record_application_permanently.call_args.kwargs
    assert kwargs["job_key"] == compute_job_key(_JOB).as_string and kwargs["attempt_id"]
    reread = SubmitIntentJournal(tmp_path / "p.journal", "p", ProfileLock(tmp_path / "r.lock"))
    assert reread.blocks(compute_job_key(_JOB).as_string, _JOB.url)
    assert reread.unresolved() == [], "settled: UNKNOWN, the database row, then DONE"


# ── The re-check before arming (a question that appeared during review) ────


def _q(key: str, *, required: str = REQUIRED) -> FormQuestion:
    return FormQuestion(key=key, label=key, kind=QuestionKind.CHECKBOX, field_type="checkbox",
                        controls=(), required=required)


def _recheck_wf(tmp_path, gate_answers: dict[str, str], missing: list[list[str]]):
    port = MagicMock()

    def gate(question, options, *, checkpoint, **kw):
        return gate_answers.get(checkpoint, "skip")

    wf = _workflow(interrupt_policy=_autonomous(), interaction_port=port, approval_gate=gate)
    wf._submit_journal = _journal(tmp_path)
    wf._current_job = _JOB
    reviewed = FormStep(FORM, "Apply", "application", (_q("Email *"),), (), "fp1")
    fresh = FormStep(FORM, "Apply", "application",
                     (_q("Email *"), _q("I have read the privacy notice *")), (), "fp2")
    engine = MagicMock()
    engine.read_step.return_value = fresh
    engine.missing_required.side_effect = list(missing)
    engine.current_values.return_value = []
    engine.written_values.return_value = []
    wf._form_engine = engine
    return wf, port, reviewed


def test_a_required_question_that_appeared_during_review_is_asked_about(tmp_path) -> None:
    """TEETH: at 965299d a required consent box the page showed only after
    the review (MEMX, 2026-11-30) went unnoticed: AA clicked Submit, the
    page refused, and the dispatched attempt blocked that posting for good.
    Now the person is asked first; "skip" sends nothing."""
    wf, port, reviewed = _recheck_wf(tmp_path, {"FORM_NEEDS_ANSWERS": "skip"},
                                     [["I have read the privacy notice *"]])
    ev = wf._submit_application(_JOB, ApplicationEvidence(), final_step=reviewed)
    port.click.assert_not_called()
    assert ev.outcome == "USER_SKIPPED"


def test_a_required_question_still_empty_after_the_person_answers_sends_nothing(
        tmp_path) -> None:
    """TEETH: as above; when the box is still empty after "done", AA does
    not send, and the evidence names the question."""
    wf, port, reviewed = _recheck_wf(
        tmp_path, {"FORM_NEEDS_ANSWERS": "done"},
        [["I have read the privacy notice *"], ["I have read the privacy notice *"]])
    ev = wf._submit_application(_JOB, ApplicationEvidence(), final_step=reviewed)
    port.click.assert_not_called()
    assert ev.outcome == "FAILED_REQUIRED_FIELD"
    assert "privacy notice" in (ev.unknown_required_field or "")


def test_a_new_question_the_person_already_answered_does_not_stop_the_send(tmp_path) -> None:
    """GUARD: the person ticked the new box themselves; AA goes on."""
    wf, port, reviewed = _recheck_wf(tmp_path, {}, [[]])
    wf._submit_application(_JOB, ApplicationEvidence(), final_step=reviewed)
    port.click.assert_called_once()


# ── The route ───────────────────────────────────────────────────────────────


def _identity_step(url: str) -> FormStep:
    email = FormQuestion(key="Email", label="Email", kind=QuestionKind.TEXT, field_type="email",
                         controls=(), input_type="email")
    return FormStep(url, "Apply", "application", (email,), (), "fp")


def test_a_formless_application_page_ends_the_route(
        mock_profile, sample_job, mock_event_bus, mock_job_repo, mock_task_queue,
        mock_text_matcher, mock_interaction_port) -> None:
    """TEETH: at 965299d the route asked only "is there a <form> with three
    fields?"; a single-page application whose fields sit outside any <form>
    failed that, so the route followed the page's own "Apply" link away from
    the form. The form reader now decides."""
    start = "https://jobs.example/acme/app"
    elsewhere = "https://jobs.example/acme/other"
    browser = _RouteBrowser(
        pages={start: f'<html><body><input type="email" name="e"><a href="{elsewhere}">Apply'
                      '</a></body></html>'},
        start=start)
    sample_job.url = start
    wf = _make_route_workflow(browser, mock_event_bus, mock_job_repo, mock_task_queue,
                              mock_text_matcher, mock_interaction_port, mock_profile)
    engine = MagicMock()
    engine.read_step.side_effect = lambda: _identity_step(browser.current_url)
    wf._form_engine = engine
    wf._navigate_to_application(sample_job, ApplicationEvidence())
    assert browser.get_calls == [start]


def test_a_page_reached_with_no_apply_control_must_show_it_is_the_application(
        mock_profile, sample_job, mock_event_bus, mock_job_repo, mock_task_queue,
        mock_text_matcher, mock_interaction_port) -> None:
    """TEETH: at 965299d a page with no apply control and a three-field
    search form was attempted as the application, unmarked; the step engine
    now requires it to ask who the applicant is."""
    start = "https://careers.example/jobs/8412394"
    search = ("<html><body><form role='search'><input name='q'><input name='where'>"
              "<input name='team'></form></body></html>")
    browser = _RouteBrowser(pages={start: search}, start=start)
    sample_job.url = start
    wf = _make_route_workflow(browser, mock_event_bus, mock_job_repo, mock_task_queue,
                              mock_text_matcher, mock_interaction_port, mock_profile)
    engine = MagicMock()
    engine.read_step.return_value = FormStep(start, "Jobs", "search", (), (), "fp")
    wf._form_engine = engine
    wf._navigate_to_application(sample_job, ApplicationEvidence())
    assert getattr(wf, "_route_unconfirmed", False) is True


def test_an_im_interested_control_is_an_apply_control(
        mock_profile, sample_job, mock_event_bus, mock_job_repo, mock_task_queue,
        mock_text_matcher, mock_interaction_port) -> None:
    """TEETH: at 965299d only "apply" was apply intent, so all seven
    SmartRecruiters postings of 2026-11-30 ended on the posting ("no
    application form on this page")."""
    posting = "https://jobs.smart.example/acme/7440-engineer"
    form = "https://jobs.smart.example/oneclick-ui/company/acme/publication/7440"
    browser = _RouteBrowser(
        pages={posting: f'<html><body><p>{"A real role. " * 30}</p>'
                        f'<a href="{form}">I’m interested</a></body></html>',
               form: ("<html><body><form><input name='first'><input name='last'>"
                      "<input type='email' name='email'></form></body></html>")},
        start=posting)
    sample_job.url = posting
    wf = _make_route_workflow(browser, mock_event_bus, mock_job_repo, mock_task_queue,
                              mock_text_matcher, mock_interaction_port, mock_profile)
    wf._navigate_to_application(sample_job, ApplicationEvidence())
    assert form in browser.get_calls


@pytest.mark.parametrize("label", ["I'm interested", "I’m interested", "Im interested"])
def test_apply_intent_includes_im_interested(label: str) -> None:
    """TEETH: see above, at the predicate itself."""
    from auto_apply.domain.services.apply_target import is_apply_label
    assert is_apply_label(label)
