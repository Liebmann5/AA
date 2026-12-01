"""Where am I, and has the page changed? One canonical page signature.

AA_ENGINE_MATH.md §9 (passive change detection). A page is summarised by a
canonical signature — its place (site and path), its kind, the questions it
shows (each with its prompt, kind and requiredness) and its step label — and
the signature is hashed. Two readings with different digests are different
pages, except for SHA-256 collisions. The signature answers three questions
for every engine: did this step advance, have I seen this page before, and
did the page change while an action was pending (a question appearing during
a review, for instance). It does **not** decide safety: callers decide what a
change means.

Before Phase 1 these answers came from three separate mechanisms that could
drift apart: the form reader's step fingerprint (``pagecomp_form._fp``), the
step engine's visible-question fingerprint (``FormStepEngine._visible_
fingerprint``) and the workflow's "did the address change" test
(``_left_the_form``). They all delegate here now.

Two digests, on purpose:

* ``structure_digest`` — place, kind, question keys and step label: exactly
  what the earlier fingerprints hashed, so "the step advanced" and "the form
  keeps returning to the same step" mean what they meant before. Prompts are
  left out because a page that re-renders a label (an error appended, a
  translation applied) has not moved on.
* ``content_digest`` — adds each question's normalised prompt, kind and
  requiredness. This is what binds an approval to what the person saw: a
  required question that appears while they review changes it.

The serialisation is versioned and typed, with fixed-width length prefixes
(the framing of the submit token's digest, AA_ENGINE_MATH.md §3), so no two
different signatures share a byte string. Prompts are normalised with the
comparators' text form (NFC, format characters removed, lower case,
whitespace collapsed — never NFKC), the same canonical form the token uses.

Pure and standard-library only; usable by any engine.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from auto_apply.domain.services.comparators import fold_text

#: Bump when the serialisation changes; part of every digest.
SIGNATURE_VERSION = 1
_MAGIC = b"AA-PAGESIG"
#: Hex characters kept from the SHA-256 digest: 96 bits, ample for comparing
#: pages within one application and short enough for a log line.
_DIGEST_CHARS = 24


def place(url: str) -> str:
    """The page's place: lowercase host plus path, without query, fragment or
    a trailing slash. A tracking parameter or a ``#top`` is not a new place.
    "" when the address cannot be parsed or is empty."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    path = (parts.path or "").rstrip("/")
    return f"{host}{path}" if host or path else ""


def left_page(before: str, after: str) -> bool:
    """Did the browser move to another place? Unknown on either side: no."""
    a, b = place(before), place(after)
    return bool(a and b) and a != b


@dataclass(frozen=True)
class QuestionSignature:
    """One question as the signature sees it: no answer value, ever."""

    key: str
    prompt: str = ""
    kind: str = ""
    required: str = ""


@dataclass(frozen=True)
class PageSignature:
    """A canonical summary of one page reading. ``place`` is the address
    without its fragment (the query is kept: some wizards move by it)."""

    place: str
    kind: str = ""
    questions: tuple[QuestionSignature, ...] = field(default=())
    step_label: str = ""

    def structure_digest(self) -> str:
        """Place, kind, question keys, step label (what changes when the step moves)."""
        return _digest(b"S", self, with_content=False)

    def content_digest(self) -> str:
        """Structure plus each question's prompt, kind and requiredness."""
        return _digest(b"C", self, with_content=True)

    def keys(self) -> frozenset[str]:
        return frozenset(q.key for q in self.questions)

    def appeared_since(self, earlier: PageSignature) -> tuple[QuestionSignature, ...]:
        """Questions this reading shows that ``earlier`` did not (by key)."""
        before = earlier.keys()
        return tuple(q for q in self.questions if q.key not in before)


def signature_of(url: str, kind: str, questions: Iterable[object] = (),
                 step_label: str = "", *, visible: Iterable[str] | None = None) -> PageSignature:
    """Build a signature from a reading. ``questions`` are objects with
    ``key`` and, optionally, ``label``, ``kind`` and ``required`` attributes
    (a ``FormQuestion``), or plain key strings. With ``visible``, only those
    keys count: the questions the person can actually see right now."""
    shown = None if visible is None else frozenset(visible)
    qs: dict[str, QuestionSignature] = {}
    for q in questions:
        if isinstance(q, str):
            key, prompt, qkind, req = q, "", "", ""
        else:
            key = str(getattr(q, "key", "") or "")
            prompt = fold_text(getattr(q, "label", "") or "")
            qkind = str(getattr(q, "kind", "") or "")
            req = str(getattr(q, "required", "") or "")
        if not key or (shown is not None and key not in shown):
            continue
        qs[key] = QuestionSignature(key, prompt, qkind, req)
    ordered = tuple(qs[k] for k in sorted(qs, key=lambda s: s.encode("utf-8", "surrogatepass")))
    # The step's address keeps its query (a wizard may move by "?step=2");
    # only the fragment is dropped. ``left_page`` is the coarser test.
    return PageSignature(place=(url or "").split("#", 1)[0],
                         kind=str(kind or ""), questions=ordered,
                         step_label=str(step_label or ""))


def _field(buf: list[bytes], value: str) -> None:
    data = value.encode("utf-8", "surrogatepass")
    buf.append(struct.pack(">Q", len(data)))
    buf.append(data)


def _digest(tag: bytes, sig: PageSignature, *, with_content: bool) -> str:
    buf: list[bytes] = [_MAGIC, struct.pack(">H", SIGNATURE_VERSION), tag]
    _field(buf, sig.place)
    _field(buf, sig.kind)
    _field(buf, sig.step_label)
    buf.append(struct.pack(">Q", len(sig.questions)))
    for q in sig.questions:
        _field(buf, q.key)
        if with_content:
            _field(buf, q.prompt)
            _field(buf, q.kind)
            _field(buf, q.required)
    return hashlib.sha256(b"".join(buf)).hexdigest()[:_DIGEST_CHARS]


__all__ = [
    "SIGNATURE_VERSION",
    "PageSignature",
    "QuestionSignature",
    "left_page",
    "place",
    "signature_of",
]
