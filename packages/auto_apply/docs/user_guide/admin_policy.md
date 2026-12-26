---
title: "Admin Policy"
status: reviewed
last_verified: 2026-12-25
verified_against: "domain/options/catalog.py, domain/models/policy.py, infrastructure/policy_resolver.py, application/services/policy_guard.py"
audience: users
---

# Admin Policy

An **Admin Policy** lets a device owner or administrator configure constraints
on AutoApply's behaviour through `aa_policy.json` in the application folder.

---

## How it works

The policy file is called `aa_policy.json`. AutoApply looks for it in its
**application directory**. If the file exists, AutoApply reads it at startup
and resolves it through `PolicyResolver` alongside `OPTION_CATALOG` defaults,
stored profile settings, environment-variable requests, explicit command-line
requests, and low-resource hardware safety caps:

```
Low-Resource Hardware Safety Caps
    ↑
Active Policy Locks (aa_policy.json)
    ↑
Explicit CLI Option Requests  (refused with exit code 78 on lock conflict)
    ↑
Environment Option Requests   (gated by allow_environment_overrides)
    ↑
Stored Profile Settings       (clamped in memory; profile file on disk untouched)
    ↑
OptionCatalog / Runtime Defaults (safest choice labelled "(default)")
```

!!! important
    `aa_policy.json` in the application folder is **not** protected by an
    operating-system kernel policy store. On user-writable installations (such
    as `~/.auto_apply`, a source checkout, or a USB drive), the user can edit
    or remove files inside the application folder. AutoApply therefore records
    this file's provenance source honestly as
    `"app_folder_policy_file_unprotected"` and never claims OS-enforced tamper
    resistance for it.

---

## 1. Creating the policy file

AA includes a template generator to help you create a policy from scratch:

```bash
python -m auto_apply --create-policy
```

This writes `aa_policy.json` to the current directory with every available
field documented. You can also create the file manually — it's plain JSON.

### Where to place the file

| Installation type | Policy location |
| ----------------- | --------------- |
| Portable (USB)    | Next to `AutoApply.exe` |
| pip install       | The folder where `auto_apply` is installed (typically `site-packages/auto_apply/`) |
| From source       | The repository root |

AA also checks the directory containing the profile file, but the primary
location is the application directory. To be safe, place the policy in both
locations if you are unsure.

---

## 2. Policy fields and safest defaults

All fields are optional (`null (default)` means no policy lock is active, so
the safest catalog default or user preference applies):

