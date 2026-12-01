"""Browser-in-browser login sessions.

Starts Xvfb + Camoufox + x11vnc + websockify so the person can log in to
a newspaper inside an embedded noVNC viewer. Camoufox uses the account's
saved profile and identity (browser.py), the same ones renewals use, so
whatever the person does here (log in, type an emailed code, pass a bot
check) carries over to renewals.

Subprocess lifecycle is defended on three layers because any of them can
fail silently:
  1. A boot sweep kills leftovers from a previous worker on our managed
     ports/display *before* we start anything (so gunicorn --reload doesn't
     accumulate orphans).
  2. atexit stops all active sessions on graceful shutdown.
  3. SIGTERM/SIGINT handlers stop sessions on signaled shutdown (atexit
     doesn't always fire under signals, especially in gunicorn).
"""

import atexit
import logging
import os
import secrets
import signal
import subprocess
import threading
import time
from typing import Optional

from browser import (PROFILES_DIR, launch_options_for, lock_profile,
                     unlock_profile)

logger = logging.getLogger(__name__)

# Display range and matching VNC/WS port range. One concurrent session for now;
# expanding to N requires walking the range and skipping busy ones.
DISPLAY_NUM = 100
VNC_PORT = 5900 + DISPLAY_NUM   # 6000
WS_PORT = 6100                  # what the user's browser connects to


