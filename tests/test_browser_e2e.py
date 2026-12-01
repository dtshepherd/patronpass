"""Whole renewals in real Chrome against a made-up library and paper served
from this machine. The "library" is localhost and the "paper" is
127.0.0.1, so the page reader can tell them apart.

The paper wants a login before it shows the redeem button, in two steps
like NYT and WSJ (email page, then password page), so these tests also
cover signing in with the account's saved paper login. Like NYT, its
email page carries a hidden password box for password managers, and
like WSJ it offers to create a passkey after the password ("Not now").
Skipped when Chrome isn't installed."""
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
    login_url="http://127.0.0.1/paper-login", home_url="http://127.0.0.1/",
    renewed=Signals(texts=("redemption successful",)),
    still_active=Signals(texts=("already have a subscription",)),
    login_needed=Signals(texts=("log in or create an account",),
                         urls=(r"/paper-login",)),
)

LIB_LOGIN = b"""<html><body><form method=post action=/login>
<input name=user type=text><input name=pass type=password>
<button type=submit>Log in</button></form>%s</body></html>"""
EMAIL = b"""<html><body><h1>Log in or create an account</h1>
<form method=post action=/paper-login/email>
<input name=email type=email><button type=submit>Continue</button>
<input name=decoy type=password tabindex=-1 aria-hidden=true
 style="height:2px">
<button type=button>Continue with Google</button></form></body></html>"""
PASSWORD = b"""<html><body><h1>Log in or create an account</h1>%s
<form method=post action=/paper-login/password>
<input name=password type=password><button type=submit>Log in</button>
</form></body></html>"""
PASSKEY = b"""<html><body><h1>Sign in faster on this device</h1>
<form method=post action=/paper-login/passkey>
<button type=button>Create Passkey</button>
<button type=submit>Not now</button></form></body></html>"""
CODE = b"""<html><body><h1>Check your inbox</h1>
<p>Enter the code we sent to your email.</p>
<input name=code type=text></body></html>"""
# Like NYT: the code box is filled by the page a moment after loading,
# and pressing Redeem while it's empty fails.
REDEEM = b"""<html><body><p>Enter your code</p>
<form onsubmit="event.preventDefault(); location.href =
  this.code.value ? '/done' : '/missing'">
<input name=code type=text><button type=submit>Redeem</button></form>
<script>setTimeout(() => document.forms[0].code.value = 'abc123', 2500)
</script></body></html>"""
DONE = (b"<html><body><h1>Redemption successful!</h1>"
        b"<p>Your pass will expire on December 4, 2026.</p></body></html>")


def _server(paper_wants_code=False):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, code=200, location=None, cookie=None):
            self.send_response(code)
            if location:
                self.send_header("Location", location)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        def _paper(self, path):
            port = self.server.server_address[1]
            return f"http://127.0.0.1:{port}{path}"

        def do_GET(self):
            signed_in = "paper=yes" in (self.headers.get("Cookie") or "")
            if self.path.startswith("/login"):
                return self._send(LIB_LOGIN % b"")
            if self.path.startswith("/paper-login"):
                return self._send(EMAIL)
            if self.path.startswith("/redeem"):
                if not signed_in:
                    return self._send(b"", 302, self._paper("/paper-login"))
                return self._send(REDEEM)
            if self.path.startswith("/missing"):
                return self._send(b"<html><body>Access code is missing."
                                  b"</body></html>")
            if self.path.startswith("/done"):
                return self._send(DONE)
            if self.path == "/":
                return self._send(b"<html><body>Home</body></html>")
            self._send(b"not found", 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(n).decode())
            if self.path == "/login":
                if form.get("user") == ["123"] and form.get("pass") == ["4567"]:
                    return self._send(b"", 302, self._paper("/redeem"))
                return self._send(LIB_LOGIN % b"<p>Wrong card or PIN</p>")
            if self.path == "/paper-login/email":
                return self._send(PASSWORD % b"")
            if self.path == "/paper-login/password":
                if form.get("password") != ["s3cret"]:
                    return self._send(
                        PASSWORD % b"<p>Incorrect password.</p>")
                if paper_wants_code:
                    return self._send(CODE)
                # Like WSJ: offers a passkey before letting you in.
                return self._send(PASSKEY)
            if self.path == "/paper-login/passkey":
                return self._send(b"", 302, self._paper("/"),
                                  cookie="paper=yes; Path=/")
            self._send(b"not found", 404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def make_site(tmp_path, monkeypatch):
    import capture_session
    monkeypatch.setattr(capture_session, "PROFILES_DIR", str(tmp_path))
    monkeypatch.setenv("RENEW_HEADLESS", "1")
    servers = []

    def make(**kw):
        srv = _server(**kw)
        servers.append(srv)
        return f"http://localhost:{srv.server_address[1]}/login?url=x"

    yield make
    for srv in servers:
        srv.shutdown()


def _renew(url, pin="4567", password="s3cret", account_id=1):
    return renew(paper=FAKE, library_url=url, library_user="123",
                 library_pass=pin, account_id=account_id,
                 paper_email="me@example.com", paper_password=password,
                 timeout=60)


def test_signs_in_then_renews(make_site):
    r = _renew(make_site())
    assert r.state == State.RENEWED, r.message
    assert r.expiration and r.expiration.strftime("%Y-%m-%d") == "2026-12-04"


def test_wrong_pin(make_site):
    r = _renew(make_site(), pin="0000")
    assert r.state == State.LIBRARY_AUTH_FAILED, r.message


def test_wrong_paper_password(make_site):
    r = _renew(make_site(), password="nope")
    assert r.state == State.PAPER_LOGIN_FAILED, r.message


def test_paper_sends_a_code(make_site):
    r = _renew(make_site(paper_wants_code=True))
    assert r.state == State.CODE_NEEDED, r.message


def test_no_login_and_no_saved_password(make_site):
    r = renew(paper=FAKE, library_url=make_site(), library_user="123",
              library_pass="4567", account_id=2, timeout=30)
    assert r.state == State.NO_SESSION, r.message