| Policy field | Affected option(s) & catalog default | Enforcement semantics |
| --- | --- | --- |
| `allowed_browsers` | `preferred_browser_order`: `['chrome', 'firefox', 'edge', 'safari'] (default)` | Filters candidate browsers to the allowlist |
| `blocked_tools` | `framework_order`: `['playwright', 'selenium', 'camoufox'] (default)` (plus optional tools such as `gpt4all`, `undetected_chromedriver`) | Purges blocked tools and skips adapter construction (`None`) |
| `max_applications_per_session` | `max_applications_per_session`: `25 (default)` | Ceiling on applications per session (`0` blocks all applications) |
| `daily_application_limit` | `daily_application_limit`: `50 (default)` | Ceiling on applications per local calendar day (`0` blocks all applications) |
| `force_headless` | `headless_mode`: `False (default)` | Exact lock to `True` when set |
| `force_humanization` | `enable_human_timing`: `True (default)`, `enable_behavior_humanization`: `True (default)` | Forces human timing on and clamps `motion.profile: "instant"` to `"human" (default)` |
| `motion_profile` | `motion.profile`: `human (default)` | Exact lock (`"human"`, `"careful"`, or `"instant"`); clears custom `motion_overrides` |
| `force_respect_robots_txt` | `respect_robots_txt`: `True (default)` (`[PLANNED]` unified four-mode `robots.txt` gate) | `[PLANNED]` Recorded under `planned=[...]` until the unified `robots.txt` gate ships |
| `robots_mode` | `egress.robots_mode`: `compliant (default)` (`[PLANNED]` unified four-mode `robots.txt` gate) | `[PLANNED]` Exact lock on robots compliance mode once the unified gate ships |
| `min_action_delay_seconds` | `min_action_delay_ms`: `500 (default)` (`800` on low-resource hosts), `applications.inter_action_delay_ms`: `400 (default)` | Enforces millisecond delay floor across page actions and interaction timing |
| `search_platforms` | `discovery.ats_platforms`: `[] (default)` | Locks site-restricted hiring platforms |
| `allowed_domains` / `blocked_domains` | `policy.allowed_domains`: `[] (default)`, `policy.blocked_domains`: `[] (default)` | Checked synchronously by `RuntimePolicyGuard.check_navigation_url` before every page request and on the landed host after redirects or newly opened tabs (`blocked_domains` evaluated first; refused navigations log plainly and record as skips) |
| `disable_research_collection` | `enable_research_collection`: `True (default)` (consent prompt offered; collection itself is off until consent) | Permanently disables research offer and constructs `NullResearchObserver` |
| `allow_environment_overrides` | `policy.allow_environment_overrides`: `True (default)` | When `false`, ignores `AA_*` overrides across resolution, browser launch, and synced-folder checks (preserving `AA_SCREEN_READER` accessibility hints unless locked) |
| `allow_custom_browser_binaries` | `policy.allow_custom_browser_binaries`: `True (default)` | When `false`, blocks custom browser/driver binaries and ignores `AA_BROWSER_BINARY_PATH`, `AA_FIREFOX_BINARY_PATH`, and `AA_CHROMEDRIVER_PATH` across detection and launch |
| `allow_debug_unredacted_console` | `policy.allow_debug_unredacted_console`: `False (default)` | Keeps personal-data scrubbing active on terminal output and refuses `--debug` when `false` |
| `allow_plaintext_export` | `policy.allow_plaintext_export`: `True (default)` | When `false`, GUI (`File -> Export Profile…`), CLI, and `ProfileRepository` refuse unencrypted profile exports before creating directories or writing files |
| `max_external_spending_cap_usd` | `providers.max_spending_cap_usd`: `0.0 (default)` (`[PLANNED]` external provider transport layer; `providers.<id>.enabled`: `False (default)`, `spending_cap_usd`: `0.0 (default)`) | `[PLANNED]` Ceiling on optional outside API spend in USD once outside provider transport ships |

```json
{
  "_comment": "AA Admin Policy — set fields you want to lock. null = user controlled.",
  
  "allowed_browsers": ["firefox", "chrome"],
  "blocked_tools": ["undetected_chromedriver"],
  "max_applications_per_session": 25,
  "daily_application_limit": 50,
  "force_headless": true,
  "force_humanization": true,
  "min_action_delay_seconds": 2.0,
  "motion_profile": "careful",
  "blocked_domains": ["example.com"],
  "allow_plaintext_export": false,
  "disable_research_collection": true,
  "config_overrides": {
    "log_retention_days": 7
  }
}
```

### `allowed_browsers`

A list of browser names that users are permitted to use. If your organisation
only supports Firefox and Chrome, set:

```json
"allowed_browsers": ["firefox", "chrome"]
```

Users who prefer Edge or Safari will be silently redirected to the first
allowed browser that is installed. If no allowed browser is installed, AA
will not start and will display a clear error message.

If you omit this field (or set it to `null`), all browsers are allowed.

### `blocked_tools`

A list of tool names that are prohibited. For example, to prevent the use of
`undetected-chromedriver`:

```json
"blocked_tools": ["undetected_chromedriver"]
```

AA checks this list against its detected capabilities at startup. Blocked
tools are removed from the available list before any browser selection
happens.

### `max_applications_per_session`

A hard cap on the number of job applications AA will submit in one session.
This protects your network from excessive traffic and prevents users from
running AA unattended for days.

```json
"max_applications_per_session": 50
```

If the user has a lower limit in their profile, the lower value is used.
The admin cap is a ceiling, not a floor.

### `force_headless`

If `true`, the browser window is always hidden, regardless of the user's
preference. This is essential on shared computers where visible browser
windows would disrupt other users.

```json
"force_headless": true
```

### `force_humanization`

If `true`, human‑behaviour simulation (random delays, mouse movements) is
always enabled. This prevents users from running AA at aggressive speeds that
could trigger bot detection and get your institution's IP address flagged.

```json
"force_humanization": true
```

### `motion_profile`

