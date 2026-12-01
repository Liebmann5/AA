"""#26: when the form engine finds no form, AA asks what the page is now.

Live, 2026-11-30: a posting's page loaded, then showed only a picture (no
text, no controls, the address unchanged), and AA recorded "nothing filled"
and moved on to the next posting on the same site, where it happened again.
The page verdict (``assess_page``) is now consulted on the page as it is
when the engine is surprised: a challenge and a sign-in wall go to their
own paths, a closed posting says so, and a page nobody can identify is
handed to the person ("AA can't identify this page"). Two such pages in a
row on one site skip that site for the session.

TEETH unless labelled otherwise: each fails against 23d1a76.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from auto_apply.application.services.form_engine import (
    BLOCKED,
    NO_FORM,
    FormRunResult,
    StepRecord,
)
from auto_apply.domain.applications.form_model import FormStep
from auto_apply.domain.models.application_evidence import (
    OUTCOME_VOCABULARY,
    ApplicationEvidence,
)
from auto_apply.domain.models.job import Job

from .test_submission_gate import _workflow

URL = "https://jobs.acme.example/postings/1"
_ALIEN = ("<html><head><title>Software Engineer - Acme</title></head><body>"
          "<div id=app><img src='/alien.svg' alt=''></div></body></html>")
_LOGIN = ("<html><head><title>Sign in</title></head><body><h1>Sign in to apply</h1>"
          "<form><input type=email name=email><input type=password name=password>"
          "<button>Sign in</button></form></body></html>")
_CLOSED = ("<html><head><title>Job</title></head><body><h1>Software Engineer</h1>"
           "<p>This position has been filled.</p></body></html>")
_CAPTCHA = ("<html><head><title>Just a moment...</title></head><body>"
            "<div class='g-recaptcha' data-sitekey='x'></div>"
            "<script src='https://www.google.com/recaptcha/api.js'></script></body></html>")


def _job(n: int = 1, host: str = "jobs.acme.example") -> Job:
    return Job(title="Engineer", company="Acme", url=f"https://{host}/postings/{n}",
               source="test")


def _wf(html: str, answers: dict[str, str] | None = None, *,
        results: list[FormRunResult] | None = None) -> tuple[Any, list[str], MagicMock]:
    asked: list[str] = []

    def gate(question: str, options: list[str], *, checkpoint: str = "", **kw: Any) -> str:
        asked.append(checkpoint)
        return (answers or {}).get(checkpoint, "skip")

    policy = MagicMock()
    policy.should_pause.return_value = True   # the person wants to be asked
    wf = _workflow(interrupt_policy=policy, approval_gate=gate if answers is not None else None)
    wf._browser.current_url = URL
    wf._browser.page_source = html
    wf._browser.title = ""
    engine = MagicMock()
    engine.run.side_effect = list(results or [FormRunResult(NO_FORM, "no application form on "
                                                                     "this page")] * 3)
    wf._form_engine = engine
    wf._reveal_form_content = lambda: None
    wf._wait_for_dom_stable = lambda *a, **k: None
    return wf, asked, engine


def test_a_page_nobody_can_identify_is_handed_to_the_person() -> None:
    """TEETH: at 23d1a76 the alien page was FAILED_NOTHING_FILLED with no
    question asked."""
    wf, asked, engine = _wf(_ALIEN, {"PAGE_UNIDENTIFIED": "skip"})
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert asked == ["PAGE_UNIDENTIFIED"]
    assert ev.outcome == "PAGE_UNIDENTIFIED"
    assert "can't identify" in (ev.error_message or "")
    assert engine.run.call_count == 1


def test_continue_reads_the_page_again_once() -> None:
    """TEETH: the person brought the form up and chose "continue": the
    engine reads the page once more and its verdict stands."""
    wf, asked, engine = _wf(_ALIEN, {"PAGE_UNIDENTIFIED": "continue"}, results=[
        FormRunResult(NO_FORM, "no application form on this page"),
        FormRunResult(BLOCKED, "a required question is empty", unanswered=("Email",)),
    ])
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert asked == ["PAGE_UNIDENTIFIED"]
    assert engine.run.call_count == 2
    assert ev.outcome == "FAILED_REQUIRED_FIELD"


def test_with_nobody_to_ask_an_unidentified_page_ends_without_waiting() -> None:
    """TEETH: no gate wired (autonomous run): no question, the outcome says
    what happened."""
    wf, asked, _engine = _wf(_ALIEN)
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert asked == [] and ev.outcome == "PAGE_UNIDENTIFIED"


def test_two_unidentified_pages_in_a_row_skip_the_site_for_the_session() -> None:
    """TEETH: the circuit breaker. The third posting on the site is not
    opened; a posting elsewhere still is."""
    wf, _asked, engine = _wf(_ALIEN, results=[FormRunResult(NO_FORM, "x")] * 3)
    navigated: list[str] = []

    def navigate(job: Job, ev: ApplicationEvidence) -> ApplicationEvidence:
        navigated.append(job.url)
        return ev

    wf._navigate_to_application = navigate
    wf._detect_login_wall = lambda job: False
    wf._handle_interruptions = lambda job: True
    wf._uses_step_engine = lambda: True
    outcomes = [wf._apply_single(_job(n), ApplicationEvidence()).outcome for n in (1, 2, 3)]
    assert outcomes == ["PAGE_UNIDENTIFIED", "PAGE_UNIDENTIFIED", "POLICY_BLOCKED"]
    assert navigated == [_job(1).url, _job(2).url], "the third page is never opened"
    wf._browser.current_url = "https://other.example/postings/9"
    other = wf._apply_single(_job(9, "other.example"), ApplicationEvidence())
    assert other.outcome == "PAGE_UNIDENTIFIED"


def test_a_page_that_reads_normally_resets_the_count() -> None:
    """GUARD: the breaker counts unidentified pages in a row, not in total."""
    wf, _asked, _engine = _wf(_ALIEN, results=[
        FormRunResult(NO_FORM, "x"),
        FormRunResult(BLOCKED, "empty", unanswered=("Email",)),
        FormRunResult(NO_FORM, "x"),
        FormRunResult(NO_FORM, "x"),
    ])
    outs = [wf._apply_with_step_engine(_job(n), ApplicationEvidence()).outcome
            for n in (1, 2, 3)]
    assert outs == ["PAGE_UNIDENTIFIED", "FAILED_REQUIRED_FIELD", "PAGE_UNIDENTIFIED"]
    assert wf._skip_unidentified_site(_job(4), ApplicationEvidence(),
                                      "jobs.acme.example") is None


def test_a_sign_in_wall_found_late_takes_the_account_path() -> None:
    """TEETH: at 23d1a76 a sign-in page reached after entry was "nothing
    filled"; it is ACCOUNT_REQUIRED, and the person is offered the in-place
    sign-in, not the unidentified-page question."""
    wf, asked, _engine = _wf(_LOGIN, {"ACCOUNT_REQUIRED": "skip"})
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert asked == ["ACCOUNT_REQUIRED"]
    assert ev.outcome == "ACCOUNT_REQUIRED" and ev.login_wall_encountered


def test_a_challenge_found_late_pauses_in_place() -> None:
    """TEETH: a challenge that appeared after entry goes to the in-place
    pause (ruling A); a skip records CAPTCHA_BLOCKED."""
    wf, asked, _engine = _wf(_CAPTCHA, {"CAPTCHA_PRESENTED": "skip"})
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert asked == ["CAPTCHA_PRESENTED"]
    assert ev.outcome == "CAPTCHA_BLOCKED" and ev.captcha_encountered


def test_a_closed_posting_says_so() -> None:
    """TEETH: the reason names what the page is; no question, no count
    toward the breaker (the page was identified)."""
    wf, asked, _engine = _wf(_CLOSED, {})
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert asked == []
    assert ev.outcome == "FAILED_NOTHING_FILLED"
    assert ev.error_message == "the posting is closed"
    assert wf._unidentified_streak == {}


def test_the_new_outcome_is_retriable_and_never_blocks_a_later_attempt() -> None:
    """GUARD: an unidentified page says nothing about whether AA applied."""
    rule = OUTCOME_VOCABULARY["PAGE_UNIDENTIFIED"]
    assert rule.retriable and not rule.blocks_reapplication


def test_a_sign_in_done_in_place_reads_the_page_again() -> None:
    """TEETH: the person signed in in the window: the page is no longer a
    wall, and the engine reads it once more."""
    wf, asked, engine = _wf(_LOGIN, results=[
        FormRunResult(NO_FORM, "x"),
        FormRunResult(BLOCKED, "empty", unanswered=("Email",)),
    ])

    def gate(question: str, options: list[str], *, checkpoint: str = "", **kw: Any) -> str:
        asked.append(checkpoint)
        wf._browser.page_source = _ALIEN.replace("<img", "<p>Apply now</p><img")
        return "signed in"

    wf.set_approval_gate(gate)
    wf._visible_password_dialogs = lambda: 0
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert asked == ["ACCOUNT_REQUIRED"] and engine.run.call_count == 2
    assert ev.outcome == "FAILED_REQUIRED_FIELD"


def test_a_form_that_went_away_after_a_click_stays_a_possible_submission() -> None:
    """GUARD: when the form went away after AA clicked "Next", the site may
    have taken the application (N33). That is never re-read as an
    unidentified page: no question, no count, and the attempt stays on
    record as a possible submission."""
    step = FormStep(URL, "Apply", "application", (), (), "fp")
    wf, asked, _engine = _wf(_ALIEN, {"PAGE_UNIDENTIFIED": "skip"}, results=[
        FormRunResult(NO_FORM, "no application form on this page", final_step=step,
                      steps=(StepRecord(0, step, (), advanced_by="Next"),))])
    wf._submit_journal = None
    ev = wf._apply_with_step_engine(_job(), ApplicationEvidence())
    assert "PAGE_UNIDENTIFIED" not in asked
    assert ev.outcome in ("UNKNOWN", "AMBIGUOUS"), ev.outcome
    assert wf._unidentified_streak == {}
