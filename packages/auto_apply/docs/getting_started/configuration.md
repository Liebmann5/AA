---
title: "Configuration"
status: reviewed
last_verified: 2026-12-25
verified_against: "domain/config.py, domain/options/catalog.py, domain/options/requests.py, infrastructure/policy_resolver.py"
audience: users
---

# Configuration

AutoApply runs out of the box with zero manual configuration — the Setup Wizard
creates your profile on first launch, and every option in `OPTION_CATALOG`
defaults to its safest setting (labelled `(default)`). This guide explains how
configuration layers combine, where profiles and data live, which environment
variables exist, and how institutional policies work.

---

## Configuration precedence

AutoApply resolves settings in strict priority order (highest first):

| Priority | Source | Purpose |
| -------- | ------ | ------- |
| 1 | **Low-resource hardware safety caps** | Protects low-RAM / low-CPU machines from heavy concurrency |
| 2 | **Mandatory OS policy** (`HKLM` / `Managed Preferences` / `/Library/Application Support` / `/etc`, or admin-only `aa_policy.json`) | Enforces device-wide locks on shared or institutional computers |
| 3 | **Explicit CLI flags** (`--platforms`, `--seed`, `--debug`, `--portable`) | Per-run overrides; conflicts with mandatory locks exit `78` |
| 4 | **Environment variables** (`AA_*`, `GPT4ALL_MODELS_DIR`, `AUDIT_DISCOVERY`) | Runtime overrides when `policy.allow_environment_overrides` is `true` |
| 5 | **User profile** (`<data_dir>/profiles/<name>.json`) | Your personal details, search preferences, and app settings |
| 6 | **Recommended policy** (`ProgramData` or user-writable `aa_policy.json`) | Editable organisation suggestions that seed new profiles without locking |
| 7 | **Catalog defaults** (`OPTION_CATALOG` / `runtime_defaults.yaml`) | Safest baseline values, always shown with `(default)` |

Run `python -m auto_apply --check-config` to print the resolved data directory,
log file path, and capability summary, or `python -m auto_apply --check-policy`
to inspect active trust tier and policy stores offline.

---

## User profile

Your profile is a JSON file stored in the `profiles/` subfolder of AutoApply's
resolved data directory.

### Data and profile locations

| Run mode | Default profile folder |
| -------- | ---------------------- |
| Managed install (`install.ps1` / `install.sh`) | `~/.auto_apply/data/profiles/<name>.json` |
| Source checkout (`packages/auto_apply`) | `packages/auto_apply/dev_data/profiles/<name>.json` |
| Portable mode (`--portable` or `PORTABLE` marker) | `./data/profiles/<name>.json` |

To select a specific profile by name or file path for a run, pass `--profile`:

```bash
python -m auto_apply --profile john-dev
python -m auto_apply --profile /path/to/my_profile.json
```

To relocate the entire AutoApply data directory (profiles, SQLite databases,
logs, reports, checkpoints, and browser caches), set `AA_DATA_DIR` before
launching.

### First-run wizard

The first time you launch AA, the Setup Wizard creates your profile
automatically.

### Minimal profile structure

```json
{
  "profile_name": "john-dev",
  "personal_info": {
    "first_name": "John",
    "last_name": "Doe",
    "email": "john@example.com",
    "phone_number": "555-0123",
    "street_address": "123 Main St",
    "city": "Portland",
    "state": "OR",
    "zip_code": "97201",
    "country": "United States",
    "resume_path": "resume.pdf",
    "cover_letter": null
  },
  "links": {
    "linkedin": null,
    "github": null,
    "portfolio": null
  },
  "education": [],
  "work_experience": [],
  "career_summary": "Experienced software engineer with 5 years...",
  "search_preferences": {
    "desired_job_titles": ["Software Engineer", "Backend Developer"],
    "preferred_locations": ["Remote"],
    "skills": ["Python", "Docker", "SQL"]
  },
  "application_preferences": {},
  "app_config": {},
  "politeness_settings": {}
}
```

### Key profile fields

| Section | Field | Purpose |
| ------- | ----- | ------- |
| `personal_info` | `resume_path` | Path to your resume (PDF, DOCX, or TXT; relative paths resolve portably) |
| `personal_info` | `cover_letter` | Path to a cover letter file, or raw cover-letter text |
| `work_experience` | `description` | Used by matching and optional local LLM tiers to answer open-ended questions |
| `search_preferences` | `desired_job_titles` | Job titles AA searches for and vets against |
| `search_preferences` | `skills` | Skills compared against posting requirements |
| `search_preferences` | `max_commute_miles` | Maximum one-way commute (`null` means no limit) |
| `app_config` | `preferred_browser` | `"chrome"`, `"firefox"`, `"edge"`, or `"any"` |
| `app_config` | `headless_mode` | `false (default)` shows the live browser window; `true` hides it |
| `app_config` | `max_applications_per_session` | Ceiling on applications per session (`25 (default)`; `0` blocks all submissions) |
| `app_config` | `daily_application_limit` | Ceiling on applications per local calendar day (`50 (default)`; `0` blocks all submissions) |
| `app_config` | `search_platforms` | Hiring platforms targeted by automated site-restricted search (`null` inherits; `[]` disables) |
| `politeness_settings` | `respect_robots_txt` | `true (default)` (`[PLANNED]` runtime `robots.txt` enforcement gate; see [STATUS.md](../STATUS.md)) |

### Profile encryption (`[PARTIAL]`)

`python -m auto_apply --encrypt-profile` prompts interactively for a password on
the terminal (passwords are not accepted via CLI flags or environment variables,
which would expose them in shell history and process listings). See
[STATUS.md](../STATUS.md) for current readiness boundaries before relying on
profile encryption in production.