Locks the pointer/scroll behaviour profile — how human AA's movements look —
to one of the three named profiles:

```json
"motion_profile": "careful"
```

- `"human"` — natural pacing (the default)
- `"careful"` — slower, hardest to detect
- `"instant"` — no human pacing (tests only)

The user's choice (Settings → Browser Engine, or `app_config.motion_profile`
in the profile) is overridden, and so are any per-value
`app_config.motion_overrides`; the settings UI shows the field as locked
(disabled, with a lock icon); an unknown name is refused at startup with the
allowed names listed. Prefer this field-level lock over replacing the whole
`motion` section via `config_overrides` — and if both are set, the named
field wins.

### `force_respect_robots_txt`

**Status:** `[PLANNED]` (unified four-mode `robots.txt` gate; see also `robots_mode`).

`force_respect_robots_txt` and `robots_mode` are accepted by the policy schema
and resolved into option provenance, but runtime `robots.txt` fetching and
navigation gating are `[PLANNED]` and not yet active. When set today, they are
reported under `AdminPolicy`'s `planned=[...]` summary rather than `active=[...]`.

### `allowed_domains` and `blocked_domains`

Restricts which web hosts AutoApply's browser may open (`[] (default)` means no
domain lock):

```json
"blocked_domains": ["lever.co"],
"allowed_domains": ["greenhouse.io", "workable.com"]
```

`RuntimePolicyGuard.check_navigation_url` checks every navigation **before** any
page request is sent and checks the **landed host** again after HTTP/script
redirects or newly opened browser tabs (`blocked_domains` is evaluated before
`allowed_domains`, and subdomain suffix matching applies). Refused navigations
are logged plainly (`Policy domain rule refused navigation | url=... host=... rule=...`)
and recorded as skips rather than crashes.

### `allow_plaintext_export`

Controls whether profiles can be exported as unencrypted JSON (`true (default)`):

```json
"allow_plaintext_export": false
```

When set to `false`, GUI profile export (`File -> Export Profile…`), CLI
profile export, and `ProfileRepository.export_profile` refuse before creating
export directories or writing any file, telling the user why in plain words.

### `max_external_spending_cap_usd`

**Status:** `[PLANNED]` (external provider transport layer).

```json
"max_external_spending_cap_usd": 0.0
```

Caps spending across optional outside APIs (`0.0 (default)`). Because no
outside paid provider adapter is active yet, setting this field is recorded
under `planned=[...]` until external provider transport ships.

### `min_action_delay_seconds`

A minimum delay (in seconds) between browser actions. This sets a floor on
how fast AA can operate — users can set a longer delay, but never a shorter
one.

```json
"min_action_delay_seconds": 2.0
```

### `disable_research_collection`

If `true`, the research data collection feature is permanently disabled on
this device, regardless of any user's opt‑in preference. This is for
institutions that have strict data‑collection policies.

```json
"disable_research_collection": true
```

### `config_overrides`

A catch‑all for overriding any key in AA's internal runtime configuration.
This is an escape hatch for constraints not covered by the explicit fields
above. Use sparingly — most needs are covered by the named fields.

```json
"config_overrides": {
  "log_retention_days": 7,
  "checkpoint_interval_actions": 10
}
```

---

## 3. Protecting the policy file

AA trusts the policy file only if the operating system prevents unauthorised
users from modifying it. After creating `aa_policy.json`, you must set its
permissions to **read‑only for standard users**.

=== "Windows"

    1. Right‑click `aa_policy.json` → **Properties**.
    2. Go to the **Security** tab → **Advanced**.
    3. Disable inheritance and convert inherited permissions to explicit.
    4. Remove all entries for standard users, or set them to **Read & execute**
       and **Read** only.
    5. Ensure the Administrators group retains **Full control**.

    Alternatively, from an elevated command prompt:
    ```cmd
    icacls aa_policy.json /inheritance:r /grant:r "Administrators:(F)" /grant:r "SYSTEM:(F)" /grant:r "Users:(R)"
    ```

=== "macOS"

    ```bash
    chmod 644 aa_policy.json
    sudo chown root:admin aa_policy.json
    ```

    This makes the file readable by everyone but writable only by root.

