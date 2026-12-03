"""Browser-in-browser capture sessions.

Spins up Xvfb + Chrome + x11vnc + websockify so the user can log into a
newspaper inside an embedded noVNC viewer. The Chrome user-data-dir is
persistent per account, so the renewal flow can later launch headless with
the same profile (cookies, localStorage, DataDome trust) that the user
established interactively.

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
import fcntl
import logging
import os
import secrets
import shutil
import signal
import subprocess
import threading
import time
from typing import Optional

from paths import DATA_DIR

logger = logging.getLogger(__name__)

PROFILES_DIR = os.path.join(DATA_DIR, 'profiles')
os.makedirs(PROFILES_DIR, exist_ok=True)

# Display range and matching VNC/WS port range. One concurrent session for now;
# expanding to N requires walking the range and skipping busy ones.
DISPLAY_NUM = 100
VNC_PORT = 5900 + DISPLAY_NUM   # 6000
WS_PORT = 6100                  # what the user's browser connects to


def _find_chrome_binary() -> str:
    override = os.environ.get('CHROME_BINARY')
    if override and os.path.isfile(override):
        return override
    for path in ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable',
                 '/opt/google/chrome/google-chrome',
                 '/usr/bin/chromium', '/usr/bin/chromium-browser']:
        if os.path.isfile(path):
            return path
    found = shutil.which('chromium') or shutil.which('google-chrome') or shutil.which('chrome')
    if found:
        return found
    raise FileNotFoundError("No Chrome/Chromium binary found")


def chrome_sandbox_args() -> list:
    """Chrome's own sandbox needs Linux namespaces, which Docker blocks by
    default for a normal user (and which root can't use either). Then the
    container is the wall instead: CHROME_NO_SANDBOX=1 (set in the image)
    turns Chrome's sandbox off."""
    off = os.environ.get('CHROME_NO_SANDBOX', '').lower() in ('1', 'true')
    return ['--no-sandbox'] if off or os.geteuid() == 0 else []


def profile_dir_for(account_id: int) -> str:
    path = os.path.join(PROFILES_DIR, str(account_id))
    os.makedirs(path, exist_ok=True)
    return path


def lock_profile(account_id: int, wait: float = 0):
    """Take the account's profile lock, so a login, a renewal and a
    keep-alive visit never use the same profile at once. Returns the
    open lock file (pass it to unlock_profile). Raises BlockingIOError
    if the profile is still busy after `wait` seconds."""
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


def profile_exists(account_id: int) -> bool:
    """Profile is "real" once Chrome has written its Default subdir."""
    return os.path.isdir(os.path.join(profile_dir_for(account_id), 'Default'))


def materialize_runtime_profile(account_id: int) -> str:
    """Copy the golden profile to a fresh temp dir for one renewal run.

    Reusing the golden --user-data-dir directly across runs leaks window-state,
    Sessions/, and lock-file weirdness that intermittently lands Chrome in an
    unrenderable viewport. Always launch from a copy; discard after.
    Returns the temp path; caller is responsible for deleting it via
    discard_runtime_profile().
    """
    import tempfile
    src = profile_dir_for(account_id)
    if not os.path.isdir(os.path.join(src, 'Default')):
        return src  # nothing captured; let caller fall through
    dst = tempfile.mkdtemp(prefix=f'patronpass-runtime-{account_id}-', dir=PROFILES_DIR)

    # Skip Chrome's runtime-only artifacts: Unix sockets (Singleton*), lock
    # files, and crashed-session leftovers. Sockets in particular fail
    # copytree with ENXIO since they aren't regular files.
    skip_names = {
        'SingletonSocket', 'SingletonLock', 'SingletonCookie',
        'lockfile', 'parent.lock', 'Crashpad',
        'Sessions', 'Last Session', 'Last Tabs',
        'Current Session', 'Current Tabs',
    }

    def _ignore(_dir, names):
        return [n for n in names if n in skip_names]

    shutil.copytree(src, dst, dirs_exist_ok=True, ignore_dangling_symlinks=True,
                    ignore=_ignore)
    return dst


def discard_runtime_profile(path: str) -> None:
    """Remove a temp profile created by materialize_runtime_profile."""
    if not path:
        return
    if not os.path.basename(path).startswith('patronpass-runtime-'):
        # Don't accidentally delete the golden profile if caller passed it
        return
    shutil.rmtree(path, ignore_errors=True)


def sanitize_profile_for_launch(account_id: int) -> None:
    """Suppress Chrome's session-restore prompt before relaunching a profile.

    Chrome stores 'exit_type' in Preferences and a Sessions/ directory with
    last-session state. On relaunch with --user-data-dir, that triggers a
    'restore tabs?' UI that occludes the page and breaks selenium's first
    send_keys with 'element not interactable'. Force a clean state.

    Also clears Chrome's own "profile in use" lock left by a Chrome that
    didn't close cleanly (e.g. the container restarted mid-run). That
    lock names the old container, so Chrome would see "in use on another
    computer" and quit at once. Safe: callers hold our profile lock, so
    no other Chrome of ours is using this profile.
    The caller must hold lock_profile(account_id)."""
    import json
    profile = profile_dir_for(account_id)
    for name in ('SingletonLock', 'SingletonSocket', 'SingletonCookie'):
        try:
            os.unlink(os.path.join(profile, name))  # symlinks
        except OSError:
            pass
    default = os.path.join(profile, 'Default')
    if not os.path.isdir(default):
        return

    prefs_path = os.path.join(default, 'Preferences')
    if os.path.isfile(prefs_path):
        try:
            with open(prefs_path, 'r') as f:
                prefs = json.load(f)
            prefs.setdefault('profile', {})
            prefs['profile']['exit_type'] = 'Normal'
            prefs['profile']['exited_cleanly'] = True
            with open(prefs_path, 'w') as f:
                json.dump(prefs, f)
        except (json.JSONDecodeError, OSError):
            # Worst case Chrome will rewrite this on next clean exit; not fatal
            pass

    # Drop saved tab/session state so Chrome doesn't try to restore them
    for path in [os.path.join(default, 'Sessions'),
                 os.path.join(default, 'Current Session'),
                 os.path.join(default, 'Current Tabs'),
                 os.path.join(default, 'Last Session'),
                 os.path.join(default, 'Last Tabs')]:
        try:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass


class CaptureSession:
    def __init__(self, account_id: int, start_url: str,
                 size: Optional[tuple] = None):
        self.account_id = account_id
        self.start_url = start_url
        # The hidden screen's size, and Chrome's window with it. A phone
        # asks for a tall, narrow one (see capture_view.html).
        self.size = size or (1366, 768)
        self.token = secrets.token_urlsafe(16)
        self.display = DISPLAY_NUM
        self.vnc_port = VNC_PORT
        self.ws_port = WS_PORT
        self.profile_dir = profile_dir_for(account_id)
        self.xvfb: Optional[subprocess.Popen] = None
        self.chrome: Optional[subprocess.Popen] = None
        self.vnc: Optional[subprocess.Popen] = None
        self.ws: Optional[subprocess.Popen] = None
        self.state = 'pending'
        self.created_at = time.time()
        # When the page showing this session last said it was there; see
        # CaptureSessionManager._reap.
        self.last_seen = time.time()
        self.lock = None

    def start(self):
        try:
            self.lock = lock_profile(self.account_id, wait=5)
        except BlockingIOError:
            raise RuntimeError("A renewal is using this account's browser "
                               "right now. Try again in a minute.")
        env = os.environ.copy()
        env['DISPLAY'] = f':{self.display}'

        self.xvfb = subprocess.Popen(
            ['Xvfb', f':{self.display}', '-screen', '0',
             f'{self.size[0]}x{self.size[1]}x24', '-ac'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.7)

        chrome_bin = _find_chrome_binary()
        # Minimal flags: Chrome should look like a real user's Chrome to DataDome.
        # Notably we do NOT force --user-agent (a Windows UA on Linux Chrome is a
        # detectable consistency mismatch) and we do NOT pass
        # --disable-blink-features=AutomationControlled (its presence is itself
        # a bot signal; without selenium/chromedriver navigator.webdriver is
        # already false). See chrome_sandbox_args for --no-sandbox.
        chrome_args = [
            chrome_bin,
            f'--user-data-dir={self.profile_dir}',
            '--disable-dev-shm-usage',
            '--no-default-browser-check',
            '--no-first-run',
            # Fill the screen: there's no window manager to do it.
            '--window-position=0,0',
            f'--window-size={self.size[0]},{self.size[1]}',
            self.start_url,
        ]
        chrome_args[2:2] = chrome_sandbox_args()
        sanitize_profile_for_launch(self.account_id)
        self.chrome = subprocess.Popen(
            chrome_args, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
        if self.chrome.poll() is not None:
            self.stop()
            raise RuntimeError("Chrome quit as soon as it started. Try "
                               "again; if it keeps happening, check the "
                               "app's log.")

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
        # Close Chrome cleanly so the profile gets flushed to disk.
        if self.chrome and self.chrome.poll() is None:
            self.chrome.terminate()
            try:
                self.chrome.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.chrome.kill()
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
    """Kill leftover Xvfb/x11vnc/websockify/chromium from a prior worker
    that died without stopping its sessions (e.g., gunicorn --reload, OOM,
    SIGKILL). Called at boot — never let a previous incarnation strand
    subprocesses on our managed display/ports."""
    patterns = [
        f'Xvfb.*:{DISPLAY_NUM}',
        f'x11vnc.*:{DISPLAY_NUM}',
        f'websockify.*:{WS_PORT}',
        f'chromium.*--user-data-dir={PROFILES_DIR}',
        f'chrome.*--user-data-dir={PROFILES_DIR}',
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
                threading.Thread(target=inst._reap, daemon=True,
                                 name='capture-reaper').start()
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

    def start(self, account_id: int, start_url: str,
              size: Optional[tuple] = None) -> CaptureSession:
        with self._lock:
            for token, s in list(self.sessions.items()):
                if s.state == 'active':
                    s.stop()
                    del self.sessions[token]
            session = CaptureSession(account_id, start_url, size)
        session.start()
        self.sessions[session.token] = session
        return session

    # A session nobody is looking at any more (the page was closed
    # without Save or Cancel) is closed after this long, so it doesn't
    # hold the account's browser, and its renewals, forever. Long enough
    # for a trip to a password manager or an email app.
    ABANDONED_AFTER = 15 * 60

    def touch(self, token: str) -> bool:
        """The page showing this session is still there."""
        session = self.sessions.get(token)
        if session is None:
            return False
        session.last_seen = time.time()
        return True

    def _reap(self) -> None:
        while True:
            time.sleep(30)
            try:
                now = time.time()
                for token, s in list(self.sessions.items()):
                    if now - s.last_seen > self.ABANDONED_AFTER:
                        logger.info("capture_session: closing the login "
                                    "browser for account %s (page gone for "
                                    "%d min)", s.account_id,
                                    (now - s.last_seen) // 60)
                        self.finish(token)
            except Exception as e:  # noqa: BLE001 — keep the reaper alive
                logger.warning("capture_session: reaper error: %s", e)

    def active_for(self, account_id: int) -> Optional[CaptureSession]:
        """The running session for this account, if there is one (so a
        page that was reloaded can pick it up again)."""
        for s in list(self.sessions.values()):
            if s.account_id == account_id and s.state == 'active' \
                    and s.chrome and s.chrome.poll() is None:
                return s
        return None

    def finish(self, token: str) -> Optional[CaptureSession]:
        with self._lock:
            session = self.sessions.pop(token, None)
        if session:
            session.stop()
        return session

    def get(self, token: str) -> Optional[CaptureSession]:
        return self.sessions.get(token)
