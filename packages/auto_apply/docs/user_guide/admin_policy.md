---
title: "Admin Policy"
status: reviewed
last_verified: 2026-12-25
verified_against: "domain/options/catalog.py, domain/options/policy_validator.py, domain/options/policy_templates.py, adapters/secondary/security/os_policy_sources.py, infrastructure/policy_bootstrap.py, infrastructure/policy_resolver.py"
audience: users
---

# Admin Policy

An **Admin Policy** lets an institutional administrator or device owner govern
AutoApply's behaviour across two distinct tiers:

1. **Mandatory (`enforcement_tier: "mandatory"`):** Enforced locks loaded from
   an operating-system-protected policy store (or an application-folder
   `aa_policy.json` verified at load time to be modifiable only by
   administrators/root). Mandatory locks clamp conflicting stored settings in
   memory without altering user files on disk and refuse conflicting explicit
   CLI flags with exit code **`78`**.
2. **Recommended (`enforcement_tier: "recommended"`):** Organisation-suggested
   defaults loaded from recommended stores or user-writable `aa_policy.json`
   files. Recommended policies **never lock** UI controls, never clamp an
   existing user profile's chosen settings, and seed initial defaults when a
   new profile is created (`Suggested by your organisation (..., editable)`).

---

## Precedence and startup order

AutoApply resolves mandatory OS policy and install trust tier **first** at
startup — before logging is configured, before directories are created, and
before any profile loads — so locks such as `allow_environment_overrides: false`
and `allow_debug_unredacted_console: false` govern the process from its first
action (`--uninstall` and `--check-policy` always run first so a broken policy
never traps a machine):

```
Low-Resource Hardware Safety Caps
    ↑
Mandatory OS Policy Locks     (HKLM / Managed Preferences / /Library/Application Support / /etc / admin-only aa_policy.json)
    ↑
Explicit CLI Option Requests  (refused with exit code 78 on mandatory lock conflict)
    ↑
Environment Option Requests   (gated by allow_environment_overrides; default false on OS_ENFORCED)
    ↑
Stored Profile Settings       (clamped in memory by mandatory locks; disk file untouched)
    ↑
Recommended Policy Defaults   (seeds new profiles and unset options; never locks or overrides existing profiles)
    ↑
OptionCatalog / Runtime Defaults (safest choice labelled "(default)")
```

---

## 1. Policy stores by operating system

AutoApply checks permissions and ownership **at load time** rather than
trusting a path by name alone. A policy file cannot elevate its own authority:
`policy_source` and `enforcement_tier` inside a file are ignored and stamped by
the loader from verified OS evidence.

### Mandatory stores (fail-closed, exit code `78` if malformed or unsafe)

| Platform | Store location | Load-time protection check |
| --- | --- | --- |
| **Windows** | `HKLM\SOFTWARE\Policies\AutoApply` | Standard users lack write access to `HKLM\SOFTWARE\Policies` by Windows kernel ACLs (`winreg`) |
| **macOS (MDM)** | `/Library/Managed Preferences/org.autoapply.AutoApply.plist` | Verified `uid == 0`, `(st_mode & 0o022) == 0`, and no non-root symlinks along the path (`plistlib`) |
| **macOS (local non-MDM)** | `/Library/Application Support/AutoApply/policies/policies.json` | Lasting local store for Macs not enrolled in MDM (macOS clears `/Library/Managed Preferences` on reboot without MDM); verified `uid == 0`, `(st_mode & 0o022) == 0`, and no non-root symlinks |
| **Linux** | `/etc/auto_apply/policies/policies.json` | Verified `uid == 0`, `(st_mode & 0o022) == 0`, no non-root symlinks anywhere along `/etc/auto_apply/policies/policies.json`, and rejected if a `system.posix_acl_access` extended attribute carries a group/ACL write mask |
| **All platforms (hardened app folder)** | `<APP_ROOT>/aa_policy.json` | Treated as `mandatory` (`app_folder_policy_file_admin_protected`) **only** when both `aa_policy.json` and `<APP_ROOT>` pass load-time admin/root-only DACL / POSIX ownership checks |

