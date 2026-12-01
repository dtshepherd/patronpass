"""A whole renewal in real Chrome against a made-up library and paper
served from this machine: library sign-in → redeem button → success page.
The "library" is localhost and the "paper" is 127.0.0.1, so the page
reader can tell them apart. Skipped when Chrome isn't installed."""
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest

from papers import Paper, Signals
from renewer import State, renew

CHROME = shutil.which("google-chrome") or shutil.which("chromium")
pytestmark = pytest.mark.skipif(not CHROME, reason="needs Chrome")

FAKE = Paper(
    id="fake", name="The Fake Times", short="FAKE",
    host=r"^127\.0\.0\.1$",
    login_url="http://127.0.0.1/login", home_url="http://127.0.0.1/",
    renewed=Signals(texts=("redemption successful",)),
    still_active=Signals(texts=("already have a subscription",)),
    login_needed=Signals(urls=(r"/paper-login",)),
)

LOGIN = b"""<html><body><form method=post action=/login>
<input name=user type=text><input name=pass type=password>
<button type=submit>Log in</button></form>%s</body></html>"""
REDEEM = b"""<html><body><p>Enter your code</p>
<button onclick="location.href='/done'">Redeem</button></body></html>"""
DONE = (b"<html><body><h1>Redemption successful!</h1>"
        b"<p>Your pass will expire on December 4, 2026.</p></body></html>")


def _server():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, code=200, location=None):
            self.send_response(code)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith("/login"):
                return self._send(LOGIN % b"")
            if self.path.startswith("/redeem"):
                return self._send(REDEEM)
            if self.path.startswith("/done"):
                return self._send(DONE)
            self._send(b"not found", 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(n).decode())
            if form.get("user") == ["123"] and form.get("pass") == ["4567"]:
                port = self.server.server_address[1]
                return self._send(b"", 302,
                                  f"http://127.0.0.1:{port}/redeem")
            self._send(LOGIN % b"<p>Wrong card or PIN</p>")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def site(tmp_path, monkeypatch):
    import capture_session
    monkeypatch.setattr(capture_session, "PROFILES_DIR", str(tmp_path))
    monkeypatch.setenv("RENEW_HEADLESS", "1")
    (tmp_path / "1" / "Default").mkdir(parents=True)  # a "saved login"
    srv = _server()
    yield f"http://localhost:{srv.server_address[1]}/login?url=x"
    srv.shutdown()


def test_full_renewal(site):
    r = renew(paper=FAKE, library_url=site, library_user="123",
              library_pass="4567", account_id=1, timeout=40)
    assert r.state == State.RENEWED, r.message
    assert r.expiration and r.expiration.strftime("%Y-%m-%d") == "2026-12-04"


def test_wrong_pin(site):
    r = renew(paper=FAKE, library_url=site, library_user="123",
              library_pass="0000", account_id=1, timeout=40)
    assert r.state == State.LIBRARY_AUTH_FAILED, r.message
