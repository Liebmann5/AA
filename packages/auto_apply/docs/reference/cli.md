---
title: Command-Line Reference
status: reviewed
last_verified: 2026-12-25
verified_against: "src/auto_apply/main.py, adapters/primary/cli/plan_screen.py, domain/options/models.py"
audience: everyone
---

# Command-Line Reference

Two entry points are declared and behave identically:

```bash
python -m auto_apply      # module entry
auto-apply                # console script, available after install
```

## Flags

| Flag | Argument | Effect |
| --- | --- | --- |
| `--cli` | — | Run the terminal interface instead of the GUI |
| `--debug` | — | Verbose debug logging |
| `--check-config` | — | Print an environment and capability summary — including resolved data/log paths and the active motion profile — then exit |
| `--check-policy` | — | Inspect install trust tier, Python isolated mode (`-I`), OS mandatory and recommended policy stores, and pre-profile option defaults offline (creates zero directories; exits `78` if a mandatory policy store is invalid) |
| `--profile` | `NAME_OR_PATH` | Use a named profile or a profile file for this run |
| `--portable` | — | Store all data in `./data/` relative to the working directory |
| `--seed` | `N` | Deterministic mode. Identical configuration produces identical execution traces |
| `--export-research` | — | Export collected research signals and exit, without running a session |
| `--export-format` | `csv` \| `ndjson` \| `parquet` | Output format for `--export-research`. Default `csv` |
| `--research-summary` | — | Print what the discovery research tables hold, then exit. Read-only; starts no session |
| `--replay` | folder | Re-run text extraction and the research detectors over a folder of kept page copies (`*.warc.gz`) — no browser, network or research key — and write `replay.jsonl`, `manifest.json` and `environment.json`. Same folder + same AA version = same bytes on any machine. See [Reproducibility](../REPRODUCIBILITY.md#replay-the-reproducible-step). Exits 0, or 2 when the folder does not exist |
| `--replay-out` | folder | Where `--replay` writes. Default: `reports/replay_<corpus digest>` in AA's data folder |
| `--research` | — | Open the interactive research screen (see whether research is on, read the consent text, agree, withdraw with optional export-then-delete, page copies, export), then exit. Needs no profile; starts no session |
| `--label` | — | Label saved pages and log the applications you make by hand. See [Labelling](../user_guide/labelling.md) |
| `--search` | — | Open the interactive search builder (compose a verified engine, platform or company search), then exit. No session, no automation. Scripted flags take precedence |
| `--search-surface` | `NAME` | Scripted builder: search surface (`google`, `bing`, `duckduckgo`, `indeed`, `linkedin`; default `google`) |
| `--search-platform` | `NAME` | Scripted builder: a hiring platform — builds a `site:`-restricted engine search |
| `--search-company` | `URL` | Scripted builder: a company careers-page URL — scopes the search to that tenant |
| `--search-terms` | `TEXT` | Exact words or phrases, comma separated |
| `--search-any-of` | `TEXT` | Alternatives, comma separated (where the surface supports them) |
| `--search-exclude` | `TEXT` | Words to exclude, comma separated |
| `--search-in-title` | `TEXT` | Words that must appear in the title |
| `--search-location` | `TEXT` | Location, for surfaces that take one |
| `--search-option` | `KEY=VALUE` | A surface option (repeatable), e.g. `date=day` |
| `--search-open` | — | Open the built link in your browser (remembers the query) |
| `--search-keep` | — | Remember the built query without opening it |
| `--search-recent` | — | List your recent built searches, then exit |
| `--search-clear-recent` | — | Forget every remembered search, then exit |
| `--encrypt-profile` | — | Encrypt the current plaintext profile into a `.vault` file behind a master password |
| `--platforms` | `NAMES` | Hiring platforms for automated site-restricted search this session, comma-separated (e.g. `--platforms jobvite`). `none` disables platform targeting. Only measured or vendor-verified platforms are ever planned |
| `--print-plan` | — | Print what a session would search (engines, platforms, queries, budget) and exit. Offline; starts no session and no browser. Composes with `--profile`, `--seed` and `--platforms` |

## Building a search

```bash
python -m auto_apply --search
python -m auto_apply --search-platform workday --search-terms "Software Engineer"
python -m auto_apply --search-company "https://holisticai.bamboohr.com/careers/59" --search-open
python -m auto_apply --search-recent
```

Composes verified engine, platform (`site:`-restricted) and tenant-scoped
company searches. What a surface cannot express is refused in plain words —
never silently dropped. Copy, open and keep are the only actions that remember
a query (five, deduplicated, in your data home; `--search-clear-recent` forgets
them).

## Previewing the plan

```bash
python -m auto_apply --print-plan
python -m auto_apply --print-plan --profile default_profile
python -m auto_apply --print-plan --platforms jobvite
python -m auto_apply --print-plan --seed 42
```

Prints what a session would search — the engines, the platforms, the composed
queries and the session budget — then exits. Offline: no session, no browser,
no network. When `--profile` is supplied, `--print-plan` loads that exact
profile (exiting `1` if the named profile does not exist rather than falling
back to another profile). With no platforms chosen it shows the generic searches the session
will actually run. A profile must exist; without one the command says so and
exits non-zero. `--platforms` also applies to a real CLI session
(`python -m auto_apply --cli --platforms jobvite`); `none` disables platform
targeting for that session.

## Inspecting policy (`--check-policy`)

```bash
python -m auto_apply --check-policy
```

Runs offline with no browser, no database, no profile, and zero directory
creation. Prints `Install Trust Tier:`, `Python Isolated Mode (-I):`, and
`Mandatory OS Policy:`, followed by every inspected OS/recommended store status
and pre-profile option values (`(default)` labels, plus a separate section for
planned options). Use `--print-plan --profile <name>` to preview a session after
merging a specific user profile.

## Startup policy & path resolution

Mandatory OS policy and install trust tier are resolved **first** at startup
(`PolicyBootstrapService`) before logging is configured and before `RuntimePaths`
resolves or creates any data folder. When `allow_environment_overrides` is
locked to `false` (the default on `OS_ENFORCED` installs), `AA_DATA_DIR` and
other environment overrides are ignored from the first line of execution,
existing managed installs locate `<root>/data` from a verified `<root>/install.json`
manifest, and `--portable` is refused with exit code `78`. (`--uninstall` and
`--check-policy` dispatch before policy refusal so a malformed policy never
traps an installation.)

## Determinism

```bash
python -m auto_apply --cli --seed 42
```

`--seed N` derives an independent, reproducible random stream per namespace via
`SHA-256(seed:namespace)`. Runs with the same seed and the same configuration
make the same choices (provider order, timing). That does not make a live
session's research output repeatable — the sites change between visits; the
repeatable research step is `--replay`.

Without `--seed`, AA uses an unseeded generator. **That is the correct default
for real use** — a fixed seed makes your behaviour predictable to the sites you
visit.

## Portable mode

```bash
cd /media/usb/autoapply
python -m auto_apply --portable
```

Everything AA writes — profiles, database, logs, reports, caches — goes to
`./data/` next to the working directory. Equivalent to setting `AA_DATA_DIR`
yourself.

`[PARTIAL]` — portable mode runs, and `launch_portable.sh` has known containment
defects, including not setting `SE_CACHE_PATH`, which lets Selenium Manager
write a driver to the host's cache. See [STATUS.md](../STATUS.md) before relying
on "no traces on the host".

## Exporting research data

```bash
python -m auto_apply --export-research --export-format ndjson
```

Exits without running a session. `parquet` requires the `research` extra.
Exports only what you consented to collect; if you never opted in, the export is
empty. Format details are in
[research_module/data_format.md](../research_module/data_format.md).

## Encrypting a profile

```bash
python -m auto_apply --encrypt-profile
```

Prompts for a master password and writes a `.vault` file. **The plaintext
`.json` is deleted after a successful encryption.** There is no recovery path if
you forget the password — that is a property of the encryption, not an oversight.

## Environment variables

All `AA_*`, `GPT4ALL_MODELS_DIR`, and `AUDIT_DISCOVERY` overrides are gated by
`policy.allow_environment_overrides` (`False (default)` on `OS_ENFORCED`
installs, `True (default)` elsewhere), except `AA_SCREEN_READER` accessibility
hints when screen-reader mode is not locked:

| Variable | Effect |
| --- | --- |
| `AA_DATA_DIR` | Root for all data AA writes (`--portable` sets `./data` when environment overrides are permitted) |
| `AA_MANAGED_ROOT` | Managed installation root written by `install.ps1` / `install.sh` launchers |
| `AA_RANDOM_SEED` | Equivalent to `--seed` |
| `AA_BROWSER_PROFILE_DIR` | Override Chromium profile cache directory |
| `AA_GECKO_PROFILE_ROOT` | Override Firefox/Gecko profile root directory |
| `AA_TEMP_DIR` | Override AA temporary directory |
| `AA_BROWSER_BINARY_PATH` / `AA_FIREFOX_BINARY_PATH` / `AA_CHROMEDRIVER_PATH` | Custom browser/driver binary paths (also gated by `policy.allow_custom_browser_binaries`) |
| `AA_ALLOW_SYNCED_PROFILE` | Opt-in override (`1`/`true`/`yes`) permitting submissions when the data folder lies inside a cloud-synced root |
| `AA_SCREEN_READER` | Accessibility hint (`1`/`true`/`yes`) enabling linear no-redraw CLI output |
| `GPT4ALL_MODELS_DIR` | Directory containing local GPT4All model files (`gpt4all.models_dir`) |
| `AUDIT_DISCOVERY` | Enable per-query discovery math audit JSONL output (`developer.audit_discovery`) |
| `PYTHONIOENCODING` | CI sets `utf-8`. AA reconfigures the console itself, so this is belt and braces |

## Exit behaviour

`--check-config`, `--check-policy`, `--export-research`, `--research-summary`,
`--research`, `--replay`, `--label`, `--encrypt-profile`, `--print-plan` and
the `--search*` builder flags exit after completing their work; interactive
sessions run until you stop them.

| Exit code | Meaning |
| --- | --- |
| `0` | Command completed cleanly |
| `1` | General runtime, validation, or missing-profile failure |
| `2` | Invalid command-line syntax (`argparse`) or missing `--replay` input directory |
| `78` | **Policy failure or conflict (`POLICY_CONFLICT_EXIT_CODE` / `EX_CONFIG`):** a mandatory OS policy store had malformed syntax, unsafe permissions/symlinks, invalid field types, or unknown keys, or an explicit CLI flag / unverifiable managed root conflicted with an active mandatory policy lock |

`[PARTIAL]` — exit code `78` for mandatory policy store errors and CLI policy
conflicts, `--verify-research`'s `0`/`1`/`2`, and `--replay`'s `0`/`2` are
pinned; a full per-command exit-code table for remaining subcommands is
`[PLANNED]`.
