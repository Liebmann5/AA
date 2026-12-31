import functools
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import auto_apply.domain.config as _domain_config
from auto_apply.domain.models.motion import MotionCapabilities, MotionPlan

if TYPE_CHECKING:
    from auto_apply.domain.config import LOG_DIR


def _current_log_dir() -> Path:
    override = globals().get("LOG_DIR")
    if isinstance(override, Path):
        return override
    return _domain_config.LOG_DIR


def __getattr__(name: str) -> Any:
    if name == "LOG_DIR":
        return _current_log_dir()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
from auto_apply.domain.options.models import PolicyViolationError
from auto_apply.domain.ports.browser_port import BrowserInterface, ElementInterface
from auto_apply.domain.services.navigation_landing import Landing, check_landing

logger = logging.getLogger(__name__)

class PageLoadError(Exception):
    pass

class AuthWallError(Exception):
    pass

class ResilientDriver(BrowserInterface):
    """A Decorator/Wrapper that adds enterprise-grade resilience to any browser adapter.

    Capabilities:
    1. Deep DOM Search (Recursive Iframe traversal).
    2. Tab Management (Focus control).
    3. Health Checks (404/Login detection).
    4. Context manager support (forwarded to wrapped driver).
    5. Navigation timeout recovery with exponential backoff.

    Clicking is deliberately NOT one of them. Every click in AA goes through
    the interaction tool (application/services/page_action), which owns the
    probe, the ladder, pacing and the session tally. The old ``click()``
    helper and its overlay-dismissal fallback were removed: no callers, and
    both jobs are covered — clicks by the tool, overlays by
    InterruptionHandler with the tool injected.
    """

    # ── Navigation timeout recovery constants ────────────────────────────────
    _NAV_TIMEOUT_SECONDS: int = 30
    _NAV_MAX_RETRIES: int = 2

    def __init__(self, driver: BrowserInterface, policy_guard: Any | None = None):
        self._command_lock = threading.RLock()
        self._driver = driver
        self._policy_guard: Any | None = policy_guard
        self._main_window = getattr(driver, 'current_window_handle', None)
        self._requested_url: str | None = None

    def set_policy_guard(self, policy_guard: Any | None) -> None:
        """Bind or update the session RuntimePolicyGuard on this resilient driver."""
        self._policy_guard = policy_guard

    def __enter__(self):
        if hasattr(self._driver, '__enter__'):
            self._driver.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if hasattr(self._driver, '__exit__'):
            return self._driver.__exit__(exc_type, exc_val, exc_tb)
        return False

    # ------------------------------------------------------------------
    # BrowserInterface abstract properties
    # ------------------------------------------------------------------

    @property
    def framework_name(self) -> str:
        return self._driver.framework_name

    @property
    def title(self) -> str:
        return self._driver.title

    @property
    def page_source(self) -> str:
        return self._driver.page_source

    @property
    def current_url(self) -> str:
        return self._driver.current_url

    # ------------------------------------------------------------------
    # BrowserInterface abstract methods – navigation
    # ------------------------------------------------------------------

    def get(self, url: str) -> None:
        with self._command_lock:
            if self._policy_guard is not None:
                self._policy_guard.check_navigation_url(url)
            try:
                # Suppress noisy log for about:blank navigation (P1-16)
                if url != "about:blank":
                    logger.info("Navigating to: %s", url)
                self._requested_url = None if url == "about:blank" else url
                self._driver.get(url)
                self._wait_for_ready_state()
                raw_current = self._driver.current_url
                if self._policy_guard is not None and isinstance(raw_current, str) and raw_current:
                    try:
                        self._policy_guard.check_navigation_url(raw_current)
                    except PolicyViolationError:
                        self._requested_url = None
                        try:
                            self._driver.get("about:blank")
                        except Exception:
                            pass
                        raise
                title = self._driver.title.lower()
                current_url = (raw_current if isinstance(raw_current, str) else "").lower()
                if "404" in title or "not found" in title:
                    raise PageLoadError(f"Page not found: {url}")
                if "login" in current_url and "login" not in url.lower():
                    if "sign in" in title or "log in" in title:
                        raise AuthWallError(f"Redirected to Auth Wall: {current_url}")
            except PolicyViolationError:
                raise
            except Exception as e:
                logger.error("Navigation failed: %s", e)
                self.save_screenshot(str(_current_log_dir() / f"error_nav_{int(time.time())}.png"))
                raise e

    def navigate_with_timeout_recovery(
        self,
        url: str,
        timeout_seconds: int | None = None,
        max_retries: int | None = None,
    ) -> bool:
        """Navigate to a URL with timeout recovery and retry."""
        if self._policy_guard is not None:
            try:
                self._policy_guard.check_navigation_url(url)
            except PolicyViolationError:
                return False

        timeout = timeout_seconds if timeout_seconds is not None else self._NAV_TIMEOUT_SECONDS
        retries = max_retries if max_retries is not None else self._NAV_MAX_RETRIES

        for attempt in range(1, retries + 1):
            try:
                set_timeout = getattr(self._driver, "set_page_load_timeout", None)
                if callable(set_timeout):
                    set_timeout(timeout)

                self._requested_url = None if url == "about:blank" else url
                self._driver.get(url)
                raw_current = self._driver.current_url
                if self._policy_guard is not None and isinstance(raw_current, str) and raw_current:
                    try:
                        self._policy_guard.check_navigation_url(raw_current)
                    except PolicyViolationError:
                        self._requested_url = None
                        try:
                            self._driver.get("about:blank")
                        except Exception:
                            pass
                        return False
                return True

            except Exception as exc:
                err_str = str(exc).lower()

                # ── Permanent failures: bad URL, DNS failure, etc. ──────────
                permanent = any(kw in err_str for kw in (
                    "net::err_name_not_resolved",
                    "invalid url",
                    "net::err_connection_refused",
                    "net::err_connection_closed",
                    "net::err_cert_",
                    "err_aborted",
                ))
                if permanent:
                    logger.warning(
                        "Navigation permanent failure | attempt=%d/%d url=%s — %s",
                        attempt, retries, url[:60], exc,
                    )
                    return False

                # ── Transient failure (timeout, etc.) — retry ──────────────
                logger.warning(
                    "Navigation error | attempt=%d/%d url=%s — %s",
                    attempt, retries, url[:60], exc,
                )

                if attempt < retries:
                    # Stop any hung page load so the next attempt starts clean.
                    try:
                        self._driver.execute_script("window.stop();")
                    except Exception:
                        pass
                    time.sleep(2.0)
                else:
                    logger.error(
                        "Navigation permanently failed after %d attempts | url=%s",
                        retries, url[:60],
                    )
                    return False

        return False

    def confirm_arrival(self) -> Landing | None:
        """See :meth:`BrowserInterface.confirm_arrival`."""
        requested = self._requested_url
        if requested is None:
            return None
        with self._command_lock:
            try:
                now = self._driver.current_url
            except Exception:
                return None
        if not isinstance(now, str) or not now:
            return None
        return check_landing(requested, now)

    def back(self) -> None:
        with self._command_lock:
            self._driver.back()

    def close(self) -> None:
        with self._command_lock:
            self._driver.close()

    # ------------------------------------------------------------------
    # BrowserInterface abstract methods – element location
    # ------------------------------------------------------------------

    def find_element(self, by: str, selector: str) -> ElementInterface | None:
        with self._command_lock:
            try:
                el = self._driver.find_element(by, selector)
                if el:
                    return el
            except Exception:
                pass
            found = self._search_frames_recursive(by, selector)
            if found:
                return found
            self._driver.switch_to_default_content()
            return None

    def find_elements(self, by: str, selector: str) -> list[ElementInterface]:
        with self._command_lock:
            return self._driver.find_elements(by, selector)

    def wait_for_element(self, by: str, selector: str, timeout: int = 10) -> ElementInterface | None:
        with self._command_lock:
            return self._driver.wait_for_element(by, selector, timeout=timeout)

    # ------------------------------------------------------------------
    # BrowserInterface abstract methods – scripting & context
    # ------------------------------------------------------------------

    def execute_script(self, script: str, *args) -> object:
        with self._command_lock:
            return self._driver.execute_script(script, *args)

    def switch_to_iframe(self, iframe_element: ElementInterface) -> None:
        with self._command_lock:
            self._driver.switch_to_iframe(iframe_element)

    def switch_to_default_content(self) -> None:
        with self._command_lock:
            self._driver.switch_to_default_content()

    # ------------------------------------------------------------------
    # BrowserInterface abstract methods – cookies
    # ------------------------------------------------------------------

    def get_cookies(self) -> list[dict]:
        with self._command_lock:
            return self._driver.get_cookies()

    def add_cookie(self, cookie: dict) -> None:
        with self._command_lock:
            self._driver.add_cookie(cookie)

    # ------------------------------------------------------------------
    # BrowserInterface abstract methods – mouse & scroll
    # ------------------------------------------------------------------

    def scroll_by_offset(self, x: int, y: int) -> None:
        with self._command_lock:
            self._driver.scroll_by_offset(x, y)

    def move_mouse_by_offset(self, x: int, y: int) -> None:
        with self._command_lock:
            self._driver.move_mouse_by_offset(x, y)

    def move_mouse_to_element(self, element: ElementInterface, offset_x: int = 0, offset_y: int = 0) -> None:
        with self._command_lock:
            self._driver.move_mouse_to_element(element, offset_x, offset_y)

    def perform_mouse_fidget(self) -> None:
        with self._command_lock:
            self._driver.perform_mouse_fidget()

    def execute_motion(self, plan: MotionPlan) -> None:
        with self._command_lock:
            return self._driver.execute_motion(plan)

    @property
    def motion_capabilities(self) -> MotionCapabilities:
        return self._driver.motion_capabilities

    # ------------------------------------------------------------------
    # BrowserInterface abstract methods – screenshots
    # ------------------------------------------------------------------

    def save_screenshot(self, filepath: str) -> None:
        with self._command_lock:
            self._driver.save_screenshot(filepath)

    # ------------------------------------------------------------------
    # Additional public helpers (not part of BrowserInterface)
    # ------------------------------------------------------------------

    def is_alive(self) -> bool:
        """Health-check probe; intentionally lock‑free to avoid deadlock with health monitor.

        Uses ``execute_script('return 1')`` for both Selenium and Playwright
        adapters — the lightest possible command that exercises the active session.
        """
        driver = self._driver
        if driver is None:
            return False
        try:
            _ = driver.execute_script("return 1")
            return True
        except Exception:
            return False

    def try_acquire_command_lock(self) -> bool:
        """Non‑blocking acquire for health probing."""
        return self._command_lock.acquire(blocking=False)

    def release_command_lock(self) -> None:
        """Release lock previously taken via try_acquire_command_lock."""
        try:
            self._command_lock.release()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------
    # Dynamic fallback for adapter‑specific methods (e.g. get_raw_driver)
    # ------------------------------------------------------------------

    def __getattr__(self, name):
        """Forward unknown attributes to the wrapped driver under command lock."""
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)

        driver = self.__dict__.get("_driver")
        if driver is None:
            raise AttributeError(name)

        lock = self.__dict__.get("_command_lock")
        if lock is None:
            return getattr(driver, name)

        with lock:
            attr = getattr(driver, name)

        if callable(attr):
            @functools.wraps(attr)
            def _locked_call(*args, **kwargs):
                with lock:
                    try:
                        return attr(*args, **kwargs)
                    except Exception as e:
                        if "target window already closed" in str(e).lower() or "invalid session id" in str(e).lower():
                            logger.debug("Driver operation aborted: Browser was closed (%s)", name)
                            raise PageLoadError("Browser session was closed.")
            return _locked_call
        return attr

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _wait_for_ready_state(self):
        for _ in range(20):
            try:
                state = self._driver.execute_script("return document.readyState")
                if state == "complete":
                    return
            except Exception:
                pass
            time.sleep(0.5)

    def _search_frames_recursive(self, by, selector, depth=0) -> ElementInterface | None:
        if depth > 2:
            return None
        frames = self._driver.find_elements("tag name", "iframe")
        for frame in frames:
            try:
                self._driver.switch_to_iframe(frame)
                el = self._driver.find_element(by, selector)
                if el:
                    return el
                found = self._search_frames_recursive(by, selector, depth + 1)
                if found:
                    return found
                self._driver.switch_to_default_content()
            except Exception:
                self._driver.switch_to_default_content()
        return None
