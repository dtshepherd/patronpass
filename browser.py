"""Real Chrome with an account's saved profile, driven over the DevTools
protocol (CDP).

The profile is used in place, not copied, so whatever the paper refreshes
during a visit (login cookies, bot-check trust) is kept for next time.
A lock file per profile keeps a renewal, a keep-alive visit and an
in-dashboard login from ever using the same profile at once.

Typing and clicking (for paper sign-in) go through Chrome's own input
events, so the page sees real key presses and mouse clicks, not a
script setting values.

Chrome runs with a window on a hidden screen (Xvfb) by default, because
headless Chrome is easier for bot checks to spot. RENEW_HEADLESS=1
switches to headless (e.g. for local runs without Xvfb).
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import random
import socket
import subprocess
import time

import httpx
import websocket

from capture_session import (_find_chrome_binary,  # noqa: F401
                             chrome_sandbox_args, lock_profile,
                             profile_dir_for, profile_exists,
                             sanitize_profile_for_launch, unlock_profile)

logger = logging.getLogger(__name__)


class Busy(Exception):
    """The profile is in use (a login or another run)."""


class CdpError(Exception):
    pass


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


class Tab:
    """One page in Chrome, over its DevTools websocket."""

    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=10)
        self._id = 0

    def call(self, method: str, params: dict | None = None,
             timeout: float = 15) -> dict:
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method,
                                 "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.ws.settimeout(max(0.1, deadline - time.time()))
            try:
                msg = json.loads(self.ws.recv())
            except websocket.WebSocketTimeoutException:
                break
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CdpError(msg["error"].get("message", "error"))
                return msg.get("result") or {}
        raise CdpError(f"{method}: no answer in {timeout}s")

    def go(self, url: str) -> None:
        self.call("Page.navigate", {"url": url})

    def js(self, expression: str):
        """Run JavaScript in the page and return its (JSON) value."""
        r = self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
            "awaitPromise": True})
        if r.get("exceptionDetails"):
            raise CdpError(r["exceptionDetails"].get("text", "script error"))
        return (r.get("result") or {}).get("value")

    # ---- typing and clicking, as a person would ----

    def _centre(self, find_js: str, arg) -> dict | None:
        """Run a finder script; it returns {x, y, ...} for an element
        (scrolled into view) or null."""
        return self.js(f"({find_js})({json.dumps(arg)})")

    def _click_at(self, x: float, y: float) -> None:
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", {
                "type": kind, "x": x, "y": y, "button": "left",
                "clickCount": 1})
            time.sleep(random.uniform(0.04, 0.12))

    def type_into(self, selector: str, text: str) -> bool:
        """Click the first usable field matching selector, clear it and
        type text key by key. False if there's no such field."""
        hit = self._centre(_FIND_FIELD_JS, selector)
        if not hit:
            return False
        self._click_at(hit["x"], hit["y"])
        self.js(_CLEAR_FOCUSED_JS)
        for ch in text:
            self.call("Input.dispatchKeyEvent", {"type": "keyDown",
                                                 "text": ch})
            self.call("Input.dispatchKeyEvent", {"type": "keyUp"})
            time.sleep(random.uniform(0.04, 0.12))
        return True

    def click_button(self, pattern: str) -> str | None:
        """Click the first visible button whose label matches pattern
        (a case-insensitive regex). Returns the label, or None."""
        hit = self._centre(_FIND_BUTTON_JS, pattern)
        if not hit:
            return None
        self._click_at(hit["x"], hit["y"])
        return hit["label"]

    def press_enter(self) -> None:
        key = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}
        self.call("Input.dispatchKeyEvent",
                  {"type": "keyDown", "text": "\r", **key})
        self.call("Input.dispatchKeyEvent", {"type": "keyUp", **key})

    def js_async(self, expression: str, timeout: float = 30):
        """Like js(), for an expression that gives a promise."""
        r = self.call("Runtime.evaluate", {
            "expression": expression, "awaitPromise": True,
            "returnByValue": True}, timeout=timeout)
        return (r.get("result") or {}).get("value")

    def frames(self, pattern: str) -> list["Tab"]:
        """Frames from other sites shown inside the page (a paper's
        sign-up window, say) whose address matches pattern, each as a
        Tab. The caller closes them."""
        import re
        port = getattr(self, "port", None)
        if not port:
            return []
        out = []
        try:
            targets = httpx.get(f"http://127.0.0.1:{port}/json",
                                timeout=3.0).json()
        except Exception:  # noqa: BLE001
            return []
        for t in targets:
            if t.get("type") == "iframe" and t.get("webSocketDebuggerUrl") \
                    and re.search(pattern, t.get("url") or ""):
                try:
                    out.append(Tab(t["webSocketDebuggerUrl"]))
                except Exception:  # noqa: BLE001 — frame went away
                    pass
        return out

    def cookies(self) -> list[dict]:
        return self.call("Network.getAllCookies").get("cookies") or []

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