!!! note "Platform ACL check scope"
    On Linux, AutoApply inspects `system.posix_acl_access` extended attributes
    so `setfacl` write grants on a `0644` file are refused with exit code `78`.
    On macOS, Python's standard library does not expose Darwin extended security
    ACLs (`chmod +a`), so administrators should manage macOS mandatory stores
    through standard `root:wheel` POSIX modes (`0755` directories, `0644` files)
    or MDM profiles.

### Recommended stores (never lock; malformed files warn without bricking startup)

- **Windows shared recommended file:** `C:\ProgramData\AutoApply\aa_policy.json`
  — accepted **only** when the file and folder are administrator-only modifiable
  (because standard Windows users can create folders under `C:\ProgramData` by
  default; a user-writable file there is rejected as untrusted so one user on a
  shared PC cannot plant defaults for others).
- **User-writable application-folder file:** `<APP_ROOT>/aa_policy.json` when
  the application folder is writable by standard users (source checkout,
  `~/.auto_apply`, or USB drive). AutoApply demotes it to `recommended`
  (`app_folder_policy_file_unprotected`) and prints a plain startup notice so an
  administrator immediately sees that user-writable permissions prevent
  mandatory enforcement.

---

## 2. Generated administrative templates

AutoApply ships deterministic policy templates generated directly from
`OPTION_CATALOG` under `src/auto_apply/resources/policy_templates/`:

- `policies.schema.json` — JSON Schema Draft 2020-12 validating Linux/macOS/JSON
  policies (`additionalProperties: false` by default).
- `AutoApply.admx` and `en-US/AutoApply.adml` — Windows Group Policy templates
  targeting `SOFTWARE\Policies\AutoApply`.
- `org.autoapply.AutoApply.mobileconfig` — macOS Configuration Profile for MDM
  deployment targeting `org.autoapply.AutoApply`.

Only **active** enforced locks are exposed as Group Policy / MDM controls;
planned locks are excluded from GPO/MDM templates until their runtime gates
ship.

---

## 3. Policy fields and safest defaults

All fields are optional (`null (default)` means no policy lock is active):

