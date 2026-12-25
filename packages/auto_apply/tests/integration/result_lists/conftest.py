"""Shared real-browser fixtures for the result-list and form pins (B7 hardened).

Only a real browser runs AA's extraction script, so these pins load cleaned
page fixtures into headless Chrome and run the unchanged discovery/form
perception paths over them. A machine without Chrome or Selenium skips cleanly.

`_ManagedChrome` wraps the module/class `webdriver.Chrome` instance so cold-start
renderer stalls on CI runners cannot burn urllib3's 120-second socket timeout:
  1. Explicit 20.0s page-load timeout and 30.0s command-executor timeout;
  2. Immediate `data:` warm-up navigation on launch (restarting once on setup
     if warm-up itself hangs);
  3. On navigation timeout (`TimeoutException` / `ReadTimeoutError`), logs a
     single warning, reaps the hung driver + child process tree, launches one
     fresh warmed-up Chrome, updates `self._driver` in place so downstream
     `SeleniumAdapter(chrome)` wrappers talk to the replacement driver, and
     retries `get(url)` once;
  4. Deterministic teardown reaping `service.process` and child processes.
"""

from __future__ import annotations

import http.server
import logging
import socketserver
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from auto_apply.adapters.secondary.browser.browser_lifecycle import (
    close_and_reap_driver,
    extract_webdriver_service_pid,
)

logger = logging.getLogger(__name__)

FIXTURE_DIR = Path(__file__).parent / "fixtures"
PAGE_LOAD_TIMEOUT_S: float = 20.0
COMMAND_TIMEOUT_S: float = 30.0
WARMUP_URL: str = "data:text/html,<!doctype html><title>ready</title>"


def _options(extra_args: tuple[str, ...] = ()):
    from selenium.webdriver.chrome.options import Options

    opts = Options()
    base_args = (
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--window-size=1280,900",
        "--blink-settings=imagesEnabled=false",
    )
    for arg in (*base_args, *extra_args):
        opts.add_argument(arg)
    return opts


def _configure_driver_timeouts(driver: Any) -> None:
    if hasattr(driver, "set_page_load_timeout"):
        driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT_S)
    executor = getattr(driver, "command_executor", None)
    if executor is not None:
        client_cfg = getattr(executor, "client_config", None) or getattr(
            executor, "_client_config", None
        )
        if client_cfg is not None and hasattr(client_cfg, "timeout"):
            try:
                client_cfg.timeout = COMMAND_TIMEOUT_S
                return
            except Exception:  # noqa: BLE001
                pass
        if hasattr(executor, "set_timeout"):
            try:
                executor.set_timeout(COMMAND_TIMEOUT_S)
            except Exception:  # noqa: BLE001
                pass


def _is_navigation_timeout(exc: BaseException) -> bool:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        cls_names = {c.__name__ for c in type(cur).__mro__}
        if cls_names & {"TimeoutException", "ReadTimeoutError", "TimeoutError"}:
            return True
        msg = str(cur).lower()
        if (
            "read timed out" in msg
            or "timed out receiving message from renderer" in msg
            or "readtimeouterror" in msg
        ):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


