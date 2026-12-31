"""Architecture ratchets for OptionCatalog, safest defaults, policy lock coverage,
external-provider spending caps, and timeless policy resolution.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import pathlib

import pytest

yaml = pytest.importorskip("yaml")

_PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]
_SRC_DIR = _PKG_ROOT / "src" / "auto_apply"


def test_every_option_spec_records_non_empty_default_safety_reason_and_default_label() -> None:
    """TEETH / RATCHET: every runtime and catalog option declares why its default
    is the safest choice, renders '<val> (default)', and keeps synthetic
    fingerprint spoofing disabled by default.
    """
    from auto_apply.domain.options.catalog import (
        OPTION_CATALOG,
        OPTION_CATALOG_BY_KEY,
        build_defaults_mapping,
    )

    assert len(OPTION_CATALOG) >= 90
    yaml_path = _SRC_DIR / "resources" / "config" / "runtime_defaults.yaml"
    yaml_data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    assert isinstance(yaml_data, dict)

    assert yaml_data["enable_fingerprint_spoofing"] is False
    spoof_spec = OPTION_CATALOG_BY_KEY["enable_fingerprint_spoofing"]
    assert spoof_spec.default is False
    assert spoof_spec.status == "planned"
    assert spoof_spec.planned_owner

    built_defaults = build_defaults_mapping()
    assert built_defaults == yaml_data

    for spec in OPTION_CATALOG:
        assert len(spec.default_safety_reason.strip()) >= 20, spec.key
        label = spec.format_default_label()
        assert label.endswith(" (default)"), (spec.key, label)
        if spec.status == "planned":
            assert spec.planned_owner, f"planned option {spec.key} lacks planned_owner"


def _collect_external_call_sites() -> dict[str, list[str]]:
    """Map every called function/method name to its call sites across src/auto_apply."""
    calls_by_name: dict[str, list[str]] = {}
    for py_path in sorted(_SRC_DIR.rglob("*.py")):
        rel = py_path.relative_to(_SRC_DIR).as_posix()
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Attribute):
                calls_by_name.setdefault(fn.attr, []).append(f"{rel}:{node.lineno}")
            elif isinstance(fn, ast.Name):
                calls_by_name.setdefault(fn.id, []).append(f"{rel}:{node.lineno}")
    return calls_by_name


def _defining_rel_path(mod_name: str) -> str:
    assert mod_name.startswith("auto_apply."), mod_name
    sub = mod_name[len("auto_apply.") :].replace(".", "/")
    pkg_init = _SRC_DIR / sub / "__init__.py"
    if pkg_init.is_file():
        return f"{sub}/__init__.py"
    return f"{sub}.py"


def test_every_lockable_option_has_verified_enforcement_points_and_policy_schema_entry() -> None:
    """TEETH / RATCHET:
    1. Every constraint field on AdminPolicy (excluding metadata and generic
       config_overrides) is backed by at least one lockable OptionSpec in
       OPTION_CATALOG.
    2. Every declared enforcement_point symbol is both importable AND called
       by production code in src/auto_apply outside its own defining module.
    3. Every active (non-planned) lockable OptionSpec has at least one called
       runtime consumer enforcement point outside PolicyResolver / PolicyEnforcement.
    4. Every public check_* method on RuntimePolicyGuard is called in production
       code outside policy_guard.py.
    5. Planned policy locks match AdminPolicy.PLANNED_LOCK_FIELDS, never appear
       in AdminPolicy's active=[...] summary, and are labelled [PLANNED] in
       docs/user_guide/admin_policy.md.
    """
    from auto_apply.application.services.policy_guard import RuntimePolicyGuard
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.catalog import OPTION_CATALOG, build_policy_schema_keys

    non_constraint_fields = {
        "allow_unknown_future_keys",
        "config_overrides",
        "created_at",
        "created_by",
        "policy_version",
        "enforcement_tier",
        "policy_source",
    }
    policy_fields = {f.name for f in dataclasses.fields(AdminPolicy)}
    constraint_policy_fields = policy_fields - non_constraint_fields
    schema_keys = build_policy_schema_keys()
    assert schema_keys == constraint_policy_fields, (
        f"Mismatch between AdminPolicy constraint fields and OPTION_CATALOG policy keys: "
        f"missing_from_catalog={sorted(constraint_policy_fields - schema_keys)}, "
        f"missing_from_policy={sorted(schema_keys - constraint_policy_fields)}"
    )

    calls_by_name = _collect_external_call_sites()
    resolver_only_modules = {
        "auto_apply.infrastructure.policy_resolver",
        "auto_apply.adapters.secondary.security.policy_enforcement",
    }

    lockable_specs = [s for s in OPTION_CATALOG if s.lockable]
    assert len(lockable_specs) >= 16

    planned_policy_fields = set(getattr(AdminPolicy, "PLANNED_LOCK_FIELDS", frozenset()))

    for spec in lockable_specs:
        assert spec.policy_key in constraint_policy_fields, (spec.key, spec.policy_key)
        assert spec.lock_kind != "none", spec.key
        assert spec.enforcement_points, f"lockable option {spec.key} has no enforcement_points"

        external_consumer_eps: list[str] = []
        for ep in spec.enforcement_points:
            mod_name, sym_name = ep.split(":", 1)
            mod = importlib.import_module(mod_name)
            obj: object = mod
            for attr in sym_name.split("."):
                assert hasattr(obj, attr), f"missing enforcement symbol {ep} for {spec.key}"
                obj = getattr(obj, attr)

            leaf_callable = sym_name.rsplit(".", 1)[-1]
            def_rel = _defining_rel_path(mod_name)
            external_sites = [
                site
                for site in calls_by_name.get(leaf_callable, [])
                if not site.startswith(f"{def_rel}:")
            ]
            assert external_sites, (
                f"Enforcement point {ep} for {spec.key} has ZERO production call "
                f"sites outside {def_rel}"
            )
            if mod_name not in resolver_only_modules:
                external_consumer_eps.append(ep)

        if spec.status == "active":
            assert spec.policy_key not in planned_policy_fields, (
                f"Active option {spec.key} points to planned policy field {spec.policy_key}"
            )
            assert external_consumer_eps, (
                f"Active lockable option {spec.key} only lists resolver/enforcement "
                "mergers with no live runtime consumer enforcement point"
            )
        else:
            assert spec.policy_key in planned_policy_fields, (
                f"Planned lockable option {spec.key} policy_key={spec.policy_key} "
                "is missing from AdminPolicy.PLANNED_LOCK_FIELDS"
            )

    # Every public check_* method on RuntimePolicyGuard must have a live caller.
    guard_rel = "application/services/policy_guard.py"
    for attr_name in sorted(dir(RuntimePolicyGuard)):
        if not attr_name.startswith("check_"):
            continue
        ext_guard_sites = [
            site
            for site in calls_by_name.get(attr_name, [])
            if not site.startswith(f"{guard_rel}:")
        ]
        assert ext_guard_sites, (
            f"RuntimePolicyGuard.{attr_name} is defined in {guard_rel} but never "
            "called anywhere in production src/auto_apply"
        )

    admin_doc = (_PKG_ROOT / "docs" / "user_guide" / "admin_policy.md").read_text(
        encoding="utf-8"
    )
    for planned_key in sorted(planned_policy_fields):
        matching_lines = [ln for ln in admin_doc.splitlines() if f"`{planned_key}`" in ln]
        assert matching_lines, f"admin_policy.md does not document {planned_key}"
        assert any("[PLANNED]" in ln for ln in matching_lines), (
            f"admin_policy.md documents planned lock {planned_key} without [PLANNED]"
        )


def test_every_lockable_option_resists_stored_profile_cli_and_env_override() -> None:
    """TEETH / RATCHET: for every lockable option in OPTION_CATALOG, an active
    mandatory policy lock cannot be overridden by stored profile settings,
    environment requests, or explicit CLI requests.
    """
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.catalog import OPTION_CATALOG
    from auto_apply.domain.options.models import PolicyLockConflictError
    from auto_apply.domain.options.requests import CLIOptionRequest, EnvOptionRequest
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    lock_cases: list[tuple[str, dict[str, object], dict[str, object], object, str, object]] = [
        (
            "headless_mode",
            {"force_headless": True},
            {"headless_mode": False},
            True,
            "--headless=false",
            False,
        ),
        (
            "enable_research_collection",
            {"disable_research_collection": True},
            {"enable_research_collection": True},
            False,
            "--research",
            True,
        ),
        (
            "max_applications_per_session",
            {"max_applications_per_session": 10},
            {"max_applications_per_session": 40},
            10,
            "--max-applications-per-session",
            40,
        ),
        (
            "daily_application_limit",
            {"daily_application_limit": 15},
            {"daily_application_limit": 80},
            15,
            "--daily-application-limit",
            80,
        ),
        (
            "enable_human_timing",
            {"force_humanization": True},
            {"enable_human_timing": False, "enable_behavior_humanization": False},
            True,
            "--disable-humanization",
            False,
        ),
        (
            "respect_robots_txt",
            {"force_respect_robots_txt": True},
            {"respect_robots_txt": False},
            True,
            "--robots-mode",
            False,
        ),
        (
            "egress.robots_mode",
            {"robots_mode": "compliant"},
            {"egress": {"robots_mode": "custom"}},
            "compliant",
            "--robots-mode",
            "custom",
        ),
        (
            "min_action_delay_ms",
            {"min_action_delay_seconds": 2.0},
            {"min_action_delay_ms": 200},
            2000,
            "--min-action-delay-ms",
            200,
        ),
        (
            "motion.profile",
            {"motion_profile": "careful"},
            {"motion_profile": "instant"},
            "careful",
            "--motion-profile",
            "instant",
        ),
        (
            "discovery.ats_platforms",
            {"search_platforms": ["greenhouse"]},
            {"search_platforms": ["lever"]},
            ["greenhouse"],
            "--platforms",
            ["lever"],
        ),
        (
            "providers.max_spending_cap_usd",
            {"max_external_spending_cap_usd": 0.0},
            {"providers": {"max_spending_cap_usd": 25.0}},
            0.0,
            "--spending-cap",
            25.0,
        ),
        (
            "policy.allow_environment_overrides",
            {"allow_environment_overrides": False},
            {},
            False,
            "--allow-env-overrides",
            True,
        ),
        (
            "policy.allow_custom_browser_binaries",
            {"allow_custom_browser_binaries": False},
            {},
            False,
            "--browser-binary",
            True,
        ),
        (
            "policy.allow_debug_unredacted_console",
            {"allow_debug_unredacted_console": False},
            {},
            False,
            "--debug",
            True,
        ),
        (
            "policy.allow_plaintext_export",
            {"allow_plaintext_export": False},
            {},
            False,
            "--plaintext-export",
            True,
        ),
        (
            "policy.allowed_domains",
            {"allowed_domains": ["greenhouse.io"]},
            {"policy": {"allowed_domains": ["lever.co"]}},
            ["greenhouse.io"],
            "--allowed-domains",
            ["lever.co"],
        ),
        (
            "policy.blocked_domains",
            {"blocked_domains": ["lever.co"]},
            {"policy": {"blocked_domains": []}},
            ["lever.co"],
            "--blocked-domains",
            [],
        ),
        (
            "policy.blocked_tools",
            {"blocked_tools": ["undetected_chromedriver"]},
            {"policy": {"blocked_tools": []}},
            ["undetected_chromedriver"],
            "--blocked-tools",
            [],
        ),
        (
            "developer.audit_discovery",
            {"allow_audit_discovery": False},
            {"developer": {"audit_discovery": True}},
            False,
            "--audit-discovery",
            True,
        ),
    ]

    covered_policy_keys = {
        next(iter(policy_kwargs.keys())) for _, policy_kwargs, *_ in lock_cases
    }
    catalog_policy_keys = {
        s.policy_key
        for s in OPTION_CATALOG
        if s.lockable
        and s.policy_key not in {"allowed_browsers", "blocked_tools"}
    }
    assert catalog_policy_keys <= covered_policy_keys

    for key, policy_kwargs, bad_profile, expected, flag, conflicting_cli_val in lock_cases:
        policy = AdminPolicy(**policy_kwargs)  # type: ignore[arg-type]
        env_req = EnvOptionRequest(
            env_var="AA_TEST_OVERRIDE",
            option_key=key,
            raw_value=str(conflicting_cli_val),
            parsed_value=conflicting_cli_val,
        )
        resolved = PolicyResolver.resolve(
            user_settings=bad_profile,
            admin_policy=policy,
            env_requests=(env_req,),
        )
        assert resolved.provenance[key].effective_value == expected, (
            f"lock on {key} failed to clamp profile/env override"
        )
        with pytest.raises(PolicyLockConflictError):
            PolicyResolver.resolve(
                user_settings={},
                admin_policy=policy,
                cli_requests=(
                    CLIOptionRequest(flag=flag, option_key=key, value=conflicting_cli_val),
                ),
            )


def test_no_unregistered_config_or_env_reads_and_zero_new_clock_reads_in_policy_layer() -> None:
    """TEETH / RATCHET: every new policy/options module added in this layer
    contains zero direct clock reads (datetime.now, date.today, time.time,
    time.monotonic), and every AA_* environment variable read in src/auto_apply
    is inventoried in REGISTERED_ENV_VARS or the pre-resolver bootstrap set.
    """
    from auto_apply.domain.options.requests import (
        BOOTSTRAP_PRE_RESOLVER_ENV_VARS,
        REGISTERED_ENV_VARS,
    )

    policy_layer_files = [
        _SRC_DIR / "domain" / "options" / "__init__.py",
        _SRC_DIR / "domain" / "options" / "models.py",
        _SRC_DIR / "domain" / "options" / "catalog.py",
        _SRC_DIR / "domain" / "options" / "requests.py",
        _SRC_DIR / "domain" / "options" / "policy_validator.py",
        _SRC_DIR / "domain" / "options" / "policy_templates.py",
        _SRC_DIR / "infrastructure" / "policy_resolver.py",
        _SRC_DIR / "application" / "services" / "policy_guard.py",
        _SRC_DIR / "application" / "services" / "preflight.py",
    ]
    banned_clock_attrs = {"now", "today", "utcnow", "time", "monotonic", "perf_counter"}
    for path in policy_layer_files:
        assert path.is_file(), f"missing policy-layer module {path}"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id in {"datetime", "date", "time"}
                    and node.func.attr in banned_clock_attrs
                ):
                    raise AssertionError(
                        f"Direct clock read {node.func.value.id}.{node.func.attr}() "
                        f"found in timeless policy module {path}:{node.lineno}"
                    )

    known_aa_vars = set(REGISTERED_ENV_VARS) | set(BOOTSTRAP_PRE_RESOLVER_ENV_VARS)
    discovered_aa_vars: set[str] = set()
    for py in sorted(_SRC_DIR.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value.startswith("AA_") and node.value.isupper():
                    discovered_aa_vars.add(node.value)

    unregistered = sorted(discovered_aa_vars - known_aa_vars)
    assert not unregistered, f"Unregistered AA_* environment variables in src/: {unregistered}"


def test_external_provider_option_specs_default_disabled_with_zero_spending_cap() -> None:
    """TEETH: optional external providers (free, keyed, and paid) default to
    disabled (False) with a 0.0 USD spending cap, and ExternalProviderSpec
    rejects unsafe construction defaults.
    """
    from auto_apply.domain.options.catalog import (
        EXTERNAL_PROVIDER_CATALOG,
        OPTION_CATALOG_BY_KEY,
    )
    from auto_apply.domain.options.models import (
        ExternalProviderSpec,
        ProviderComplianceMeta,
    )

    assert len(EXTERNAL_PROVIDER_CATALOG) >= 3
    tiers = {p.tier for p in EXTERNAL_PROVIDER_CATALOG}
    assert {"free_public", "paid_metered"} <= tiers

    global_cap = OPTION_CATALOG_BY_KEY["providers.max_spending_cap_usd"]
    assert global_cap.default == 0.0
    assert global_cap.format_default_label() == "0.0 (default)"
    assert global_cap.lockable is True

    for provider in EXTERNAL_PROVIDER_CATALOG:
        assert provider.enabled_by_default is False
        assert provider.spending_cap_usd_default == 0.0
        en_spec = OPTION_CATALOG_BY_KEY[f"providers.{provider.provider_id}.enabled"]
        cap_spec = OPTION_CATALOG_BY_KEY[f"providers.{provider.provider_id}.spending_cap_usd"]
        assert en_spec.default is False
        assert en_spec.format_default_label() == "False (default)"
        assert cap_spec.default == 0.0
        assert cap_spec.format_default_label() == "0.0 (default)"

    meta = ProviderComplianceMeta(
        endpoint_pattern="https://api.example.com/v1",
        intended_use="test",
    )
    with pytest.raises(ValueError, match="enabled_by_default"):
        ExternalProviderSpec(
            provider_id="bad_on",
            display_name="Bad On",
            tier="free_public",
            auth_scheme="none",
            enabled_by_default=True,
            compliance=meta,
        )
    with pytest.raises(ValueError, match="spending_cap_usd_default"):
        ExternalProviderSpec(
            provider_id="bad_spend",
            display_name="Bad Spend",
            tier="paid_metered",
            auth_scheme="bearer",
            spending_cap_usd_default=5.0,
            compliance=meta,
        )


def _count_ast_environ_reads_by_file() -> dict[str, int]:
    """Count AST environment-access sites per file under src/auto_apply.

    Counting rule (exact, syntax-tree based):
    - +1 for every ``ast.Attribute`` node where ``node.value`` is ``ast.Name("os")``
      and ``node.attr`` is ``"environ"`` or ``"getenv"``;
    - +1 for every ``from os import environ`` or ``from os import getenv`` alias.
    """
    counts: dict[str, int] = {}
    for py_path in sorted(_SRC_DIR.rglob("*.py")):
        rel = py_path.relative_to(_SRC_DIR).as_posix()
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
        count = 0
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in {"environ", "getenv"}
            ):
                count += 1
            elif isinstance(node, ast.ImportFrom) and node.module == "os":
                for alias in node.names:
                    if alias.name in {"environ", "getenv"}:
                        count += 1
        if count:
            counts[rel] = count
    return counts


def test_ast_environment_read_ratchet_enforces_file_ceiling_and_retires_uncatalogued_vars() -> None:
    """TEETH / RATCHET:
    1. Enforces a lowered per-file AST ceiling on os.environ / os.getenv across
       src/auto_apply (down from 45 uses across 18 files), pinning gui/app.py
       and discovery_math_auditor.py at 0 and domain/config.py at <= 1 lazy
       unit-test fallback (never read at import time or during main() bootstrap).
    2. Verifies AUDIT_DISCOVERY and GPT4ALL_MODELS_DIR are routed through
       REGISTERED_ENV_VARS and OPTION_CATALOG.
    3. Verifies retired environment names (AUTO_APPLY_, AA_NO_CREATE_DIRS,
       unprefixed USER_DATA_DIR env read, and dead AA_DEBUG docstring) are gone.
    """
    from auto_apply.domain.options.catalog import OPTION_CATALOG_BY_KEY
    from auto_apply.domain.options.requests import (
        BOOTSTRAP_PRE_RESOLVER_ENV_VARS,
        REGISTERED_ENV_VARS,
    )

    assert REGISTERED_ENV_VARS.get("AUDIT_DISCOVERY") == "developer.audit_discovery"
    assert REGISTERED_ENV_VARS.get("GPT4ALL_MODELS_DIR") == "gpt4all.models_dir"
    assert "developer.audit_discovery" in OPTION_CATALOG_BY_KEY
    assert "gpt4all.models_dir" in OPTION_CATALOG_BY_KEY
    assert "AA_NO_CREATE_DIRS" not in BOOTSTRAP_PRE_RESOLVER_ENV_VARS
    assert "AA_NO_CREATE_DIRS" not in REGISTERED_ENV_VARS

    per_file_ceilings: dict[str, int] = {
        "adapters/primary/cli/dashboard.py": 1,
        "adapters/primary/cli/progress.py": 1,
        "adapters/secondary/browser/playwright_provider.py": 2,
        "adapters/secondary/browser/selenium_provider.py": 7,
        "adapters/secondary/os/detectors.py": 1,
        "adapters/secondary/os/execution_context_probe.py": 2,
        "application/services/install/engine.py": 3,
        "application/services/instance_registry.py": 2,
        "application/services/profile_lock.py": 2,
        "application/services/uninstall/engine.py": 1,
        "application/services/uninstall/finisher.py": 2,
        "domain/config.py": 1,
        "domain/models/timing.py": 1,
        "domain/services/research_identity.py": 1,
        "infrastructure/os_accessibility.py": 1,
        "infrastructure/policy_bootstrap.py": 1,
        "infrastructure/registry.py": 1,
        "main.py": 2,
    }
    counts = _count_ast_environ_reads_by_file()
    assert counts.get("adapters/primary/gui/app.py", 0) == 0
    assert counts.get("application/services/auditing/discovery_math_auditor.py", 0) == 0

    unexpected_files = sorted(set(counts) - set(per_file_ceilings))
    assert not unexpected_files, (
        f"New files reading os.environ directly outside resolver: "
        f"{[(f, counts[f]) for f in unexpected_files]}"
    )
    over_ceiling = {
        f: (counts[f], per_file_ceilings[f])
        for f in counts
        if counts[f] > per_file_ceilings[f]
    }
    assert not over_ceiling, f"Files exceeding os.environ AST ceiling: {over_ceiling}"
    assert sum(counts.values()) <= 32, f"Total os.environ AST count too high: {sum(counts.values())}"

    log_filter_src = (_SRC_DIR / "infrastructure" / "log_filter.py").read_text(encoding="utf-8")
    assert "AA_DEBUG" not in log_filter_src
    cfg_src = (_SRC_DIR / "domain" / "config.py").read_text(encoding="utf-8")
    assert "AUTO_APPLY_" not in cfg_src
    assert "AA_NO_CREATE_DIRS" not in cfg_src
    sel_src = (_SRC_DIR / "adapters" / "secondary" / "browser" / "selenium_provider.py").read_text(
        encoding="utf-8"
    )
    assert 'os.environ.get("USER_DATA_DIR")' not in sel_src


def test_every_active_option_acts_on_runtime_behaviour_outside_carriers_and_strategy_choices_are_distinct() -> None:
    """TEETH / RATCHET:
    Every OptionSpec marked status == 'active' must be read or acted on by at
    least one production module outside option carriers/resolvers/inspectors.
    Options copied into EffectiveConfig / Profile / Registry without a runtime
    actor must be marked status == 'planned' with a planned_owner. Strategy
    choice lists must contain only choices with distinct runtime behaviours.
    """
    from auto_apply.domain.options.catalog import OPTION_CATALOG, OPTION_CATALOG_BY_KEY

    expected_planned = {
        "store_session_logs",
        "log_retention_days",
        "comprehension_transitions.settle_quiet_reads",
        "comprehension_transitions.settle_t_max_s",
        "comprehension_transitions.new_windows_per_action",
        "comprehension_transitions.error_skeleton_tau",
        "page_load_timeout_seconds",
        "applications.inter_action_delay_ms",
        "applications.macro_pause_min_seconds",
        "applications.macro_pause_max_seconds",
        "applications.typing_wpm",
        "applications.typing_jitter_fraction",
        "applications.thinking_pause_probability",
        "applications.thinking_pause_min",
        "applications.thinking_pause_max",
    }
    for key in sorted(expected_planned):
        spec = OPTION_CATALOG_BY_KEY[key]
        assert spec.status == "planned", f"{key} has no runtime actor and must be status='planned'"
        assert spec.planned_owner, f"{key} lacks planned_owner"

    assert OPTION_CATALOG_BY_KEY["perception_strategy"].choices == ("math", "dom", "auto")
    assert OPTION_CATALOG_BY_KEY["discovery_strategy"].choices == ("live_browser", "static_fetch")

    carrier_only_files = {
        "domain/options/catalog.py",
        "domain/options/models.py",
        "domain/options/requests.py",
        "domain/options/policy_validator.py",
        "domain/options/policy_templates.py",
        "domain/models/effective_config.py",
        "domain/models/profile.py",
        "domain/models/policy.py",
        "domain/models/timing.py",
        "infrastructure/policy_resolver.py",
        "infrastructure/policy_bootstrap.py",
        "infrastructure/registry.py",
        "adapters/secondary/security/policy_enforcement.py",
        "adapters/secondary/security/os_policy_sources.py",
        "adapters/primary/cli/policy_screen.py",
        "adapters/primary/cli/plan_screen.py",
        "adapters/primary/gui/settings_editor.py",
        "application/services/preflight.py",
    }
    non_carrier_identifiers: set[str] = set()
    non_carrier_strings: set[str] = set()
    for py_path in sorted(_SRC_DIR.rglob("*.py")):
        rel = py_path.relative_to(_SRC_DIR).as_posix()
        if rel in carrier_only_files:
            continue
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                non_carrier_identifiers.add(node.attr)
            elif isinstance(node, ast.Name):
                non_carrier_identifiers.add(node.id)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                non_carrier_strings.add(node.value)

    # Explicit alias map only for active keys whose runtime reader uses a bridged
    # identifier (every single entry verified against a real runtime call site).
    verified_runtime_aliases: dict[str, str] = {
        "policy.allow_environment_overrides": "extract_env_option_requests",
        "policy.allow_custom_browser_binaries": "custom_browser_binaries_allowed",
        "policy.allow_debug_unredacted_console": "debug_unredacted_console_allowed",
        "policy.allow_plaintext_export": "check_profile_export",
        "policy.allowed_domains": "check_navigation_url",
        "policy.blocked_domains": "check_navigation_url",
        "policy.blocked_tools": "is_tool_blocked",
        "discovery.ats_platforms": "ats_platforms",
        "gpt4all.models_dir": "model_path",
        "developer.audit_discovery": "DiscoveryMathAuditor",
    }

    dead_active: list[str] = []
    for spec in OPTION_CATALOG:
        if spec.status != "active":
            continue
        leaf = spec.key.rsplit(".", 1)[-1]
        alias = verified_runtime_aliases.get(spec.key)
        matched = (
            leaf in non_carrier_identifiers
            or leaf in non_carrier_strings
            or spec.key in non_carrier_strings
            or (alias is not None and (alias in non_carrier_identifiers or alias in non_carrier_strings))
        )
        if not matched:
            dead_active.append(spec.key)

    assert not dead_active, f"Options marked active with zero runtime consumer: {dead_active}"


def test_all_markdown_guides_reference_only_real_cli_flags_and_registered_env_vars() -> None:
    """TEETH / RATCHET:
    Scans root SECURITY.md, DISCLAIMER.md, and packages/auto_apply/docs/**/*.md
    (excluding old_retired_files/) so no guide promises a CLI flag that
    main.build_arg_parser() does not accept or an AA_*/AUTO_APPLY_*/GPT4ALL_*
    environment variable that AA does not register.
    """
    import re

    import auto_apply.main as aa_main
    from auto_apply.domain.options.requests import (
        BOOTSTRAP_PRE_RESOLVER_ENV_VARS,
        REGISTERED_ENV_VARS,
    )

    assert hasattr(aa_main, "build_arg_parser"), "main.py must expose build_arg_parser()"
    parser = aa_main.build_arg_parser()
    real_flags: set[str] = {"--help", "--version"}
    for action in parser._actions:
        for opt in action.option_strings:
            if opt.startswith("--"):
                real_flags.add(opt)

    real_env_vars = set(REGISTERED_ENV_VARS) | set(BOOTSTRAP_PRE_RESOLVER_ENV_VARS)
    doc_stem_tokens = {
        "AA_ARCHITECTURE_BIBLE",
        "AA_ENGINE_MATH",
        "AA_MASTER_TODO",
        "AA_TODO_ADDITIONS",
        "AA_REPLAY_REGENERATE",
    }
    allowed_external_flags = {
        # Chromium internal launch switches discussed in container/browser docs
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--no-zygote",
        "--headless",
        "--disable-gpu",
        "--window-size",
        "--user-data-dir",
        "--proxy-server",
        "--host-resolver-rules",
        # Bootstrap install.sh / install.ps1 flags
        "--archive",
        "--allow-unverified-source",
        "--system",
        # Developer tooling flags (pytest, mypy, uv build, pagecomp benchmark, ADR metaphor)
        "--lf",
        "--pdb",
        "--out-dir",
        "--explicit-package-bases",
        "--ceiling-s",
        "--recall",
    }

    repo_root = _PKG_ROOT.parents[1]
    md_files: list[pathlib.Path] = []
    for root_doc in ("SECURITY.md", "DISCLAIMER.md"):
        candidate = repo_root / root_doc
        if candidate.is_file():
            md_files.append(candidate)
    for md_path in sorted((_PKG_ROOT / "docs").rglob("*.md")):
        if "old_retired_files" not in md_path.as_posix():
            md_files.append(md_path)

    aa_cmd_pat = re.compile(
        r"(?:python(?:\.exe)?\s+-m\s+auto_apply|\bauto-apply\b|\bAutoApply\.exe\b|launch_portable(?:\.sh|\.bat)?)\b([^\n`]*)"
    )
    flag_pat = re.compile(r"(?<![a-zA-Z0-9_-])(--[a-z][a-z0-9-]*)(?![a-z0-9-])")
    backtick_flag_pat = re.compile(r"`(--[a-z][a-z0-9-]*)(?:[=\s][^`]*)?`")
    other_tool_pat = re.compile(
        r"\b(?:pytest|ruff|mypy|git|gh|docker|podman|pyinstaller|pip|uv\s+(?:sync|lock|pip|build|venv)|install\.sh|install\.ps1|mkdocs|curl|gpg|openssl|icacls|setfacl|chmod|chown)\b",
        re.IGNORECASE,
    )
    negation_pat = re.compile(r"\bno\s+`--[a-z0-9-]+`", re.IGNORECASE)
    env_pat = re.compile(r"\b(AA_[A-Z0-9_]+|AUTO_APPLY_[A-Z0-9_]+|GPT4ALL_[A-Z0-9_]+)\b")
    retired_user_data_env_pat = re.compile(
        r"(?:export\s+USER_DATA_DIR|\$USER_DATA_DIR|%USER_DATA_DIR%|`USER_DATA_DIR`\s*\|\s*Override)"
    )

    flag_errors: list[str] = []
    env_errors: list[str] = []

    for md in md_files:
        rel = md.relative_to(repo_root).as_posix()
        for lineno, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            for match in aa_cmd_pat.finditer(line):
                tail = re.split(r"(?:\s+#|;|&&|\|\|)", match.group(1))[0]
                for fm in flag_pat.finditer(tail):
                    fl = fm.group(1)
                    if fl not in real_flags:
                        flag_errors.append(f"{rel}:{lineno}: command uses unknown flag {fl}")

            if not negation_pat.search(line):
                is_other_tool_only = bool(
                    other_tool_pat.search(line)
                    and "auto_apply" not in line
                    and "AutoApply" not in line
                )
                if not is_other_tool_only:
                    for bm in backtick_flag_pat.finditer(line):
                        fl = bm.group(1)
                        if fl not in real_flags and fl not in allowed_external_flags:
                            flag_errors.append(f"{rel}:{lineno}: guide names unknown flag {fl}")

            for em in env_pat.finditer(line):
                ev = em.group(1)
                if ev not in real_env_vars and ev not in doc_stem_tokens:
                    env_errors.append(f"{rel}:{lineno}: guide names unregistered env var {ev}")

            if retired_user_data_env_pat.search(line):
                env_errors.append(f"{rel}:{lineno}: guide uses retired USER_DATA_DIR env var")

    assert not flag_errors, "Guides reference non-existent CLI flags:\n" + "\n".join(flag_errors)
    assert not env_errors, "Guides reference unregistered env vars:\n" + "\n".join(env_errors)
