"""Camoufox (a Firefox build that hides automation from bot checks) with
an account's saved profile.

Each account has its own profile folder, used in place, so whatever the
paper refreshes during a visit (login cookies, bot-check trust) is kept
for next time. Each account also keeps one fixed browser "identity"
(screen, fonts, hardware the browser reports), made on first use and
saved next to the profile: a login that suddenly comes from a different
device is a classic reason for a paper to log someone out.

A lock file per profile keeps a renewal, a keep-alive visit and an
in-dashboard login from ever using the same profile at once.

The browser runs with a window on a hidden screen (Xvfb) by default,
because headless browsers are easier for bot checks to spot.
RENEW_HEADLESS=1 switches to headless (e.g. for local runs without Xvfb).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import time

from paths import DATA_DIR

logger = logging.getLogger(__name__)

PROFILES_DIR = os.path.join(DATA_DIR, "camoufox-profiles")
os.makedirs(PROFILES_DIR, exist_ok=True)

# Camoufox keeps the fingerprint in env vars starting with this. The
# rest of its env is a copy of ours (which may hold secrets) and is never
# written to disk.
_IDENTITY_PREFIX = "CAMOU_"


class Busy(Exception):
    """The profile is in use (a login or another run)."""


# ---------- profiles and locks ----------

def profile_dir_for(account_id: int) -> str:
    path = os.path.join(PROFILES_DIR, str(account_id))
    os.makedirs(path, exist_ok=True)
    return path


def profile_exists(account_id: int) -> bool:
    """True once the browser has saved cookies for this account."""
    return os.path.isfile(os.path.join(profile_dir_for(account_id),
                                       "cookies.sqlite"))


def lock_profile(account_id: int, wait: float = 0):
    """Take the account's profile lock. Returns the open lock file (pass
    it to unlock_profile). Raises BlockingIOError if still busy after
    `wait` seconds."""
    f = open(os.path.join(PROFILES_DIR, f"{account_id}.lock"), "w")
    deadline = time.time() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except BlockingIOError:
            if time.time() >= deadline:
                f.close()
                raise
            time.sleep(1)


def unlock_profile(f) -> None:
    if f is None:
        return
    try:
        fcntl.flock(f, fcntl.LOCK_UN)
    finally:
        f.close()


@contextlib.contextmanager
def profile_lock(account_id: int, wait: float = 0):
    """Hold the account's profile for the duration of the block."""
    try:
        f = lock_profile(account_id, wait)
    except BlockingIOError:
        raise Busy(f"profile {account_id} is in use")
    try:
        yield
    finally:
        unlock_profile(f)


# ---------- launching ----------

def _fresh_options(headless: bool, display: str | None) -> dict:
    """Camoufox's launch settings. It starts the browser briefly to see
    what graphics this machine has, so it needs the same screen (display)
    the real run will use."""
    # Linux, like the machine it really runs on: what the page can
    # measure (fonts, graphics) then agrees with what the browser says.
    from camoufox.utils import launch_options
    return launch_options(os="linux", locale="en-US", humanize=True,
                          headless=headless, virtual_display=display)


def _identity(account_id: int, headless: bool, display: str | None) -> dict:
    """This account's saved browser identity, made on first use."""
    path = os.path.join(profile_dir_for(account_id), "identity.json")
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        pass
    opts = _fresh_options(headless, display)
    ident = {
        "env": {k: v for k, v in opts["env"].items()
                if k.startswith(_IDENTITY_PREFIX)},
        "firefox_user_prefs": opts.get("firefox_user_prefs") or {},
    }
    with open(path, "w") as f:
        json.dump(ident, f)
    os.chmod(path, 0o600)
    return ident


def launch_options_for(account_id: int, *, headless: bool,
                       display: str | None = None) -> dict:
    """Playwright launch options: this account's profile and identity on
    top of fresh settings for the installed Camoufox (its path, fonts)."""
    from camoufox.utils import persistent_context_options
    ident = _identity(account_id, headless, display)
    opts = _fresh_options(headless, display)
    env = {k: v for k, v in opts["env"].items()
           if not k.startswith(_IDENTITY_PREFIX)}
    env.update(ident["env"])
    if display:
        env["DISPLAY"] = display
    opts.update(env=env, headless=headless,
                firefox_user_prefs=ident["firefox_user_prefs"],
                user_data_dir=profile_dir_for(account_id))
    return persistent_context_options(opts, no_viewport_default=True)


class Tab:
    """One page in the browser: what the renewal needs from it."""

    def __init__(self, context, page):
        self.context = context
        self.page = page

    def go(self, url: str) -> None:
        try:
            self.page.goto(url, wait_until="commit", timeout=60_000)
        except Exception as e:  # noqa: BLE001 — the page loop reads the result
            logger.info("navigation to %s: %s", url, e)

    def js(self, expression: str):
        """Run JavaScript in the page and return its (JSON) value."""
        return self.page.evaluate(expression)

    def type_into(self, selector: str, text: str) -> bool:
        """Click the first visible field matching selector and type text
        into it the way a person would. False if there's no such field."""
        fields = self.page.locator(selector).locator("visible=true")
        field = None
        for i in range(min(fields.count(), 10)):
            box = fields.nth(i).bounding_box()
            if box and box["width"] >= 8 and box["height"] >= 8:
                field = fields.nth(i)
                break
        if field is None:
            return False
        field.click()
        field.fill("")
        field.press_sequentially(text, delay=70)
        return True

    def click_button(self, pattern: str) -> str | None:
        """Click the first visible button whose label matches pattern
        (a case-insensitive regex). Returns the label, or None."""
        import re
        rx = re.compile(pattern, re.I)
        buttons = self.page.locator(
            "button, input[type=submit], [role=button]").locator(
            "visible=true")
        for i in range(min(buttons.count(), 30)):
            b = buttons.nth(i)
            try:
                label = (b.inner_text() or b.get_attribute("value")
                         or "").strip()
            except Exception:  # noqa: BLE001
                continue
            if rx.search(label):
                b.click()
                return label
        return None

    def press_enter(self) -> None:
        self.page.keyboard.press("Enter")

    def cookies(self) -> list[dict]:
        return self.context.cookies()


@contextlib.contextmanager
def open_browser(account_id: int, headless: bool | None = None):
    """Start Camoufox on the account's profile; yield a Tab.
    The caller must hold profile_lock(account_id)."""
    from camoufox.virtdisplay import VirtualDisplay
    from playwright.sync_api import sync_playwright

    if headless is None:
        headless = os.environ.get("RENEW_HEADLESS", "").lower() in ("1", "true")
    vd = None if headless else VirtualDisplay()
    try:
        opts = launch_options_for(account_id, headless=headless,
                                  display=vd.get() if vd else None)
        with sync_playwright() as pw:
            context = pw.firefox.launch_persistent_context(**opts)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                yield Tab(context, page)
            finally:
                # Closing the context writes the profile (cookies) to disk.
                context.close()
    finally:
        if vd:
            vd.kill()