# Finders for type_into / click_button. Only things a person could use:
# at least 8px, shown, and (for fields) not a hidden decoy, which the
# selectors in signin.py already leave out.
_FIND_FIELD_JS = r"""(sel) => {
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect();
    if (r.width < 8 || r.height < 8 ||
        getComputedStyle(e).visibility === 'hidden') continue;
    e.scrollIntoView({block: 'center'});
    const c = e.getBoundingClientRect();
    return {x: c.x + c.width / 2, y: c.y + c.height / 2};
  }
  return null;
}"""

_FIND_BUTTON_JS = r"""(pattern) => {
  const rx = new RegExp(pattern, 'i');
  for (const b of document.querySelectorAll(
      'button, input[type=submit], input[type=button], [role=button]')) {
    const r = b.getBoundingClientRect();
    const label = (b.innerText || b.value || '').trim();
    if (r.width < 8 || r.height < 8 || !rx.test(label)) continue;
    b.scrollIntoView({block: 'center'});
    const c = b.getBoundingClientRect();
    return {x: c.x + c.width / 2, y: c.y + c.height / 2, label};
  }
  return null;
}"""

# Select whatever is in the focused field, so typing replaces it.
_CLEAR_FOCUSED_JS = r"""(() => {
  const e = document.activeElement;
  if (e && e.select) e.select();
})()"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_display() -> int:
    # The in-dashboard login uses :100; renewals take the next free one.
    for n in range(110, 140):
        if not os.path.exists(f"/tmp/.X{n}-lock"):
            return n
    raise RuntimeError("no free X display")


def _page_ws(port: int, timeout: float = 20) -> str | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            for t in httpx.get(f"http://127.0.0.1:{port}/json",
                               timeout=1.0).json():
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.4)
    return None


def _stop(proc: subprocess.Popen | None, wait: float) -> None:
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            proc.kill()


@contextlib.contextmanager
def open_browser(account_id: int, headless: bool | None = None):
    """Start Chrome on the account's profile; yield its first Tab.
    The caller must hold profile_lock(account_id)."""
    if headless is None:
        headless = os.environ.get("RENEW_HEADLESS", "").lower() in ("1", "true")
    sanitize_profile_for_launch(account_id)
    env = os.environ.copy()
    xvfb = None
    if not headless:
        display = _free_display()
        xvfb = subprocess.Popen(
            ["Xvfb", f":{display}", "-screen", "0", "1366x900x24",
             "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        env["DISPLAY"] = f":{display}"
        time.sleep(0.7)

    port = _free_port()
    args = [
        _find_chrome_binary(),
        f"--user-data-dir={profile_dir_for(account_id)}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1366,900",
        "about:blank",
    ]
    if headless:
        args.insert(1, "--headless=new")
    args[1:1] = chrome_sandbox_args()
    proc = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    tab = None
    try:
        ws = _page_ws(port)
        if not ws:
            raise CdpError("Chrome didn't start")
        tab = Tab(ws)
        tab.port = port   # for frames(): windows from other sites
        tab.call("Page.enable")
        yield tab
    finally:
        if tab:
            tab.close()
        # Give Chrome time to write the profile (cookies) to disk.
        _stop(proc, 15)
        _stop(xvfb, 3)