=== "Linux"

    ```bash
    chmod 644 aa_policy.json
    sudo chown root:root aa_policy.json
    ```

    On systems with SELinux or AppArmor, ensure the policy file has the
    correct security context for the application to read it.

---

## 4. Verifying the policy

Run AA with the `--check-config` flag to confirm the policy is loaded:

```bash
python -m auto_apply --check-config
```

`--check-config` reports whether active locks are enforced, only planned locks
are configured, or no policy is present:

```
 Admin policy      : active (1.0)
```

(`Admin policy      : planned-only (1.0)` appears when `aa_policy.json` sets
only `[PLANNED]` fields such as `force_respect_robots_txt`, `robots_mode`, or
`max_external_spending_cap_usd`; `Admin policy      : none` appears when no
constraints are set.) In logs and summaries, `AdminPolicy` lists enforced locks
under `active=[...]` and planned fields separately under `planned=[...]`.

If the file is present but malformed, AA logs a warning and ignores it
(users run unrestricted — fail‑safe). Check the log file
(`~/.auto_apply/logs/app.log`) for details.

---

## 5. Deployment scenarios

### Library or computer lab

- Place `aa_policy.json` in the AA installation directory.
- Set permissions as described above so students can't modify it.
- Use `force_headless: true` so browser windows don't pop up.
- Use `allowed_browsers` to restrict which browsers are used.
- Set `disable_research_collection: true` to prevent any data collection.

### Enterprise fleet

- Deploy `aa_policy.json` via Group Policy (Windows), MDM profile (macOS),
  or configuration management tool (Linux).
- Combine with a custom PyInstaller build that bundles the policy file inside
  the executable directory.
- Use `max_applications_per_session` to prevent network abuse.
- Use `allow_plaintext_export: false` to prevent unencrypted personal-data exports.

### USB portable drives

- Place `aa_policy.json` in the root of the portable directory (next to
  `AutoApply.exe`).
- AA automatically detects and enforces it when running in portable mode.
- The policy travels with the drive — it's enforced on any computer the
  drive is plugged into.

---

## 6. How the policy interacts with user settings and CLI flags

- **Stored profile settings (clamped in memory, disk untouched):** If a stored
  profile setting conflicts with an active policy lock, AutoApply clamps the
  value in memory for the session, leaves the profile JSON file on disk
  untouched (preserving roaming USB profiles), records per-option provenance,
  and logs:
  `Policy lock clamped stored setting | key=<key> stored=<old> effective=<new>`
- **Explicit command-line flags (refused with exit code `78`):** If an explicit
  CLI flag (such as `--platforms` or `--debug`) conflicts with an active policy
  lock, AutoApply refuses to start rather than silently discarding what you
  typed on the command line, prints
  `Refusing run: CLI flag <flag> conflicts with active policy lock <key>=<val>`,
  and exits with code **`78`**.
- **Unset policy fields:** If a policy field is absent or `null`, the user's
  preference or catalog safest default (`"(default)"`) is used.
- **`config_overrides`:** Merges into the effective configuration dictionary,
  while named lock fields (such as `force_headless` or `search_platforms`)
  always outrank `config_overrides`.

The policy is applied once at session startup. Changing the file mid‑session
has no effect — the user must restart AA.

---

## 7. Example: Locking down a library computer

Here is a complete policy for a public library machine:

```json
{
  "allowed_browsers": ["firefox"],
  "max_applications_per_session": 25,
  "force_headless": true,
  "force_humanization": true,
  "min_action_delay_seconds": 3.0,
  "allow_plaintext_export": false,
  "disable_research_collection": true,
  "config_overrides": {
    "log_retention_days": 3,
    "enable_company_batching": false
  }
}
```

This policy:

- Only allows Firefox (removes Chrome/Edge).
- Caps applications at 25 per session.
- Forces headless operation (no visible windows).
- Enforces human‑like timing (minimum 3 seconds between actions).
- Refuses unencrypted plaintext profile exports.
- Disables research data collection.
- Keeps logs for only 3 days.
- Disables company batching (one application at a time — less network load).

---

## Next steps

- [Configuration Reference](../getting_started/configuration.md) – the full
  list of configurable fields.
- [Deployment Guide](../deployment/index.md) – mass
  deployment strategies and tools.
- [FAQ](../faq.md) – answers to common admin policy questions.