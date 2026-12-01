"""Real Chrome with an account's saved profile, driven over the DevTools
protocol (CDP).

The profile is used in place, not copied, so whatever the paper refreshes
during a visit (login cookies, bot-check trust) is kept for next time.
A lock file per profile keeps a renewal, a keep-alive visit and an
in-dashboard login from ever using the same profile at once.

Chrome runs with a window on a hidden screen (Xvfb) by default, because
headless Chrome is easier for bot checks to spot. RENEW_HEADLESS=1
switches to headless (e.g. for local runs without Xvfb).
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import subprocess
import time

import httpx
import websocket

from capture_session import (_find_chrome_binary, lock_profile,
                             profile_dir_for, sanitize_profile_for_launch,
                             unlock_profile)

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

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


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
def chrome(account_id: int, headless: bool | None = None):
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
    if os.geteuid() == 0:
        args.insert(1, "--no-sandbox")
    proc = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    tab = None
    try:
        ws = _page_ws(port)
        if not ws:
            raise CdpError("Chrome didn't start")
        tab = Tab(ws)
        tab.call("Page.enable")
        yield tab
    finally:
        if tab:
            tab.close()
        # Give Chrome time to write the profile (cookies) to disk.
        _stop(proc, 15)
        _stop(xvfb, 3)
