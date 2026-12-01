"""Is this the application form? Positive evidence, from the form reader.

The form reader (pagecomp ``forms._purpose``) recognises search boxes,
sign-in forms and filter panels, and calls every other visible form an
application. That default is right for the step after a step AA has already
advanced from (a step with only two yes/no questions is still part of the
application), but it is too generous for the first page AA lands on: the
2026-11-30 live run read MongoDB's site search ("Search products,
whitepapers…" and a menu) as an application form, and the 2026-11-27 run
read a Workable careers page's job search the same way.

An application asks who you are. So the first page counts as the
application only when its form asks for at least one identity item — a
name, an email address, a phone number, a résumé or cover letter — read from
structure first (an ``email``/``tel``/``file`` input, an ``autocomplete``
token) and from the reader's field type second. Structure works in every
language; the field types come from the reader's lexicon. Search boxes,
site menus and filter panels ask for none of these.

This is the route's test and the step engine's first-step test: one
predicate, two callers.
"""

from __future__ import annotations

from collections.abc import Iterable

from auto_apply.domain.applications.form_model import (
    FormQuestion,
    FormStep,
    QuestionKind,
)

#: Reader field types that identify the applicant.
IDENTITY_FIELD_TYPES = frozenset({
    "first_name", "last_name", "full_name", "middle_name", "email", "phone",
    "resume", "cover_letter",
})
#: Input types only an applicant form asks for (never a search or a filter).
IDENTITY_INPUT_TYPES = frozenset({"email", "tel", "file"})
#: HTML autocomplete tokens for the applicant's identity.
IDENTITY_AUTOCOMPLETE = frozenset({
    "name", "given-name", "family-name", "additional-name", "email", "tel",
    "tel-national", "tel-local",
})


def asks_identity(question: FormQuestion) -> bool:
    """Does this question ask who the applicant is?"""
    if question.kind == QuestionKind.FILE:
        return True
    if (question.input_type or "").lower() in IDENTITY_INPUT_TYPES:
        return True
    tokens = set((question.autocomplete or "").lower().split())
    if tokens & IDENTITY_AUTOCOMPLETE:
        return True
    return (question.field_type or "") in IDENTITY_FIELD_TYPES


def identity_questions(questions: Iterable[FormQuestion]) -> list[FormQuestion]:
    return [q for q in questions if asks_identity(q)]


def is_application_entry(step: FormStep | None) -> bool:
    """Is ``step`` the start of an application: a form the reader calls an
    application that also asks who the applicant is?"""
    if step is None or not step.has_form:
        return False
    return bool(identity_questions(step.questions))


__all__ = [
    "IDENTITY_AUTOCOMPLETE",
    "IDENTITY_FIELD_TYPES",
    "IDENTITY_INPUT_TYPES",
    "asks_identity",
    "identity_questions",
    "is_application_entry",
]