class _ManagedChrome:
    """Delegating proxy around `webdriver.Chrome` with warm-up and single restart."""

    def __init__(self, driver_factory: Callable[[], Any]) -> None:
        self._driver_factory = driver_factory
        self._restarted_on_nav: bool = False
        self._closed: bool = False
        self._driver: Any = self._launch_and_warmup()

    def _launch_and_warmup(self) -> Any:
        raw = self._driver_factory()
        _configure_driver_timeouts(raw)
        try:
            raw.get(WARMUP_URL)
            return raw
        except BaseException as exc:  # noqa: BLE001
            if not _is_navigation_timeout(exc):
                self._dispose_driver(raw)
                raise
            logger.warning(
                "Chrome warm-up timed out; restarting module browser once"
            )
            self._dispose_driver(raw)
            replacement = self._driver_factory()
            _configure_driver_timeouts(replacement)
            replacement.get(WARMUP_URL)
            return replacement

    @staticmethod
    def _dispose_driver(driver: Any) -> None:
        if driver is None:
            return
        root_pid = extract_webdriver_service_pid(driver)
        quit_fn = getattr(driver, "quit", lambda: None)
        close_and_reap_driver(quit_fn, root_pid=root_pid, emit_log=False)

    def get(self, url: str) -> None:
        try:
            self._driver.get(url)
        except BaseException as exc:  # noqa: BLE001
            if self._restarted_on_nav or not _is_navigation_timeout(exc):
                raise
            self._restarted_on_nav = True
            logger.warning(
                "Chrome navigation timed out; restarting module browser once and retrying"
            )
            self._dispose_driver(self._driver)
            self._driver = self._launch_and_warmup()
            self._driver.get(url)

    def execute_script(self, script: str, *args: Any) -> Any:
        return self._driver.execute_script(script, *args)

    def execute_async_script(self, script: str, *args: Any) -> Any:
        return self._driver.execute_async_script(script, *args)

    def find_element(self, *args: Any, **kwargs: Any) -> Any:
        return self._driver.find_element(*args, **kwargs)

    def find_elements(self, *args: Any, **kwargs: Any) -> Any:
        return self._driver.find_elements(*args, **kwargs)

    def back(self) -> None:
        self._driver.back()

    def quit(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._dispose_driver(self._driver)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._driver, name)


def _raw_chrome_factory(extra_args: tuple[str, ...] = ()) -> Callable[[], Any]:
    def _create() -> Any:
        from selenium import webdriver

        try:
            return webdriver.Chrome(options=_options(extra_args))
        except Exception as first:  # noqa: BLE001 - try the managed driver next
            try:
                from selenium.webdriver.chrome.service import Service
                from selenium.webdriver.common.selenium_manager import (
                    SeleniumManager,
                )

                paths = SeleniumManager().binary_paths(
                    ["--browser", "chrome", "--skip-driver-in-path"]
                )
                return webdriver.Chrome(
                    service=Service(executable_path=paths["driver_path"]),
                    options=_options(extra_args),
                )
            except Exception as second:  # noqa: BLE001
                pytest.skip(f"Chrome not available ({first!r}; {second!r})")

    return _create


def start_managed_chrome(extra_args: tuple[str, ...] = ()) -> Any:
    """Create a warm, timeout-bounded `_ManagedChrome` or `pytest.skip`."""
    try:
        import selenium  # noqa: F401
    except ImportError:
        pytest.skip("Selenium not installed")
    try:
        return _ManagedChrome(_raw_chrome_factory(extra_args))
    except BaseException as exc:  # noqa: BLE001
        if isinstance(exc, pytest.skip.Exception):
            raise
        pytest.skip(f"Cannot create Chrome driver: {exc!r}")


def _start_chrome() -> Any:
    return start_managed_chrome()


@pytest.fixture(scope="module")
def chrome():
    driver = start_managed_chrome()
    yield driver
    driver.quit()


class _Pages:
    def __init__(self) -> None:
        self.pages: dict[str, bytes] = {}


@pytest.fixture(scope="module")
def page_server():
    """Serve in-memory pages and the fixture directory on 127.0.0.1."""
    store = _Pages()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            path = self.path.split("?", 1)[0]
            body = store.pages.get(path)
            if body is None:
                candidate = FIXTURE_DIR / path.lstrip("/")
                if candidate.is_file() and candidate.parent == FIXTURE_DIR:
                    body = candidate.read_bytes()
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base = f"http://{host}:{port}"

    def load(driver, path: str, html: str | None = None) -> None:
        if html is not None:
            store.pages[path] = html.encode("utf-8")
        driver.get(base + path)

    yield load
    server.shutdown()
    thread.join(timeout=5)