| Policy field | Affected option(s) & catalog default | Enforcement semantics |
| --- | --- | --- |
| `allowed_browsers` | `preferred_browser_order`: `['chrome', 'firefox', 'edge', 'safari'] (default)` | Filters candidate browsers to the allowlist (`chrome`, `chromium`, `edge`, `firefox`, `safari`, `webkit`) |
| `blocked_tools` | `policy.blocked_tools`: `[] (default)`, `framework_order`: `['playwright', 'selenium', 'camoufox'] (default)` | Blocks validated optional drivers, frameworks, or local models (`camoufox`, `gpt4all`, `playwright`, `selenium`, `spacy`, `undetected_chromedriver`) and skips adapter construction |
| `max_applications_per_session` | `max_applications_per_session`: `25 (default)` | Ceiling on applications per session (`0` blocks all applications) |
| `daily_application_limit` | `daily_application_limit`: `50 (default)` | Ceiling on applications per local calendar day (`0` blocks all applications) |
| `force_headless` | `headless_mode`: `False (default)` | Exact lock to `True` when set |
| `force_humanization` | `enable_human_timing`: `True (default)`, `motion.profile`: `human (default)` | Forces human timing on and clamps `motion.profile: "instant"` to `"human" (default)`. **Never** enables `enable_behavior_humanization` (stealth driver); use `blocked_tools: ["undetected_chromedriver"]` to prohibit stealth drivers |
| `motion_profile` | `motion.profile`: `human (default)` | Exact lock (`"human"`, `"careful"`, or `"instant"`); clears custom `motion_overrides` |
| `min_action_delay_seconds` | `min_action_delay_ms`: `500 (default)` (`800` on low-resource hosts) | Enforces millisecond delay floor across page actions and settle pauses |
| `search_platforms` | `discovery.ats_platforms`: `[] (default)` | Locks site-restricted hiring platforms to verified automatable platforms (`ashby`, `greenhouse`, `jobvite`, `lever`, `smartrecruiters`, `workable`, `workday`); unknown or unverified names refuse with exit code `78` |
| `allowed_domains` / `blocked_domains` | `policy.allowed_domains`: `[] (default)`, `policy.blocked_domains`: `[] (default)` | Bare hostnames or IP addresses only (e.g. `"lever.co"`, which matches `lever.co` and all subdomains such as `jobs.lever.co`; wildcards like `"*.lever.co"` or URLs like `"https://lever.co/jobs"` refuse with exit code `78`). Checked synchronously by `RuntimePolicyGuard.check_navigation_url` before every page request and on the landed host after redirects or newly opened tabs (`blocked_domains` evaluated first) |
| `disable_research_collection` | `enable_research_collection`: `True (default)` (consent prompt offered; collection itself is off until consent) | Permanently disables research offer and constructs `NullResearchObserver` |
| `allow_environment_overrides` | `policy.allow_environment_overrides`: `False (default)` on `OS_ENFORCED`, `True (default)` elsewhere | When `false`, ignores `AA_*` / `GPT4ALL_MODELS_DIR` / `AUDIT_DISCOVERY` environment overrides and refuses `--portable` with exit code `78` (preserving `AA_SCREEN_READER` accessibility hints) |
| `allow_custom_browser_binaries` | `policy.allow_custom_browser_binaries`: `False (default)` on `OS_ENFORCED`, `True (default)` elsewhere | When `false`, blocks custom browser/driver binaries across detection and launch |
| `allow_debug_unredacted_console` | `policy.allow_debug_unredacted_console`: `False (default)` | Keeps personal-data scrubbing active on terminal output and refuses `--debug` when `false` |
| `allow_plaintext_export` | `policy.allow_plaintext_export`: `True (default)` | When `false`, GUI (`File -> Export Profile…`), CLI, and `ProfileRepository` refuse unencrypted profile exports before creating directories or writing files |
| `allow_audit_discovery` | `developer.audit_discovery`: `False (default)` | Controls per-query discovery math audit JSONL output |
| `allow_unknown_future_keys` | `False (default)` (policy meta-field) | When `false`, unknown keys in a mandatory policy store refuse startup with exit code `78`; when `true`, unknown keys are skipped and listed as `IGNORED_UNKNOWN` in `--check-policy` |
| `force_respect_robots_txt` | `respect_robots_txt`: `True (default)` (`[PLANNED]` unified four-mode `robots.txt` gate) | `[PLANNED]` Reported under `planned=[...]` until the unified `robots.txt` gate ships |
| `robots_mode` | `egress.robots_mode`: `compliant (default)` (`[PLANNED]` unified four-mode `robots.txt` gate) | `[PLANNED]` Exact lock on robots compliance mode once the unified gate ships |
| `max_external_spending_cap_usd` | `providers.max_spending_cap_usd`: `0.0 (default)` (`[PLANNED]` external provider transport layer) | `[PLANNED]` Ceiling on optional outside API spend in USD once outside provider transport ships |

### Example mandatory policy (`/etc/auto_apply/policies/policies.json`)

```json
{
  "allowed_browsers": ["firefox", "chrome"],
  "blocked_tools": ["undetected_chromedriver"],
  "max_applications_per_session": 25,
  "daily_application_limit": 50,
  "force_headless": true,
  "force_humanization": true,
  "min_action_delay_seconds": 2.0,
  "motion_profile": "careful",
  "blocked_domains": ["example.com"],
  "allow_environment_overrides": false,
  "allow_custom_browser_binaries": false,
  "allow_plaintext_export": false,
  "disable_research_collection": true
}
```

---

## 4. Deploying and protecting a policy store

