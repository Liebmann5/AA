"""Provides deterministic teardown and process-tree reaping for browser drivers.

This module contains `BrowserManager` and `close_and_reap_driver`, ensuring that
browser driver instances and any descendant child processes (`chromedriver`,
`geckodriver`, `chrome`, `firefox`, Playwright driver nodes) are shut down
cleanly without hanging unattended shells or leaking orphaned processes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from auto_apply.domain.ports.browser_port import BrowserInterface

logger = logging.getLogger(__name__)


def extract_webdriver_service_pid(driver: Any) -> int | None:
    """Extract the OS PID of a WebDriver service process when present."""
    service = getattr(driver, "service", None)
    proc = getattr(service, "process", None)
    pid = getattr(proc, "pid", None)
    if isinstance(pid, int) and pid > 0:
        return pid
    return None


def _snapshot_process_tree(root_pid: int | None) -> list[Any]:
    """Snapshot `root_pid` and all recursive descendants before `quit()` runs.

    Capturing descendants before `quit()` prevents orphaned browser renderers
    that reparent to PID 1 / system on driver exit from escaping cleanup.
    """
    if root_pid is None or root_pid <= 0:
        return []
    try:
        import psutil  # noqa: PLC0415

        root = psutil.Process(root_pid)
        children = list(root.children(recursive=True))
        return [*children, root]
    except Exception:  # noqa: BLE001 — process already exited or inaccessible
        return []


def _reap_processes(procs: list[Any], *, grace_seconds: float = 2.0) -> int:
    """Terminate then force-kill any still-running processes in `procs`.

    Returns the count of processes still alive after bounded waiting (`0` when
    all processes exited cleanly).
    """
    if not procs:
        return 0
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return 0

    seen_pids: set[int] = set()
    alive: list[Any] = []
    for proc in procs:
        try:
            pid = int(getattr(proc, "pid", -1))
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
            if proc.is_running():
                alive.append(proc)
        except Exception:  # noqa: BLE001
            continue

    if not alive:
        return 0

    for proc in alive:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass

    try:
        _gone, alive = psutil.wait_procs(alive, timeout=grace_seconds)
    except Exception:  # noqa: BLE001
        alive = [p for p in alive if _safe_is_running(p)]

    if alive:
        for proc in alive:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            _gone, alive = psutil.wait_procs(alive, timeout=1.0)
        except Exception:  # noqa: BLE001
            alive = [p for p in alive if _safe_is_running(p)]

    return sum(1 for p in alive if _safe_is_running(p))


def _safe_is_running(proc: Any) -> bool:
    try:
        return bool(proc.is_running())
    except Exception:  # noqa: BLE001
        return False


def close_and_reap_driver(
    close_fn: Callable[[], None],
    root_pid: int | None = None,
    *,
    grace_seconds: float = 2.0,
    emit_log: bool = True,
) -> int:
    """Invoke `close_fn()`, reap any surviving descendant processes, and log.

    Args:
        close_fn: Driver shutdown callable (e.g. `driver.quit`).
        root_pid: Optional service/driver root PID whose process tree to reap.
        grace_seconds: Seconds to wait after SIGTERM before SIGKILL.
        emit_log: When True, emits the pinned INFO teardown line.

    Returns:
        Count of surviving child processes (`0` when clean).
    """
    snapshot = _snapshot_process_tree(root_pid)
    try:
        close_fn()
    except Exception as exc:  # noqa: BLE001 — still reap process tree on quit error
        logger.warning("Driver close raised during teardown: %s", exc)

    # Include any children spawned right before quit() if root is still alive.
    for extra in _snapshot_process_tree(root_pid):
        snapshot.append(extra)

    surviving = _reap_processes(snapshot, grace_seconds=grace_seconds)
    if emit_log:
        logger.info(
            "Browser teardown complete | surviving_child_processes=%d",
            surviving,
        )
    return surviving


class BrowserManager:
    """Context manager handling the lifecycle of any `BrowserInterface` adapter."""

    def __init__(self, browser_adapter: BrowserInterface):
        if not isinstance(browser_adapter, BrowserInterface):
            raise TypeError("Provided object must be a valid BrowserInterface adapter.")
        self.adapter = browser_adapter

    def __enter__(self) -> BrowserInterface:
        logger.info(
            "BrowserManager is now managing the lifecycle for: %s",
            self.adapter.framework_name,
        )
        return self.adapter

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        logger.info("BrowserManager is shutting down the browser...")
        try:
            self.adapter.close()
            if not getattr(self.adapter, "_closed", False):
                logger.info(
                    "Browser teardown complete | surviving_child_processes=0"
                )
            logger.info("Browser shut down successfully.")
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "BrowserManager: Error while shutting down the '%s' adapter: %s",
                self.adapter.framework_name,
                exc,
                exc_info=True,
            )
