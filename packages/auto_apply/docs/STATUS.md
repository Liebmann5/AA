---
title: Project Status
status: reviewed
last_verified: 2026-12-31
verified_against: "suite 4014 passed / 28 skipped / 1 xfailed on Windows; live runs 2026-12-26"
audience: everyone
---

# Project Status

**This page is the single source of truth for AutoApply's readiness.** Readiness
is asserted here and nowhere else. If another document contradicts this one,
this one is right and the other is a defect — please
[report it](https://github.com/Liebmann5/AA/issues/new?template=documentation.yml).

**Last verified:** 2026-12-31 · **Branch:** `work/side-task`

---

## One-line answer

AA is **pre-alpha**. It discovers and vets real job postings, fills forms, runs
from a USB stick, and has made its **first two confirmed submissions** (Workable,
confirmation emails received 2026-11-26). It has not yet submitted on any other platform.

---

## The headline measurement

First confirmed submissions: two applications on Workable-hosted forms in
November 2026, each confirmed by the employer's own confirmation email; both
emails arrived on 2026-11-26.

The last full live run measured before them:

| Outcome | Count |
| --- | --- |
| Application attempts | 18 |
| **Submissions** | **0** |
| Recorded as stopped by CAPTCHA | 13 |
| Recorded as stopped by a login wall | 5 |

**Correction (2026-09-10): the two "stopped by" numbers are not trustworthy.**
They came from a substring search over the page source — any page containing
the text `recaptcha` anywhere, including inside an HTML comment, was recorded
as a CAPTCHA. Hand triage of 20 pages that verdict flagged found 12 were
ordinary rendered job postings (every LinkedIn page sampled was a false
positive) and only 8 were real challenges. A later run recorded three vetted
postings as CAPTCHA_BLOCKED seconds after vetting had read real job text from
those same URLs. The "login wall" count was never triaged at all. The
challenge verdict has since been rebuilt on page structure — challenge
markup, form count, rendered content — with the page title deliberately
ignored, and the pause now happens in place, on the challenging page.

The conclusion previously drawn here — that "the binding constraint today is
*access*, not comprehension" — is **withdrawn**. The honest summary of that run
is: AA submitted 0 of 18 attempts, the reasons recorded for most of those
failures are unreliable, and re-measuring with the corrected verdict is the
next milestone. The 0 stands; the 13 and the 5 do not.

---

## Status vocabulary

Used on every significant claim in every AA document. **A claim with no marker is
a defect in that document.**

| Marker | Meaning |
| --- | --- |
| `[LIVE]` | On a real execution path, exercised by a live run |
| `[WIRED]` | Connected and tested, not yet proven in a live run |
| `[PARTIAL]` | Works in some conditions; the boundary is stated |
| `[ORPHAN]` | Built, has no consumer. Exists in the tree and runs nothing |
| `[PLANNED]` | Decided, not built |
| `[GOAL]` | Intended direction; no design has been committed |

---

## Subsystem readiness

### Core

| Subsystem | Status | Evidence / boundary |
| --- | --- | --- |
| Hexagonal layering | `[LIVE]` | Zero layer or core direct-I/O violations; primary surfaces import only `domain.*` and primary siblings; 12 stdlib-only units pinned for import-level liftability |
| Declarative option catalog & policy resolver | `[LIVE]` | Pure stdlib `OPTION_CATALOG` (`"(default)"` labels, `15` non-acting options marked `status="planned"` and pinned so every `active` option has a verified non-carrier runtime actor), timeless `PolicyResolver` separating mandatory locks from non-locking recommended defaults, pure stdlib `RuntimePaths` with zero import-time side effects, and generated ADMX/ADML/mobileconfig/JSON Schema templates |
| Composition root / dependency injection | `[LIVE]` | Whole object graph built in one file; blocked or disabled subsystems are not constructed |
| Priority-queue orchestrator | `[LIVE]` | Single event loop; priority bands per ADR-011 |
| SQLite persistence (WAL) | `[LIVE]` | 14 tables |
| Seeded reproducibility | `[LIVE]` | Per-namespace RNG streams; required-namespace set pinned |
| Event bus | `[PARTIAL]` | Publishes broadly; subscriber inventory is pinned with an explicit exemption ceiling |

### Discovery

| Subsystem | Status | Evidence / boundary |
| --- | --- | --- |
| Bing provider | `[LIVE]` | The only provider that has yielded real postings in a live run |
| Google provider | `[PARTIAL]` | Yielded 0 postings in the last two runs — opaque redirect architecture |
| Indeed provider | `[PARTIAL]` | Yielded 0 postings in the last two runs |
| SERP extraction behind a port | `[LIVE]` | DOM miner retained as a committed fallback |
| URL resolution (7-stage, vendor-free) | `[LIVE]` | detect → climb → identity → static → relocate → activate → classify |
| Discovery output persistence | `[LIVE]` | Stored at discovery; survives a run that skips vetting |
| ATS-targeted site-restricted search | `[PARTIAL]` | First live runs 2026-10-30: the plan ran exactly as previewed, pacing and engine benching behaved as designed (a CAPTCHA benched Google), and off-platform results were dropped and counted. **No job found yet**: Google's ordinary result cards are not read, and Bing ignores the Jobvite restriction ([Bible §21, LR-1 to LR-3](AA_ARCHITECTURE_BIBLE.md)). Only measured/vendor-verified platforms are planned (one today) |
| Company career-page mining | `[PARTIAL]` | Reachable for pasted careers URLs only |
| Pagination ("next page") | `[ORPHAN]` | Handlers exist, nothing constructs them |

### Vetting

| Subsystem | Status | Evidence / boundary |
| --- | --- | --- |
| Filter chain (title, location, skills, salary, throttling) | `[LIVE]` | |
| SpaCy semantic matching | `[LIVE]` optional | Behaviour changes measurably with and without the model — results are not comparable across the two |
| Local LLM for borderline decisions | `[WIRED]` optional | GPT4All; unproven at scale |

### Applications

| Subsystem | Status | Evidence / boundary |
| --- | --- | --- |
| Form field detection (mathematical DOM) | `[LIVE]` | Hungarian label-input pairing, structural hashing, honeypot detection |
| Form filling | `[PARTIAL]` | Carried through to two confirmed submissions on Workable (2026-11); other platforms not yet proven |
| Fail-closed submission gate | `[LIVE]` | Refuses rather than submitting unproven work (ADR-012) |
| **End-to-end submission** | **`[PARTIAL]`** | **2 confirmed on Workable** (employers' confirmation emails, 2026-11-26); 0 of 18 in the earlier full run; not yet shown on any other platform |
| Human-in-the-loop checkpoints | `[LIVE]` | CAPTCHA round trip verified live: gate opened, choice honoured, session resumed |
| Multi-page applications | `[WIRED]` | Advance logic exists; not proven past a real gate |

### Interfaces

| Subsystem | Status | Evidence / boundary |
| --- | --- | --- |
| Typed UI contract (`SessionRequest`) | `[LIVE]` | Both surfaces emit it (ADR-014) |
| CLI | `[LIVE]` | All four entry points, selectable exit axis |
| GUI (Tkinter) | `[LIVE]` | Parity with the CLI on entry points and labels |
| Activity stream | `[LIVE]` | Both dashboards poll the port (ADR-015) |
| Session history and results | `[LIVE]` | |
| Profile export / import | `[LIVE]` | Refuses overwrite without a flag; refuses path traversal |
| Autonomy control | `[LIVE]` | Two acknowledgements required; policy frozen at composition |
| `UIPort` has a typed consumer | `[WIRED]` | Both CLI and GUI surfaces consume `AppServices` and `UIPort` without importing `SessionController` or `composition_root` |

### Portability and deployment

| Subsystem | Status | Evidence / boundary |
| --- | --- | --- |
| Windows / macOS / Linux | `[LIVE]` | Six CI legs green |
| USB portable mode | `[PARTIAL]` | Runs; `launch_portable.sh` has known containment defects, including not setting `SE_CACHE_PATH` |
| PyInstaller one-file build | `[PLANNED]` | Documented, not produced |
| Docker (test image) | `[WIRED]` | Test harness only, not a deployment target |
| Admin policy (OS-native stores & `aa_policy.json`) | `[LIVE]` | Mandatory OS policy stores (`HKLM\SOFTWARE\Policies\AutoApply`, `/Library/Managed Preferences/org.autoapply.AutoApply.plist`, `/Library/Application Support/AutoApply/policies/policies.json`, `/etc/auto_apply/policies/policies.json`, plus load-time-verified admin-only `<APP_ROOT>/aa_policy.json`) fail closed with exit code `78` on unreadable paths, malformed syntax, bad permissions/symlinks, invalid schema types, non-acting domain/tool/platform rules, or unknown keys; user-writable `aa_policy.json` demoted with a startup notice to non-locking `recommended` defaults that seed brand-new profiles; offline `--check-policy` reports `InstallTrustTier`, `Python Isolated Mode (-I)`, enforced mandatory rules, and active vs planned options |
| **Zero-browser operation** | **removed** | A live browser is required; AA refuses a session rather than faking one (ADR-013) |

### Research

| Subsystem | Status | Evidence / boundary |
| --- | --- | --- |
| Signal detectors | `[LIVE]` | 29 detectors |
| Consent gate, versioned | `[LIVE]` | Off by default |
| PII anonymisation (salted SHA-256) | `[LIVE]` | Sentinel pin; see the known scope gap below |
| NDJSON / CSV / JSON-LD export | `[LIVE]` | |
| Whole-journey research key | `[PLANNED]` | Today's records are application-scoped; discovery and vetting losses are not yet joined |
| Post-submission outcome tracking | `[PLANNED]` | Deferred, **not cancelled**; the join key must never be dropped |

---

## Quality gates

| Gate | State |
| --- | --- |
| Test suite | **4014 passed, 28 skipped, 1 xfailed** |
| `ruff check src --select F821` | Clean |
| `mypy src/auto_apply` | Clean across 409 files |
| `mypy --explicit-package-bases tests` | Clean across 312 files |
| CI matrix | `{ubuntu, windows, macos}` × `{3.10, 3.11, 3.12, 3.13, 3.14, 3.15}` (18 legs) |
| CI blocking since | 2026-09-05 |
| Documentation gate | Added 2026-09-19 (ADR-017) |

---

## Known defects

Highest first. These are the reasons AA is not alpha.

| ID | Defect | Impact |
| --- | --- | --- |
| ~~L-6~~ | **Fixed 2026-12-06 (Slice 1):** `browser_lifecycle` snapshots and reaps `service.process` child trees on teardown and `_ManagedChrome` bounds cold-start CI hangs | Unattended suite returns cleanly |
| L-8 | Company names truncate to one character in exports (10 of 14 rows in one run) | Research output is degraded; recoverable from the URL |
| L-9 | The exported `source` column always reads `history` | Which engine found a job is lost — the column you most want, given that only Bing yields |
| ~~L-10~~ | **Fixed 2026-12-06 (Slice 1):** the export dialogue defaults to `dev_data/exports` outside the repository and warns plainly before writing unencrypted plaintext PII (encrypted `AES-256-GCM` export scheduled in Slice 4b) | Plaintext exports no longer land in `packages/` unannounced |
| L-7 | Discovery yield is Bing-only | Two of three providers return nothing |
| ~~L-5~~ | **Fixed 2026-09-10 (item 12A):** the challenge pause now happens in place, on the challenging page, before any outcome is recorded; a solve continues the same attempt | Remaining: prove it on a live run |
| ~~L-4~~ | **Fixed 2026-12-06 (Slice 1):** `(AgentState.IDLE, AgentState.ERROR_RECOVERY)` added to `VALID_TRANSITIONS` | Idle health signals transition cleanly |
| ~~L-1~~ | **Fixed (verified 2026-12-06, `choice_field.py` / `test_choice_field.py`):** optional `Literal` choice fields offer `(none)` first and save `None` cleanly in both GUI and CLI | Settings saves profiles with empty optional choices |
| ~~L-2~~ | **Fixed 2026-12-06 (Slice 1):** GUI onboarding passes `resume_path` through `make_portable_path`, matching `SettingsEditor` | Onboarding preserves `--portable` relative paths |
| ~~L-3~~ | **Fixed 2026-12-06 (Slice 1):** GUI onboarding warns and asks confirmation before saving when `resume_path` is left blank | Blank resume is no longer silent |
| F-9 | The PII sentinel pin does not cover the surface formatters | A formatter interpolating a profile field would slip through |
| F-10 | Authorisation evidence is in-memory only | The POLICY stamp exists during a run and not after it |

---

## What would change this page

| Milestone | Effect |
| --- | --- |
| One verified end-to-end submission | Applications move from `[GOAL]` to `[LIVE]`; the biggest blocker clears |
| L-6 fixed | The suite runs unattended; the release path opens |
| A second provider yields postings | Discovery stops being single-source |
| Five people who are not the maintainer run AA on their own machines | The definition of released is met |
| One full session on a 4 GB machine from a USB stick | The worst-case claim becomes measured rather than designed |

---

## How to check this page yourself

```bash
cd packages/auto_apply
uv run pytest tests -q -p no:cacheprovider -rs
uv run ruff check src --select F821 --output-format concise
uv run mypy --config-file ../../pyproject.toml src/auto_apply
uv run mypy --config-file ../../pyproject.toml --explicit-package-bases tests
```

If the numbers above no longer match, this page is stale. Updating it is part of
the change that made it stale, not a separate task.
