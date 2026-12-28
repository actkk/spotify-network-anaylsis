from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from spotify_graph.config import Settings, get_settings
from spotify_graph.logging import get_logger

LOGGER = get_logger(__name__)

# Looks at the web player itself: logged-out pages always show a Log in
# button, logged-in pages show the account button instead.
SESSION_STATE_JS = """
if (document.querySelector("[data-testid='login-button']")) return 'out';
if (document.querySelector(
    "[data-testid='user-widget-link'], [data-testid='user-widget-name'], [data-testid='user-widget-avatar']"))
  return 'in';
if (document.querySelector("[data-testid='global-nav-bar'], [data-testid='now-playing-bar']")) return 'ready';
return 'unknown';
"""


@dataclass(slots=True)
class AuthResult:
    success: bool
    error: Optional[str] = None


class SpotifyWebAuthenticator:
    """Handles browser automation for Spotify web login."""

    def __init__(self, driver: WebDriver, *, settings: Optional[Settings] = None) -> None:
        self.driver = driver
        self.settings = settings or get_settings()

    def is_logged_in(self, timeout: float = 15.0) -> bool:
        """Open the web player and positively confirm a signed-in session."""
        self.driver.get(self.settings.spotify_base_url)
        deadline = time.monotonic() + timeout
        ready_since: Optional[float] = None
        while time.monotonic() < deadline:
            state = self.driver.execute_script(SESSION_STATE_JS)
            if state == "in":
                return True
            if state == "out":
                return False
            if state == "ready":
                # The player is up and offers no Log in button. Give the
                # button a moment to appear, then let the session cookie decide.
                ready_since = ready_since or time.monotonic()
                if time.monotonic() - ready_since >= 2.0:
                    return self._has_session_cookie()
            else:
                ready_since = None
            time.sleep(0.2)
        # The page never settled: do not guess that the session works.
        return False

    def confirm_login(self) -> AuthResult:
        if self.is_logged_in():
            LOGGER.info("Spotify session confirmed")
            return AuthResult(success=True)
        return AuthResult(success=False, error="NOT_LOGGED_IN")

    def login(self, *, manual: bool = False) -> AuthResult:
        self.driver.get(self.settings.spotify_login_url)

        if manual or not self.settings.has_credentials:
            return self._await_manual_login()

        try:
            wait = WebDriverWait(self.driver, 20)
            username = wait.until(EC.presence_of_element_located((By.ID, "login-username")))
            password = wait.until(EC.presence_of_element_located((By.ID, "login-password")))
            submit = wait.until(EC.element_to_be_clickable((By.ID, "login-button")))
        except Exception:  # noqa: BLE001
            LOGGER.error("Login form not found. Spotify may have changed it; use --manual-login.")
            return AuthResult(success=False, error="LOGIN_FORM_NOT_FOUND")

        username.clear()
        username.send_keys(self.settings.spotify_username)
        password.clear()
        password.send_keys(self.settings.spotify_password.get_secret_value())
        submit.click()

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self._has_session_cookie():
            time.sleep(0.5)
        return self.confirm_login()

    def _has_session_cookie(self) -> bool:
        """Spotify sets the ``sp_dc`` cookie only for signed-in sessions."""
        try:
            return self.driver.get_cookie("sp_dc") is not None
        except Exception:  # noqa: BLE001
            return False

    def _await_manual_login(self) -> AuthResult:
        timeout = self.settings.manual_login_timeout_seconds
        LOGGER.info("Log in to Spotify in the browser window (waiting up to %s seconds)", timeout)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._has_session_cookie():
                return self.confirm_login()
            time.sleep(1)
        return AuthResult(success=False, error="MANUAL_LOGIN_TIMEOUT")


__all__ = ["SpotifyWebAuthenticator", "AuthResult"]
