"""Early startup bootstrap for mandatory OS policy, trust tier, and RuntimePaths.

Executes before logging configuration, database opening, or directory creation
so mandatory locks (such as ``allow_environment_overrides`` and
``allow_debug_unredacted_console``) govern the process from its first action.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import auto_apply.domain.config as _domain_config
from auto_apply.adapters.secondary.os.execution_context_probe import (
    ExecutionContextProbe,
)
from auto_apply.adapters.secondary.persistence.policy_manager import (
    set_active_policy_bundle,
)
from auto_apply.adapters.secondary.security.os_policy_sources import (
    OSPolicySourceAdapter,
)
from auto_apply.domain.config import RuntimePaths, configure_runtime_paths
from auto_apply.domain.models.execution_context import (
    ExecutionContextSnapshot,
    InstallTrustTier,
)
from auto_apply.domain.options.models import PolicyBootstrapError
from auto_apply.domain.options.requests import (
    extract_cli_option_requests,
    extract_env_option_requests,
)
from auto_apply.domain.ports.execution_context_port import ExecutionContextProbePort
from auto_apply.domain.ports.policy_source_port import (
    PolicyBundle,
    PolicySourcePort,
    PolicySourceStatus,
)
from auto_apply.infrastructure.policy_resolver import PolicyResolver, ResolvedConfig

_ACTIVE_CONTEXT: ExecutionContextSnapshot | None = None


def _resolve_environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return environ if environ is not None else os.environ


def get_active_execution_context() -> ExecutionContextSnapshot | None:
    """Return the startup-probed ExecutionContextSnapshot if bootstrap has run."""
    return _ACTIVE_CONTEXT


def get_active_trust_tier() -> InstallTrustTier | None:
    """Return the active InstallTrustTier if bootstrap has run."""
    return _ACTIVE_CONTEXT.trust_tier if _ACTIVE_CONTEXT is not None else None


def reset_policy_bootstrap_state() -> None:
    """Reset cached startup execution context and policy bundle (for hermetic tests)."""
    global _ACTIVE_CONTEXT
    _ACTIVE_CONTEXT = None
    set_active_policy_bundle(None)


@dataclass(frozen=True)
class PolicyBootstrapResult:
    """Frozen result of early startup policy, context, and path bootstrap."""

    context: ExecutionContextSnapshot
    policy_bundle: PolicyBundle
    runtime_paths: RuntimePaths
    pre_profile_resolved: ResolvedConfig


@dataclass(frozen=True)
class CheckPolicyDiagnostic:
    """Offline --check-policy inspection result (valid or broken mandatory policy)."""

    context: ExecutionContextSnapshot
    policy_bundle: PolicyBundle | None
    failure: PolicyBootstrapError | None
    failure_statuses: tuple[PolicySourceStatus, ...]
    pre_profile_resolved: ResolvedConfig | None


class PolicyBootstrapService:
    """Coordinates ExecutionContextProbePort, PolicySourcePort, and RuntimePaths."""

    def __init__(
        self,
        *,
        policy_adapter: PolicySourcePort | None = None,
        context_probe: ExecutionContextProbePort | None = None,
        trusted_install_manifest_roots: Sequence[Path] | None = None,
    ) -> None:
        self._policy_port: PolicySourcePort | None = policy_adapter
        self._context_port: ExecutionContextProbePort | None = context_probe
        self._trusted_manifest_roots = trusted_install_manifest_roots

    def _build_policy_port(self, env: Mapping[str, str]) -> PolicySourcePort:
        if self._policy_port is not None:
            return self._policy_port
        prog_raw = env.get("PROGRAMDATA", r"C:\ProgramData")
        return OSPolicySourceAdapter(programdata_dir=Path(prog_raw))

    def _build_context_port(self, env: Mapping[str, str]) -> ExecutionContextProbePort:
        if self._context_port is not None:
            return self._context_port
        return ExecutionContextProbe(environ=env)

    @staticmethod
    def _resolve_default_user_install_root(
        env: Mapping[str, str],
        *,
        allow_env: bool,
        trust_tier: InstallTrustTier,
    ) -> Path | None:
        if (
            not allow_env
            and trust_tier != InstallTrustTier.OS_ENFORCED
            and env.get("AA_MANAGED_ROOT")
        ):
            from auto_apply.application.services.install.engine import (  # noqa: PLC0415
                InstallEnvironment,
            )

            try:
                cand_default = InstallEnvironment.default_root()
                if Path(env["AA_MANAGED_ROOT"]).resolve() == cand_default.resolve():
                    return cand_default
            except Exception:
                return None
        return None

    def bootstrap(
        self,
        *,
        argv: Sequence[str],
        environ: Mapping[str, str] | None = None,
        freeze_global_state: bool = True,
    ) -> PolicyBootstrapResult:
        """Validate mandatory policy, resolve trust tier & paths, and check CLI flags."""
        global _ACTIVE_CONTEXT
        env = _resolve_environ(environ)
        is_portable = "--portable" in argv

        context_port = self._build_context_port(env)
        initial_ctx = context_port.probe(is_portable_flag=is_portable)
        policy_port = self._build_policy_port(env)
        bundle = policy_port.load_policy_bundle()

        cli_reqs = extract_cli_option_requests(argv)
        env_reqs = extract_env_option_requests(env)
        pre_resolved = PolicyResolver.resolve(
            user_settings={},
            admin_policy=bundle.mandatory,
            recommended_policy=bundle.recommended,
            trust_tier=initial_ctx.trust_tier,
            cli_requests=cli_reqs,
            env_requests=env_reqs,
        )

        allow_env = bool(
            pre_resolved.effective_config["policy"]["allow_environment_overrides"]
        )
        policy_src = (
            bundle.mandatory.policy_source
            if bundle.mandatory is not None
            else initial_ctx.trust_tier.value
        )
        default_user_root = self._resolve_default_user_install_root(
            env,
            allow_env=allow_env,
            trust_tier=initial_ctx.trust_tier,
        )

        if freeze_global_state:
            paths = configure_runtime_paths(
                environ=env,
                allow_environment_overrides=allow_env,
                is_portable_flag=is_portable,
                trusted_install_manifest_roots=self._trusted_manifest_roots,
                default_user_install_root=default_user_root,
                fail_on_unverifiable_managed_root=True,
                policy_source=policy_src,
            )
            final_ctx = context_port.probe(
                data_dir=paths.user_data_dir,
                is_portable_flag=is_portable,
            )
            _ACTIVE_CONTEXT = final_ctx
            set_active_policy_bundle(bundle)
        else:
            paths = _domain_config.RuntimePaths.resolve(
                environ=env,
                allow_environment_overrides=allow_env,
                is_portable_flag=is_portable,
                trusted_install_manifest_roots=self._trusted_manifest_roots,
                default_user_install_root=default_user_root,
                fail_on_unverifiable_managed_root=True,
                policy_source=policy_src,
            )
            final_ctx = context_port.probe(
                data_dir=paths.user_data_dir,
                is_portable_flag=is_portable,
            )

        return PolicyBootstrapResult(
            context=final_ctx,
            policy_bundle=bundle,
            runtime_paths=paths,
            pre_profile_resolved=pre_resolved,
        )

    def inspect_for_check_policy(
        self,
        *,
        argv: Sequence[str],
        environ: Mapping[str, str] | None = None,
    ) -> CheckPolicyDiagnostic:
        """Inspect policy stores offline for --check-policy without creating dirs or failing early."""
        env = _resolve_environ(environ)
        clean_argv = [a for a in argv if a != "--check-policy"]
        is_portable = "--portable" in clean_argv
        context_port = self._build_context_port(env)
        ctx = context_port.probe(is_portable_flag=is_portable)
        policy_port = self._build_policy_port(env)

        try:
            bundle = policy_port.load_policy_bundle()
        except PolicyBootstrapError as exc:
            fail_statuses: tuple[PolicySourceStatus, ...] = getattr(
                policy_port, "last_failure_statuses", ()
            )
            return CheckPolicyDiagnostic(
                context=ctx,
                policy_bundle=None,
                failure=exc,
                failure_statuses=fail_statuses,
                pre_profile_resolved=None,
            )

        cli_reqs = extract_cli_option_requests(clean_argv)
        env_reqs = extract_env_option_requests(env)
        try:
            pre_resolved = PolicyResolver.resolve(
                user_settings={},
                admin_policy=bundle.mandatory,
                recommended_policy=bundle.recommended,
                trust_tier=ctx.trust_tier,
                cli_requests=cli_reqs,
                env_requests=env_reqs,
            )
            allow_env = bool(
                pre_resolved.effective_config["policy"]["allow_environment_overrides"]
            )
            policy_src = (
                bundle.mandatory.policy_source
                if bundle.mandatory is not None
                else ctx.trust_tier.value
            )
            default_user_root = self._resolve_default_user_install_root(
                env,
                allow_env=allow_env,
                trust_tier=ctx.trust_tier,
            )
            _domain_config.RuntimePaths.resolve(
                environ=env,
                allow_environment_overrides=allow_env,
                is_portable_flag=is_portable,
                trusted_install_manifest_roots=self._trusted_manifest_roots,
                default_user_install_root=default_user_root,
                fail_on_unverifiable_managed_root=True,
                policy_source=policy_src,
            )
        except PolicyBootstrapError as exc:
            return CheckPolicyDiagnostic(
                context=ctx,
                policy_bundle=bundle,
                failure=exc,
                failure_statuses=bundle.source_statuses,
                pre_profile_resolved=None,
            )

        return CheckPolicyDiagnostic(
            context=ctx,
            policy_bundle=bundle,
            failure=None,
            failure_statuses=(),
            pre_profile_resolved=pre_resolved,
        )


__all__ = (
    "CheckPolicyDiagnostic",
    "PolicyBootstrapResult",
    "PolicyBootstrapService",
    "get_active_execution_context",
    "get_active_trust_tier",
)