### External profiles and USB drives (`[PARTIAL]`)

You can load a profile JSON directly from a removable drive with
`python -m auto_apply --profile <path-to-profile.json>`, or run with
`--portable` / `AA_DATA_DIR` pointing to a folder on the drive so profiles,
databases, logs, and AA caches use that data directory. See
[STATUS.md](../STATUS.md) for current USB host-trace containment boundaries.

---

## Registered environment variables

All environment overrides are optional and are honoured when
`policy.allow_environment_overrides` is `true` (`True (default)` on personal and
portable runs; `False (default)` on `OS_ENFORCED` system installs):

| Variable | Default | Description |
| -------- | ------- | ----------- |
| `AA_DATA_DIR` | Mode-dependent (`~/.auto_apply/data`, `dev_data`, or `./data`) | Root directory for profiles, databases, logs, checkpoints, reports, and caches |
| `AA_MANAGED_ROOT` | *(set by managed launcher)* | Managed installation root directory |
| `AA_RANDOM_SEED` | *(unseeded)* | Deterministic random seed (equivalent to `--seed N`) |
| `AA_BROWSER_PROFILE_DIR` | `<AA_DATA_DIR>/cache/chromium_profile` | Chromium browser profile directory |
| `AA_GECKO_PROFILE_ROOT` | `<AA_DATA_DIR>/cache/gecko_profile_root` | Firefox/Gecko temporary profile parent directory |
| `AA_TEMP_DIR` | `<AA_DATA_DIR>/tmp` | AutoApply temporary directory |
| `AA_BROWSER_BINARY_PATH` | *(auto-detected)* | Explicit Chromium/Chrome binary path (gated by `allow_custom_browser_binaries`) |
| `AA_FIREFOX_BINARY_PATH` | *(auto-detected)* | Explicit Firefox binary path (gated by `allow_custom_browser_binaries`) |
| `AA_CHROMEDRIVER_PATH` | *(auto-detected)* | Explicit ChromeDriver binary path (gated by `allow_custom_browser_binaries`) |
| `AA_ALLOW_SYNCED_PROFILE` | `false` | Opt in (`1`/`true`/`yes`) to allow submissions from a cloud-synced data directory |
| `AA_SCREEN_READER` | `false` | Accessibility hint (`1`/`true`/`yes`) enabling linear screen-reader CLI output |
| `GPT4ALL_MODELS_DIR` | `<AA_DATA_DIR>/cache/gpt4all` | Directory for local GPT4All model files |
| `AUDIT_DISCOVERY` | `false` | Write per-query discovery math audit JSONL files (`1`/`true`/`yes`) |

### Third-party cache variables for portable launcher scripts

When bundling third-party optional libraries on a USB drive, launchers can also
redirect external library caches onto the drive:

```batch
@echo off
set "AA_DATA_DIR=%~dp0data"
set "AA_BROWSER_PROFILE_DIR=%~dp0data\cache\chromium_profile"
set "AA_TEMP_DIR=%~dp0data\tmp"
set "GPT4ALL_MODELS_DIR=%~dp0data\cache\gpt4all"
set "SE_CACHE_PATH=%~dp0data\cache\selenium"
set "SE_AVOID_STATS=true"
set "HF_HOME=%~dp0data\cache\huggingface"
set "PLAYWRIGHT_BROWSERS_PATH=%~dp0data\bin\pw-browsers"
set "SPACY_DATA=%~dp0data\cache\spacy"
set "TORCH_HOME=%~dp0data\cache\torch"
```

AutoApply also sets `SE_AVOID_STATS=true` and `SE_CACHE_PATH` before Selenium
driver creation so Selenium Manager telemetry stays disabled even if launched
without a wrapper script. For verbose debug logging, pass `--debug` on the
command line (subject to `policy.allow_debug_unredacted_console`).

---

## Admin policy

Administrators on shared, school, or library machines can enforce mandatory
locks via OS-native policy stores (`HKLM\SOFTWARE\Policies\AutoApply` on
Windows, `/Library/Managed Preferences/org.autoapply.AutoApply.plist` or
`/Library/Application Support/AutoApply/policies/policies.json` on macOS,
`/etc/auto_apply/policies/policies.json` on Linux) or an administrator-owned
`aa_policy.json`. User-writable `aa_policy.json` files act as editable
recommended defaults rather than mandatory locks.

See the [Admin Policy Guide](../user_guide/admin_policy.md) for deployment
templates, permissions, and `--check-policy` verification.

---

## Automated site-restricted search

AA can aim its automated discovery at specific hiring platforms, composing
`site:`-restricted queries from the search-surface catalog. The feature is
off by default and layered:

| Layer | Setting | Default |
| ----- | ------- | ------- |
| App-wide | `discovery.use_ats_site_search` | `false (default)` |
| App-wide | `discovery.ats_platforms` | `[] (default)` — platform names from `resources/ats/` |
| App-wide | `discovery.site_search_strategy` | `per_platform (default)` — one query per platform per engine per title/location |
| Per profile | `app_config.search_platforms` | `null` inherits; `[]` disables; a list targets exactly those platforms |
| Per session | the wizard's platform question, or `--platforms` | unset inherits |
| Per machine | `AdminPolicy.search_platforms` | `null` (no lock); a list locks the set, `[]` locks it off |

Precedence, highest first: **mandatory OS policy lock → this session's choice →
profile setting → recommended policy default → catalog default**.

Only platforms whose search restriction is **measured by hand or documented
by the vendor** are ever planned; the rest are refused, and unknown platform
names are dropped with a printed note at session setup, never silently.
