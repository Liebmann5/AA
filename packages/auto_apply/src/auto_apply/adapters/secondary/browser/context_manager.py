"""Manages browser context switching (frames, windows, shadow DOM).

Navigates the complex hierarchy of modern web pages for secondary adapters
that need to scan across iframes and tabs. Only depends on domain ports.
"""

import logging
from collections.abc import Callable
from typing import Any

from auto_apply.domain.options.models import PolicyViolationError
from auto_apply.domain.ports.browser_port import BrowserInterface
from auto_apply.domain.types import Locator

logger = logging.getLogger(__name__)


class ContextManager:
    """Manages the active context (Frame/Window/ShadowRoot) of the browser."""

    def __init__(self, browser: BrowserInterface, policy_guard: Any | None = None) -> None:
        self.browser = browser
        self._policy_guard: Any | None = policy_guard
        self.main_window = self._get_current_window_handle()
        self.known_windows: set[str] = {self.main_window} if self.main_window else set()

    def _raw_driver(self) -> Any | None:
        """Return the framework's raw driver when the browser exposes one.

        Formalizes the escape hatch: SeleniumAdapter exposes get_raw_driver();
        Playwright does not. Probed with getattr — NEVER isinstance with a
        runtime_checkable protocol, because on Python 3.12+ that check is
        evaluated with inspect.getattr_static, which does NOT invoke
        __getattr__. ResilientDriver only forwards get_raw_driver through
        __getattr__, so an isinstance probe silently returns False in
        production and disables tab switching. getattr goes through the
        forwarder and returns None only when the method genuinely does not
        exist (e.g. a Playwright adapter).
        """
        getter = getattr(self.browser, "get_raw_driver", None)
        if not callable(getter):
            return None
        return getter()

    # --- IFRAME MANAGEMENT ---

    def find_context_with_content(self, predicate: Callable[[BrowserInterface], bool]) -> bool:
        """Deep scans the page (iframes + shadow DOM) to find content matching a predicate.

        If found, the browser REMAINS in that context so you can interact/extract.
        Call reset() when done.
        """
        self.reset()
        if predicate(self.browser):
            return True

        if self._search_frames(predicate):
            return True

        return False

    def _search_frames(self, predicate: Callable) -> bool:
        """Iterates through all iframes in the current context."""
        iframes = self.browser.find_elements(Locator.TAG_NAME, "iframe")

        for i, frame in enumerate(iframes):
            try:
                self.browser.switch_to_iframe(frame)
                if predicate(self.browser):
                    logger.info("ContextManager: Target found in Iframe #%d", i)
                    return True

                nested_frames = self.browser.find_elements(Locator.TAG_NAME, "iframe")
                if nested_frames:
                    for j, nested in enumerate(nested_frames):
                        self.browser.switch_to_iframe(nested)
                        if predicate(self.browser):
                            logger.info("ContextManager: Target found in Nested Iframe #%d->%d", i, j)
                            return True
                        self.browser.switch_to_iframe(frame)

                self.browser.switch_to_default_content()

            except Exception:
                self.browser.switch_to_default_content()
                continue

        return False

    def reset(self) -> None:
        """Resets the browser to the main document."""
        self.browser.switch_to_default_content()

    # --- WINDOW / TAB MANAGEMENT ---

    def switch_to_new_tab(self) -> bool:
        """Identifies and switches to a newly opened tab/window."""
        raw = self._raw_driver()
        if raw is None:
            logger.debug("ContextManager: raw driver unavailable — tab switching disabled")
            return False
        try:
            current_handles = set(self._get_window_handles())
            new_handles = current_handles - self.known_windows

            if new_handles:
                target = list(new_handles)[0]
                logger.info("ContextManager: Switching to new tab %s", target)
                raw.switch_to.window(target)
                self.known_windows.add(target)
                if self._policy_guard is not None:
                    landed_url = getattr(self.browser, "current_url", "") or ""
                    if isinstance(landed_url, str) and landed_url:
                        try:
                            self._policy_guard.check_navigation_url(landed_url)
                        except PolicyViolationError:
                            self.close_current_tab_and_return()
                            raise
                return True
        except PolicyViolationError:
            raise
        except Exception as e:
            logger.error("Tab switch failed: %s", e)

        return False

    def close_current_tab_and_return(self) -> None:
        """Closes the active tab and returns to the main window."""
        raw = self._raw_driver()
        if raw is None:
            logger.debug("ContextManager: raw driver unavailable — cannot return to main tab")
            return
        try:
            current = self._get_current_window_handle()
            if current != self.main_window:
                self.browser.close()
                raw.switch_to.window(self.main_window)
                if current in self.known_windows:
                    self.known_windows.remove(current)
                logger.info("ContextManager: Closed tab and returned to main.")
        except Exception as e:
            logger.error("Failed to close tab: %s", e)

    # --- HELPERS ---

    def _get_current_window_handle(self) -> str:
        raw = self._raw_driver()
        if raw is None:
            return ""
        try:
            return raw.current_window_handle
        except Exception:
            return ""

    def _get_window_handles(self) -> list[str]:
        raw = self._raw_driver()
        if raw is None:
            return []
        try:
            return raw.window_handles
        except Exception:
            return []
