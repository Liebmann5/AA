---
title: "Deployment"
status: needs-review
last_verified: 2026-09-27
verified_against: "bulk provenance stamp 2026-09-27; content not individually re-verified against code"
audience: operators
---

# Deployment

AutoApply is designed to run anywhere — on a personal laptop, a headless
server, a library computer, or a USB stick. This section covers the three
primary ways to deploy AA, from a single‑command Docker run to a fully
portable, zero‑trace USB build.

Choose the guide that matches your environment and needs.

---

## Deployment Options

| Guide | Best for |
| ----- | -------- |
| [Docker](docker.md) | Running AA in a containerised, headless environment. Ideal for servers, VPS, or scheduled cron jobs. |
| [PyInstaller Portable Build](pyinstaller_portable.md) | Building a standalone `.exe` that runs from a USB drive with **zero installation** and **zero traces** on the host. The recommended way to deploy to library computers, shared machines, or any restricted environment. |
| [Enterprise Admin Policy](../user_guide/admin_policy.md) | IT administrators deploying AA across a fleet. Covers OS-native mandatory policy stores (Group Policy `HKLM`, macOS Managed Preferences / `/Library/Application Support`, Linux `/etc/auto_apply/policies/policies.json`), generated ADMX/MDM templates, and `--check-policy`. |

---

## Quick Reference

=== "I want to run AA in Docker"

    ```bash
    docker build -t auto-apply:latest .
    docker run --rm -v "$HOME/.auto_apply:/data" auto-apply:latest
    ```
    → Full guide: [Docker](docker.md)

=== "I want to put AA on a USB stick"

    1. Build with PyInstaller using the provided `.spec` file.
    2. Copy the output folder to a USB drive.
    3. Double‑click `AutoApply.exe` — nothing else needed.
    → Full guide: [PyInstaller Portable Build](pyinstaller_portable.md)

=== "I manage a fleet of computers"

    Deploy OS-managed policies via Group Policy (`AutoApply.admx`), MDM
    (`org.autoapply.AutoApply.mobileconfig`), or root-owned `/etc/auto_apply/policies/policies.json`
    to enforce browser restrictions, headless mode, rate limits, and data
    collection policies.
    → Full guide: [Enterprise Admin Policy](../user_guide/admin_policy.md)

---

## Which Guide Should I Use?

- **I'm a job seeker using my own computer.** You don't need any of these —
  just [install AA normally](../getting_started/installation.md).

- **I want to run AA on a cloud server or Raspberry Pi.** Use the
  [Docker](docker.md) guide for a headless, always‑on setup.

- **I use library or shared computers.** Use the
  [PyInstaller Portable Build](pyinstaller_portable.md) to run AA from a
  USB drive without installing anything or leaving any data behind.

- **I'm an IT administrator.** Start with
  [Enterprise Admin Policy](../user_guide/admin_policy.md) to understand how to
  lock down AA, then use the PyInstaller guide to build a custom package for
  your users.

---

## Deployment Principles

All deployment methods follow the same core rules:

- **No admin rights required.** AA runs as a standard user.
- **All data is portable.** Profiles, databases, and logs can be redirected
  via environment variables or stay on the USB drive.
- **Graceful degradation.** If a preferred browser is unavailable, AA falls
  back through the cascade automatically.
- **Admin policy respected.** Mandatory OS policy stores (and administrator-only
  `aa_policy.json` files) enforce device-wide locks at startup, while
  user-writable `aa_policy.json` files act as editable recommended defaults.

---

## Next Steps

- [Docker](docker.md) — containerised deployment with volume mounts and
  headless configuration.
- [PyInstaller Portable Build](pyinstaller_portable.md) — complete guide to
  building and verifying a portable `.exe`.
- [Enterprise Admin Policy](../user_guide/admin_policy.md) — mass deployment
  strategies and policy enforcement.