class CaptureSession:
    def __init__(self, account_id: int, start_url: str):
        self.account_id = account_id
        self.start_url = start_url
        self.token = secrets.token_urlsafe(16)
        self.display = DISPLAY_NUM
        self.vnc_port = VNC_PORT
        self.ws_port = WS_PORT
        self.xvfb: Optional[subprocess.Popen] = None
        self.vnc: Optional[subprocess.Popen] = None
        self.ws: Optional[subprocess.Popen] = None
        self.browser_thread: Optional[threading.Thread] = None
        self._stop_browser = threading.Event()
        self._browser_ready = threading.Event()
        self._browser_error: Optional[str] = None
        self.state = 'pending'
        self.created_at = time.time()
        self.lock = None

    def _run_browser(self):
        """Runs in its own thread: Playwright objects must stay in the
        thread that made them. Holds the browser open until stop()."""
        from playwright.sync_api import sync_playwright
        try:
            opts = launch_options_for(self.account_id, headless=False,
                                      display=f':{self.display}')
            with sync_playwright() as pw:
                context = pw.firefox.launch_persistent_context(**opts)
                try:
                    page = (context.pages[0] if context.pages
                            else context.new_page())
                    try:
                        page.goto(self.start_url, wait_until='commit',
                                  timeout=60_000)
                    except Exception as e:  # noqa: BLE001 — person can retry
                        logger.info("capture: opening %s: %s",
                                    self.start_url, e)
                    self._browser_ready.set()
                    self._stop_browser.wait()
                finally:
                    # Closing the context writes the profile to disk.
                    context.close()
        except Exception as e:  # noqa: BLE001
            logger.exception("capture: browser failed")
            self._browser_error = str(e)
            self._browser_ready.set()

    def start(self):
        try:
            self.lock = lock_profile(self.account_id, wait=5)
        except BlockingIOError:
            raise RuntimeError("A renewal is using this account's browser "
                               "right now. Try again in a minute.")
        try:
            self._start()
        except Exception:
            self.stop()
            raise

    def _start(self):
        self.xvfb = subprocess.Popen(
            ['Xvfb', f':{self.display}', '-screen', '0', '1366x768x24', '-ac'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.7)

        self.browser_thread = threading.Thread(
            target=self._run_browser, name=f'capture-{self.account_id}',
            daemon=True)
        self.browser_thread.start()
        if not self._browser_ready.wait(timeout=60):
            raise RuntimeError("The browser didn't start in time.")
        if self._browser_error:
            raise RuntimeError(f"The browser didn't start: "
                               f"{self._browser_error}")

        self.vnc = subprocess.Popen([
            'x11vnc', '-display', f':{self.display}',
            '-rfbport', str(self.vnc_port),
            '-nopw', '-forever', '-shared',
            '-quiet', '-noxdamage',
            '-bg', '-o', '/tmp/x11vnc.log',
        ])
        # x11vnc with -bg daemonizes; give it a moment to bind
        time.sleep(0.6)

        # websockify lives in the venv. Bind to 0.0.0.0 so the user's browser
        # can reach it; it's idempotent if a previous session leaked one on
        # the same port — but we track and stop ours explicitly.
        venv_bin = os.path.join(os.path.dirname(__file__), '.venv', 'bin', 'websockify')
        ws_cmd = venv_bin if os.path.isfile(venv_bin) else 'websockify'
        self.ws = subprocess.Popen([
            ws_cmd, f'0.0.0.0:{self.ws_port}', f'localhost:{self.vnc_port}',
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.4)

        self.state = 'active'

    def stop(self):
        # Close the browser cleanly so the profile gets written to disk.
        self._stop_browser.set()
        if self.browser_thread and self.browser_thread.is_alive():
            self.browser_thread.join(timeout=20)
        for proc_name in ('ws', 'vnc'):
            proc = getattr(self, proc_name)
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        # x11vnc with -bg detaches; track-by-pid is fragile, so fall back to pkill
        subprocess.run(['pkill', '-f', f'x11vnc.*:{self.display}'],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if self.xvfb and self.xvfb.poll() is None:
            self.xvfb.terminate()
            try:
                self.xvfb.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.xvfb.kill()
        unlock_profile(self.lock)
        self.lock = None
        self.state = 'stopped'


def sweep_orphans() -> None:
    """Kill leftover Xvfb/x11vnc/websockify/browsers from a prior worker
    that died without stopping its sessions (e.g., gunicorn --reload, OOM,
    SIGKILL). Called at boot — never let a previous incarnation strand
    subprocesses on our managed display/ports."""
    patterns = [
        f'Xvfb.*:{DISPLAY_NUM}',
        f'x11vnc.*:{DISPLAY_NUM}',
        f'websockify.*:{WS_PORT}',
        f'camoufox.*{PROFILES_DIR}',
    ]
    killed_any = False
    for pat in patterns:
        # Don't fail loud if pkill is missing or finds nothing.
        result = subprocess.run(['pkill', '-f', pat],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            killed_any = True
    if killed_any:
        logger.info("capture_session: swept orphan subprocesses on boot")


class CaptureSessionManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst.sessions = {}
                cls._instance = inst
                inst._install_shutdown_hooks()
                # Boot sweep — runs once per worker. Cheap if there's nothing
                # to kill; critical when --reload recycled us mid-capture.
                sweep_orphans()
        return cls._instance

    def _install_shutdown_hooks(self) -> None:
        """Register atexit + SIGTERM handlers so sessions die with us.

        atexit fires on normal interpreter exit. Signals don't always run
        atexit (gunicorn sends SIGTERM and the worker may not unwind cleanly),
        so we also install signal handlers that stop sessions and chain to
        the prior handler. Idempotent — if hooks were already installed by
        a prior singleton, we no-op."""
        if getattr(self, '_hooks_installed', False):
            return
        atexit.register(self.stop_all)
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                prev = signal.getsignal(sig)
            except (ValueError, OSError):
                continue  # not running in main thread; gunicorn handles it

            def _handler(signum, frame, _prev=prev):
                try:
                    self.stop_all()
                finally:
                    if callable(_prev) and _prev not in (signal.SIG_DFL, signal.SIG_IGN):
                        _prev(signum, frame)
                    elif _prev == signal.SIG_DFL:
                        # Re-raise the default action (terminate).
                        signal.signal(signum, signal.SIG_DFL)
                        os.kill(os.getpid(), signum)
            try:
                signal.signal(sig, _handler)
            except (ValueError, OSError):
                pass  # not in main thread
        self._hooks_installed = True

    def stop_all(self) -> None:
        """Stop every tracked session. Safe to call multiple times."""
        with self._lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for s in sessions:
            try:
                s.stop()
            except Exception as e:  # noqa: BLE001 — best-effort shutdown
                logger.warning("capture_session: stop_all failed for %s: %s",
                               s.token, e)

    def start(self, account_id: int, start_url: str) -> CaptureSession:
        with self._lock:
            for token, s in list(self.sessions.items()):
                if s.state == 'active':
                    s.stop()
                    del self.sessions[token]
            session = CaptureSession(account_id, start_url)
        session.start()
        self.sessions[session.token] = session
        return session

    def finish(self, token: str) -> Optional[CaptureSession]:
        with self._lock:
            session = self.sessions.pop(token, None)
        if session:
            session.stop()
        return session

    def get(self, token: str) -> Optional[CaptureSession]:
        return self.sessions.get(token)
