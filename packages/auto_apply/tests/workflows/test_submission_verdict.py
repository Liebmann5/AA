"""What AA concludes after clicking Submit (live run 2026-11-26).

"The address changed" is measured from the form's own address at the click,
never from ``job.url``: for jobs found through a search engine that is a
redirect link, so every page "differs" from it and every click read as
"probably submitted".

Phase 1: the verdict is the first-arrival posterior (``outcome_evidence``),
over a short window here so the watch runs to its end. The fixed ladder's
numbers these replace: AMBIGUOUS 0.35, PROBABLY_SUBMITTED 0.65.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from auto_apply.domain.services.page_signature import left_page
from auto_apply.domain.models.application_evidence import ApplicationEvidence
from auto_apply.domain.models.job import Job

from .test_submission_gate import _workflow

FORM = "https://apply.workable.com/acme/j/ABC123/apply/"
REDIRECT_JOB = Job(title="Engineer", company="Acme", source="google",
                   url="https://www.google.com/goto?url=CAESxyz&gsessionid=q")


def _autonomous() -> MagicMock:
    policy = MagicMock()
    policy.should_pause.return_value = False
    return policy


FORM_PAGE = ("<html><body><form><input name='a'><input name='b'><input name='c'>"
             "<button type='submit'>Submit application</button></form></body></html>")


def _instant_observer() -> MagicMock:
    observer = MagicMock()
    observer.wait_for_dom_stable.return_value = True
    return observer


def _after_click(url: str, text: str) -> ApplicationEvidence:
    port = MagicMock()
    wf = _workflow(interrupt_policy=_autonomous(), interaction_port=port)
    wf._browser.current_url = FORM
    wf._browser.page_source = FORM_PAGE
    wf._browser.title = "Apply"
    wf._dom_observer = _instant_observer()
    wf._config = {"applications": {"outcome_watch_s": 0.3, "outcome_poll_ms": 100}}

    def click(*a, **k):
        wf._browser.current_url = url
        wf._browser.page_source = f"<html><body><main>{text}</main></body></html>"

    port.click.side_effect = click
    return wf._submit_application(REDIRECT_JOB, ApplicationEvidence())


def test_same_form_address_and_no_confirmation_is_ambiguous_not_submitted() -> None:
    ev = _after_click(FORM, "<form><input name='a'><input name='b'><input name='c'></form>")
    assert ev.outcome == "AMBIGUOUS"
    assert ev.confidence == pytest.approx(0.385, abs=0.002)  # nothing by the window's end


def test_moving_off_the_form_without_a_confirmation_is_probably_submitted() -> None:
    ev = _after_click("https://apply.workable.com/acme/j/ABC123/apply/success", "Done")
    assert ev.outcome == "PROBABLY_SUBMITTED"
    assert ev.confidence == pytest.approx(0.789, abs=0.002)  # departure alone


def test_a_confirmation_on_the_same_address_is_submitted() -> None:
    ev = _after_click(FORM, "Thank you for applying! We have received your application.")
    assert ev.outcome == "SUBMITTED"


@pytest.mark.parametrize(("before", "after", "left"), [
    (FORM, FORM, False),
    (FORM, FORM.rstrip("/"), False),
    (FORM, FORM + "?utm=x#top", False),
    (FORM, "https://apply.workable.com/acme/j/ABC123/apply/success", True),
    (FORM, "https://www.acme.example/thanks", True),
    ("", FORM, False),
    (FORM, "", False),
])
def test_left_the_form(before: str, after: str, left: bool) -> None:
    assert left_page(before, after) is left
