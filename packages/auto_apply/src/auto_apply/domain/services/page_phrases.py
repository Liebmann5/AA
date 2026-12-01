"""Phrase tables for page-outcome kinds — locale-keyed data a translator can extend.

These tables feed the ONE page verdict (domain/services/page_assessment.py),
which matches them on VISIBLE TEXT only — never raw page source, never the
page title. They are data, not logic: to add a language, add its locale key
("fr", "de", ...) with the same outcome kinds; to add an ATS, add its table
under the locale.

Matching unions EVERY locale and every ATS, on purpose: recognition must be
language-agnostic. A French confirmation page must confirm for an
English-profile user, and a Lever confirmation phrase confirms on a
Greenhouse page — the phrases are confirmation-shaped regardless of ATS.
The per-locale, per-ATS structure exists for translators and auditors, not
for matching.

The bar for a phrase, documented so translators hold it: a phrase belongs
here only if it does NOT appear in ordinary posting or form text. The
retired raw-source scan (application_evidence.ATS_CONFIRMATION_PATTERNS)
matched against page source and carried phrases that fail that bar; they
were curated out, not carried:

    dropped "your application" (bare)   — appears on every form page; a
        submission that never navigated read as SUBMITTED (0.85).
    dropped "thank you" (bare), "we'll be in touch",
        "thank you for your interest", "we'll review"
                                          — ordinary posting text.
    dropped "application status"          — a nav link on posting pages,
        misfired already-applied.
    dropped "you applied" (bare)          — matches questions and badges.
    tightened "we received" / "we have received" → "...your".
"""

from __future__ import annotations

#: Confirmation phrases, by locale then by ATS. Matched on visible text.
CONFIRMATION_PHRASES: dict[str, dict[str, tuple[str, ...]]] = {
    "en": {
        "greenhouse": (
            "thank you for applying",
            "application submitted",
        ),
        "lever": (
            "thank you for applying",
            "application received",
        ),
        "workday": (
            "application submitted",
            "your application has been submitted",
            "we have received your",
        ),
        "ashby": (
            "thanks for applying",
            "application submitted",
            "received your application",
        ),
        "icims": (
            "application was submitted",
            "successfully submitted",
        ),
        "taleo": (
            "application submission is confirmed",
            "thank you for completing",
            "application was submitted",
        ),
        "smartrecruiters": (
            "application received",
            "we received your",
        ),
        "brassring": (
            "your application has been submitted",
        ),
        "jobvite": (
            "application submitted",
        ),
        "linkedin": (
            "application sent",
            "added to your applied jobs",
        ),
        "generic": (
            "thank you for applying",
            "application submitted",
            "application received",
            "successfully submitted",
            "application sent",
            "successfully applied",
            "your application has been",
            "we have received your",
            "received your application",
        ),
    },
    # ── Beyond English (Phase 1) ─────────────────────────────────────────
    # Written by AA's maintainers from standard vocabulary and NOT yet
    # reviewed by native speakers (``CONFIRMATION_REVIEW``). The same bar
    # holds: only phrases that do not occur in ordinary posting or form
    # text — each names the application AND says it was sent or received.
    # A phrase alone can never make AA report "submitted": the outcome
    # model (``outcome_evidence``) needs a second, independent sign, and a
    # phrase already on the page before the click never counts.
    "es": {
        "generic": (
            "gracias por postularte",
            "gracias por tu postulación",
            "gracias por su postulación",
            "hemos recibido tu solicitud",
            "hemos recibido su solicitud",
            "tu solicitud ha sido enviada",
            "su solicitud ha sido enviada",
            "solicitud enviada correctamente",
            "postulación enviada",
            "candidatura enviada",
            "hemos recibido tu candidatura",
        ),
    },
    "de": {
        "generic": (
            "vielen dank für ihre bewerbung",
            "danke für deine bewerbung",
            "ihre bewerbung wurde erfolgreich",
            "deine bewerbung wurde erfolgreich",
            "ihre bewerbung ist bei uns eingegangen",
            "bewerbung erfolgreich übermittelt",
            "bewerbung erfolgreich gesendet",
        ),
    },
    "fr": {
        "generic": (
            "merci pour votre candidature",
            "nous avons bien reçu votre candidature",
            "votre candidature a bien été envoyée",
            "votre candidature a été envoyée",
            "votre candidature a bien été transmise",
            "candidature envoyée",
        ),
    },
    "it": {
        "generic": (
            "grazie per la tua candidatura",
            "grazie per la sua candidatura",
            "abbiamo ricevuto la tua candidatura",
            "la tua candidatura è stata inviata",
            "candidatura inviata",
        ),
    },
    "pt": {
        "generic": (
            "obrigado pela sua candidatura",
            "obrigada pela sua candidatura",
            "recebemos a sua candidatura",
            "recebemos sua candidatura",
            "sua candidatura foi enviada",
            "candidatura enviada com sucesso",
        ),
    },
    "nl": {
        "generic": (
            "bedankt voor je sollicitatie",
            "bedankt voor uw sollicitatie",
            "we hebben je sollicitatie ontvangen",
            "wij hebben uw sollicitatie ontvangen",
            "je sollicitatie is verzonden",
            "uw sollicitatie is verzonden",
        ),
    },
}

#: Who has checked each language's confirmation phrases. "baseline": built
#: and tested with AA on live runs. "unreviewed": standard vocabulary,
#: awaiting a native speaker. The outcome record stamps the evidence
#: version, so a result can be traced to the tables that produced it.
CONFIRMATION_REVIEW: dict[str, str] = {
    "en": "baseline",
    "es": "unreviewed", "de": "unreviewed", "fr": "unreviewed",
    "it": "unreviewed", "pt": "unreviewed", "nl": "unreviewed",
}

#: Confirmation signals in the URL itself. Not localized — paths do not
#: translate. Matched against the lowercased URL. The URL fragments that
#: used to sit in ATS_CONFIRMATION_PATTERNS pretending to be text phrases.
CONFIRMATION_URL_MARKERS: tuple[str, ...] = (
    "/confirmations/",
    "/thank-you",
    "/system/templates/selfapply/",
    "/web#action/viewjobpostings",
)

#: "You already applied" phrases, by locale. Matched on visible text.
ALREADY_APPLIED_PHRASES: dict[str, tuple[str, ...]] = {
    "en": (
        "you applied on",
        "you already applied",
        "already applied",
        "already submitted",
    ),
}

#: "This posting is closed" phrases, by locale. Matched on visible text.
CLOSED_PHRASES: dict[str, tuple[str, ...]] = {
    "en": (
        "no longer accepting",
        "job closed",
        "position filled",
        "position has been filled",
        "job is closed",
        "posting expired",
    ),
}


#: Accessible-name prefixes of third-party sign-in choices ("Sign in with
#: Microsoft", "Continue with Google"). Two or more such controls are the
#: sign-in-choices page shape (EC-42: F12 offered Microsoft and LinkedIn
#: sign-in and was read as a confirmation). Lowercase; matched at the start
#: of the name.
SIGN_IN_CHOICE_PREFIXES: dict[str, tuple[str, ...]] = {
    "en": ("sign in with", "log in with", "login with", "continue with", "sign up with"),
}