=== "Windows (Registry / Group Policy)"

    Import `AutoApply.admx` and `en-US/AutoApply.adml` into `C:\Windows\PolicyDefinitions`,
    or write values under `HKLM\SOFTWARE\Policies\AutoApply` from an elevated
    administrator prompt:

    ```powershell
    New-Item -Path "HKLM:\SOFTWARE\Policies\AutoApply" -Force
    New-ItemProperty -Path "HKLM:\SOFTWARE\Policies\AutoApply" -Name "force_headless" -PropertyType DWord -Value 1 -Force
    New-ItemProperty -Path "HKLM:\SOFTWARE\Policies\AutoApply" -Name "max_applications_per_session" -PropertyType DWord -Value 15 -Force
    ```

=== "macOS (MDM or root-owned local store)"

    Deploy `org.autoapply.AutoApply.mobileconfig` via MDM, or on an unmanaged
    shared Mac write the lasting root-owned JSON policy:

    ```bash
    sudo mkdir -p "/Library/Application Support/AutoApply/policies"
    sudo chmod 755 "/Library/Application Support/AutoApply" "/Library/Application Support/AutoApply/policies"
    sudo chown root:wheel "/Library/Application Support/AutoApply/policies/policies.json"
    sudo chmod 644 "/Library/Application Support/AutoApply/policies/policies.json"
    ```

=== "Linux"

    ```bash
    sudo mkdir -p /etc/auto_apply/policies
    sudo chown root:root /etc/auto_apply /etc/auto_apply/policies
    sudo chmod 755 /etc/auto_apply /etc/auto_apply/policies
    sudo chown root:root /etc/auto_apply/policies/policies.json
    sudo chmod 644 /etc/auto_apply/policies/policies.json
    ```

---

## 5. Inspecting and verifying policy (`--check-policy`)

Run `--check-policy` offline (requires no browser, database, network, or user
profile, and creates zero directories):

```bash
python -m auto_apply --check-policy
```

`--check-policy` prints the verified install trust tier, Python isolated mode,
active mandatory and recommended policy stores, any unknown or rejected keys,
and a separate table of active vs planned options with `" (default)"` markers:

```
Install Trust Tier: OS_ENFORCED
Python Isolated Mode (-I): active
Mandatory OS Policy: active (linux_etc_policies, sha256=...)
```

Note that `--check-policy` evaluates **pre-profile** defaults plus OS policy and
environment overrides; to preview the effective plan after merging a specific
user profile, run `python -m auto_apply --print-plan --profile <name>`.

If a mandatory OS policy store has broken JSON/plist syntax, unsafe permissions
(such as world-writable `0666` or a non-root symlink), invalid value types, or
unknown keys, `--check-policy` diagnoses the exact store and failure reason
without marking the broken store applied, and exits with code **`78`**.

---

## 6. Interaction with user profiles and CLI flags

- **Stored profile settings (clamped in memory, disk untouched):** Mandatory
  locks clamp conflicting settings in memory for the session while leaving the
  stored profile JSON untouched on disk (protecting portable USB profiles used
  on shared library machines).
- **Recommended policy settings (editable suggestions):** Never clamp an
  existing profile and never disable UI controls; settings screens label them
  `Suggested by your organisation (<source>, editable)`.
- **Explicit command-line flags (refused with exit code `78`):** If an explicit
  CLI flag (such as `--platforms`, `--debug`, or `--portable` under
  `allow_environment_overrides: false`) conflicts with a mandatory lock,
  AutoApply prints the conflict on `stderr` (and shows a refusal dialog if
  launched directly from a desktop shortcut without a terminal) and exits with
  code **`78`**.

---

## Next steps

- [Command-Line Reference](../reference/cli.md) — `--check-policy`,
  `--check-config`, `--print-plan`, and exit codes.
- [Configuration Reference](../getting_started/configuration.md) — profiles,
  data folders, and registered environment variables.
- [Deployment Guide](../deployment/index.md) — shared-device, portable, and
  container setups.
