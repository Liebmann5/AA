"""Did the submission go through? The first-arrival evidence model.

AA_ENGINE_MATH.md §6, built. After a click that may send an application AA
watches six **channels** (a confirmation phrase, a confirmation address
marker, a change of address, a success page, the form disappearing, an
error shown on the form) and notes when each one **first** appears. One
observation per channel, never one per poll: polling a page that stays the
same does not add evidence.

**First arrival, not presence.** A channel counts only if it was absent in
the reading taken just before the click and present after it. A "thank you
for applying" line that was already on the form page, or an empty alert box
the site always renders, therefore never counts. This is what makes a
phrase channel usable at all: §6 warns that "thank you" also appears on
error pages, and a phrase that was already there says nothing about the
click.

**Groups.** Channels that are not independent are merged into one group
whose firing time is the earliest of its members (§6):

* ``confirmation`` — a confirmation phrase, or the success-page verdict
  (which is made from those same phrases);
* ``departure`` — the address changed, a confirmation address marker
  appeared, or the form went away (a new address and a vanished form
  usually come together, and a marker implies a new address);
* ``rejection`` — the form shows an error.

**The model.** For each group, ``p_sub`` is the chance it fires within the
watch window when the site took the application and ``p_not`` the chance
when it did not. A group that fired multiplies the odds by
``p_sub / p_not``; a group that has not fired by time ``t`` multiplies them
by its survival ratio ``S_sub(t) / S_not(t)``, with ``S(t) = 1 − p·min(1,
t/T)``. That is the §6 likelihood under one stated approximation: within
the window, firing times have the same shape under both hypotheses, so time
itself carries no evidence until it is measured (the shape cancels; only
"fired yet or not" remains).

**Pessimistic priors, not measurements.** No outcome data had labels when
this was written, so the numbers below are deliberately pessimistic
choices, not estimates (§6: use pessimistic ``q`` until labels exist). They
are chosen so that:

* no single group can reach SUBMITTED on its own (the strongest likelihood
  ratio, 10, is below the 19 that P ≥ 0.95 needs from even odds);
* a confirmation together with a departure reaches SUBMITTED — the same
  verdict the earlier fixed ladder gave for that case;
* a departure alone reads PROBABLY_SUBMITTED and a phrase alone
  PROBABLY_SUBMITTED (the fixed ladder called a phrase alone SUBMITTED: the
  one deliberate change of verdict, because one phrase match cannot carry
  that weight, §6 correction);
* an error on the form vetoes SUBMITTED even beside a confirmation phrase
  (negative evidence outranks positive);
* nothing at all by the end of the window leaves the posterior below even
  (0.39), which is AMBIGUOUS, and the Phase 0 settlement records it
  UNKNOWN: silence never establishes "not sent" (§6).

All three verdicts above PROBABLY are blocking outcomes, so these numbers
change what AA *reports*, never what it may do again: every outcome after a
dispatch already blocks reapplying.

**The stopping rule** (the myopic rule of §6, applied with one-sided
costs): stop as soon as the posterior reaches SUBMITTED; stop when the form
shows an error and nothing positive has happened (nothing more will change
without the person); otherwise watch until the window ``T`` ends. The fixed
"stop when the page goes quiet" rule this replaces stopped after about
three seconds on the 2026-11-30 Destinus submission, before a confirmation
could arrive.

**The window ``T``** is the measured value once enough data exists, and the
configured fallback (15 s) until then: see ``watch_window_ms``.

Pure and standard-library only.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser

from auto_apply.domain.services.apply_target import page_has_fillable_form
from auto_apply.domain.services.page_assessment import confirmation_evidence
from auto_apply.domain.services.page_signature import left_page

#: Stamped into every outcome record, so a result can be traced to the
#: priors and rules that produced it.
EVIDENCE_VERSION = "first-arrival-1/pessimistic-1"

CONFIRMATION = "confirmation"
DEPARTURE = "departure"
REJECTION = "rejection"

#: Each channel's group (§6: correlated channels merged).
GROUP_OF: dict[str, str] = {
    "confirmation_phrase": CONFIRMATION,
    "success_page": CONFIRMATION,
    "url_marker": DEPARTURE,
    "url_change": DEPARTURE,
    "form_gone": DEPARTURE,
    "error_banner": REJECTION,
}
CHANNELS: tuple[str, ...] = tuple(GROUP_OF)


@dataclass(frozen=True)
class GroupPrior:
    """Chance the group fires within the window: sent (``p_sub``) or not."""

    p_sub: float
    p_not: float


#: Deliberately pessimistic (see the module docstring for what each is
#: chosen to guarantee). ``confirmation.p_not`` = 0.05 is a pessimistic
#: false-fire rate for a NEW confirmation phrase after a click; ``departure.
#: p_not`` = 0.20 allows for single-page sites that change address on a
#: validation error or a session timeout; ``rejection.p_sub`` = 0.05 allows
#: for an unrelated alert after a good submit.
PESSIMISTIC_PRIORS: Mapping[str, GroupPrior] = {
    CONFIRMATION: GroupPrior(p_sub=0.50, p_not=0.05),
    DEPARTURE: GroupPrior(p_sub=0.60, p_not=0.20),
    REJECTION: GroupPrior(p_sub=0.05, p_not=0.60),
}
#: An authorised click alone says nothing either way.
PRIOR_SUBMITTED = 0.5
SUBMITTED_AT = 0.95
PROBABLY_AT = 0.75

#: How many submissions with a known arrival time switch the measured
#: window on. With n independent arrival times, the chance that all of them
#: fall below the 95th percentile of the arrival-time distribution is
#: 0.95**n; at n = 59 that is 0.048 < 0.05. So the largest of 59 arrival
#: times is, with at least 95 % confidence, at or beyond the 95th
#: percentile — whatever the distribution (an order-statistic bound, no
#: shape assumed).
ARRIVAL_COVERAGE = 0.95
ARRIVAL_CONFIDENCE = 0.95
ARRIVALS_NEEDED = math.ceil(math.log(1 - ARRIVAL_CONFIDENCE) / math.log(ARRIVAL_COVERAGE))


# ─────────────────────────────────────────────────────────────────────────────
# Reading one page sample
# ─────────────────────────────────────────────────────────────────────────────

class _ErrorProbe(HTMLParser):
    """A control marked invalid, or an alert region with text in it."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.invalid = False
        self.alert_text = False
        self._alert_depth = 0
        self._skip_depth = 0
        self._stack: list[tuple[str, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        marked_invalid = a.get("aria-invalid", "").strip().lower() == "true"
        is_control = (tag in ("input", "select", "textarea")
                      or a.get("role", "").lower() in ("combobox", "textbox", "listbox"))
        if marked_invalid and is_control:
            self.invalid = True
        if tag in ("script", "style", "template"):
            self._skip_depth += 1
        is_alert = (a.get("role", "").lower() == "alert"
                    or a.get("aria-live", "").lower() == "assertive")
        hidden = "hidden" in a or a.get("aria-hidden", "").lower() == "true"
        if tag in ("br", "img", "input", "hr", "meta", "link", "source", "wbr"):
            return
        opens_alert = is_alert and not hidden
        self._stack.append((tag, opens_alert))
        if opens_alert:
            self._alert_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "template") and self._skip_depth:
            self._skip_depth -= 1
        while self._stack:
            name, alert = self._stack.pop()
            if alert:
                self._alert_depth -= 1
            if name == tag:
                break

    def handle_data(self, data: str) -> None:
        if self._alert_depth > 0 and not self._skip_depth and data.strip():
            self.alert_text = True


def _form_error_shown(html: str) -> bool:
    probe = _ErrorProbe()
    try:
        probe.feed(html or "")
        probe.close()
    except Exception:
        pass
    return probe.invalid or probe.alert_text


def page_channels(*, pre_url: str, url: str, html: str) -> frozenset[str]:
    """The channels one page reading shows. Pure; never raises."""
    out: set[str] = set()
    try:
        phrases, markers = confirmation_evidence(url=url, html=html)
    except Exception:
        phrases, markers = (), ()
    if phrases:
        out.add("confirmation_phrase")
    if markers:
        out.add("url_marker")
    if left_page(pre_url, url):
        out.add("url_change")
    try:
        has_form = page_has_fillable_form(html or "")
    except Exception:
        has_form = True  # unknown is never "the form went away"
    if not has_form:
        out.add("form_gone")
        if phrases or markers:
            out.add("success_page")
    elif _form_error_shown(html):
        out.add("error_banner")
    return frozenset(out)


# ─────────────────────────────────────────────────────────────────────────────
# First arrival
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class FirstArrival:
    """First-firing times after an action, against the reading before it."""

    baseline: frozenset[str] = frozenset()
    first_ms: dict[str, int] = field(default_factory=dict)

    def observe(self, channels: Iterable[str], t_ms: int) -> None:
        for channel in channels:
            if channel in self.baseline or channel not in GROUP_OF:
                continue
            self.first_ms.setdefault(channel, max(0, int(t_ms)))

    def groups(self) -> dict[str, int]:
        """Each fired group with its earliest member's time."""
        out: dict[str, int] = {}
        for channel, ms in self.first_ms.items():
            group = GROUP_OF[channel]
            out[group] = min(ms, out.get(group, ms))
        return out

    def first_positive_ms(self) -> int | None:
        """When the first positive group fired (the arrival time), if any."""
        g = self.groups()
        times = [g[k] for k in (CONFIRMATION, DEPARTURE) if k in g]
        return min(times) if times else None


# ─────────────────────────────────────────────────────────────────────────────
# Posterior, verdict, stopping rule, window
# ─────────────────────────────────────────────────────────────────────────────

def posterior(fired: Mapping[str, int], t_ms: int, window_ms: int, *,
              priors: Mapping[str, GroupPrior] = PESSIMISTIC_PRIORS,
              prior: float = PRIOR_SUBMITTED) -> float:
    """P(the site took the application | what was seen by ``t_ms``)."""
    frac = 1.0 if window_ms <= 0 else min(1.0, max(0.0, t_ms / window_ms))
    log_odds = math.log(prior / (1.0 - prior))
    for group, gp in priors.items():
        if group in fired:
            log_odds += math.log(gp.p_sub / gp.p_not)
        else:
            s_sub = 1.0 - gp.p_sub * frac
            s_not = 1.0 - gp.p_not * frac
            log_odds += math.log(s_sub / s_not)
    return 1.0 / (1.0 + math.exp(-log_odds))


def verdict(p: float) -> str:
    """The outcome word for a posterior: SUBMITTED, PROBABLY_SUBMITTED or
    AMBIGUOUS (recorded UNKNOWN by the Phase 0 settlement after a dispatch)."""
    if p >= SUBMITTED_AT:
        return "SUBMITTED"
    if p >= PROBABLY_AT:
        return "PROBABLY_SUBMITTED"
    return "AMBIGUOUS"


def stop_reason(fired: Mapping[str, int], t_ms: int, window_ms: int) -> str:
    """Why to stop watching now, or "" to keep watching."""
    if posterior(fired, t_ms, window_ms) >= SUBMITTED_AT:
        return "decisive"
    if REJECTION in fired and CONFIRMATION not in fired and DEPARTURE not in fired:
        return "rejected"
    if t_ms >= window_ms:
        return "window"
    return ""


def watch_window_ms(arrivals: Iterable[int], *, fallback_ms: int,
                    ceiling_ms: int) -> tuple[int, str]:
    """The watch window and where it came from (``fallback`` or ``measured``).

    ``arrivals`` are the first-positive firing times (ms) of past attempts
    known to have gone through. Until there are ``ARRIVALS_NEEDED`` of them
    the window is the configured fallback. From then on it is the largest
    arrival time (see ``ARRIVALS_NEEDED`` for why that bound holds), never
    above ``ceiling_ms``.

    Known limit, stated: arrivals are only seen inside the window that was
    in force, so a window learned this way can shrink toward what the data
    supports but never grow past the fallback by itself.
    """
    xs = [int(x) for x in arrivals if isinstance(x, (int, float)) and x >= 0]
    if len(xs) < ARRIVALS_NEEDED:
        return int(fallback_ms), "fallback"
    return max(1, min(max(xs), int(ceiling_ms))), "measured"


__all__ = [
    "ARRIVALS_NEEDED",
    "CHANNELS",
    "CONFIRMATION",
    "DEPARTURE",
    "EVIDENCE_VERSION",
    "FirstArrival",
    "GROUP_OF",
    "GroupPrior",
    "PESSIMISTIC_PRIORS",
    "PROBABLY_AT",
    "REJECTION",
    "SUBMITTED_AT",
    "page_channels",
    "posterior",
    "stop_reason",
    "verdict",
    "watch_window_ms",
]
