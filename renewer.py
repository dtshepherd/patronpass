"""Renew a redeem-code newspaper pass with real Chrome.

One renewal, for any paper in papers.py:
  1. Open the library's link for the paper in Chrome, using the account's
     saved profile (so the person is already logged in to the paper).
  2. If the library asks for the card, fill in card and PIN and submit.
  3. On the paper's pages, read what they say: renewed, still active, or
     "log in". Click a redeem button if one is waiting.
  4. Optionally double-check with the paper (NYT: account data gives the
     real end date of the pass).

Page reading is a pure function (classify) so it can be tested with
made-up pages.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
from urllib.parse import urlparse

import httpx

from cookie_jar import extract_cookies
from papers import Paper

logger = logging.getLogger(__name__)


DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
)


class State(str, Enum):
    RENEWED = "renewed"            # a new pass was added
    ACTIVE = "active"              # a pass is still running; nothing to do
    NO_SESSION = "no_session"      # nobody has logged in to the paper yet
    SESSION_EXPIRED = "session_expired"
    LIBRARY_AUTH_FAILED = "library_auth_failed"
    BUSY = "busy"                  # profile in use (login or other run)
    BROWSER_ERROR = "browser_error"
    UNEXPECTED = "unexpected"


@dataclass
class RenewalResult:
    state: State
    message: str
    expiration: Optional[datetime] = None
    final_url: Optional[str] = None
    duration_ms: int = 0

    @property
    def success(self) -> bool:
        return self.state in (State.RENEWED, State.ACTIVE)


# ---------- reading a page ----------

# Runs in the page: what the renewal needs to know about it.
SNAPSHOT_JS = r"""(() => {
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  const buttons = [...document.querySelectorAll(
      'button, input[type=submit], input[type=button], a[role=button]')]
    .filter(vis).map((b) => (b.innerText || b.value || '').trim())
    .filter(Boolean).slice(0, 25);
  return {
    url: location.href,
    title: document.title,
    text: (document.body ? document.body.innerText : '')
      .replace(/\s+/g, ' ').slice(0, 20000),
    buttons,
    password: [...document.querySelectorAll('input[type=password]')]
      .some(vis),
    filled: !!window.__npp_filled,
    clicked: !!window.__npp_clicked,
  };
})()"""

# Fills a library sign-in form: card in the first visible text field of
# the form with the password field, PIN in the password field.
FILL_JS = r"""(([user, pass]) => {
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  const pw = [...document.querySelectorAll('input[type=password]')]
    .find(vis);
  if (!pw) return false;
  const scope = pw.form || document;
  const card = [...scope.querySelectorAll('input')].find((i) => vis(i) &&
    i !== pw && /^(text|email|tel|number)$/.test(i.type));
  const set = (el, v) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
      .set.call(el, v);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };
  if (card) set(card, user);
  set(pw, pass);
  window.__npp_filled = true;
  const btn = pw.form && pw.form.querySelector(
    'button[type=submit], input[type=submit], button:not([type])');
  if (btn) btn.click();
  else if (pw.form) pw.form.requestSubmit ? pw.form.requestSubmit()
    : pw.form.submit();
  return true;
})(%s)"""

# Clicks the first visible button whose label matches the paper's pattern.
CLICK_JS = r"""((pattern) => {
  const rx = new RegExp(pattern, 'i');
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  for (const b of document.querySelectorAll(
      'button, input[type=submit], input[type=button], a[role=button]')) {
    const label = (b.innerText || b.value || '').trim();
    if (vis(b) && rx.test(label)) {
      window.__npp_clicked = true;
      b.click();
      return label;
    }
  }
  return null;
})(%s)"""


def classify(paper: Paper, snap: dict) -> tuple[str, Optional[str]]:
    """What this page means for the renewal, and why.

    Returns one of: ("renewed"|"active"|"login", signal),
    ("library_login", host), ("button", label), ("wait", None)."""
    url = snap.get("url") or ""
    text = (snap.get("text") or "").lower()
    host = (urlparse(url).hostname or "").lower()
    on_paper = bool(re.search(paper.host, host))

    if on_paper:
        for kind, signals in (("renewed", paper.renewed),
                              ("active", paper.still_active),
                              ("login", paper.login_needed)):
            hit = signals.match(url, text)
            if hit:
                return kind, hit
    if snap.get("password"):
        if on_paper:
            return "login", "password field"
        if not snap.get("filled"):
            return "library_login", host
        return "wait", None  # form sent; waiting for the next page
    if on_paper and not snap.get("clicked"):
        for label in snap.get("buttons") or []:
            if re.search(paper.redeem_buttons, label.strip().lower()):
                return "button", label
    return "wait", None


def describe(snap: Optional[dict]) -> str:
    """A short line about a page, for the renewal log."""
    if not snap:
        return "no page"
    u = urlparse(snap.get("url") or "")
    return f'{u.hostname}{u.path} "{(snap.get("title") or "")[:60]}"'


# ---------- one renewal ----------

def renew(*, paper: Paper, library_url: str, library_user: str,
          library_pass: str, account_id: int,
          timeout: float = 120.0) -> RenewalResult:
    """Run one renewal for an account. Never raises."""
    import browser
    from capture_session import profile_exists

    started = datetime.now(timezone.utc)
    if not profile_exists(account_id):
        return _result(State.NO_SESSION,
                       f"Nobody has logged in to {paper.short} for this "
                       "account yet. Use Log in on the Accounts page.",
                       started=started)
    try:
        with browser.profile_lock(account_id, wait=30), \
                browser.chrome(account_id) as tab:
            result = _drive(tab, paper, library_url, library_user,
                            library_pass, timeout, started)
    except browser.Busy:
        return _result(State.BUSY, "Someone is logging in with this "
                       "account's browser; will try again shortly.",
                       started=started)
    except Exception as e:  # noqa: BLE001 — report, don't crash the scheduler
        logger.exception("renewal browser error")
        return _result(State.BROWSER_ERROR, f"Browser problem: {e}",
                       started=started)

    verify = VERIFIERS.get(paper.verify or "")
    if verify and result.state in (State.RENEWED, State.ACTIVE,
                                   State.UNEXPECTED):
        result = verify(account_id, result, started=started)
    return result


def _drive(tab, paper: Paper, library_url: str, user: str, pin: str,
           timeout: float, started: datetime) -> RenewalResult:
    tab.go(library_url)
    trail: list[str] = []
    snap: Optional[dict] = None
    clicks = 0
    library_tries = 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            snap = tab.js(SNAPSHOT_JS)
        except Exception:
            continue  # page is changing
        if not snap:
            continue
        line = describe(snap)
        if not trail or trail[-1] != line:
            trail.append(line)
            logger.info("renewal page: %s", line)
        kind, why = classify(paper, snap)
        url = snap.get("url")

        if kind == "renewed":
            return _result(State.RENEWED, f"{paper.short} pass redeemed",
                           expiration=_extract_expiration(snap.get("text", "")),
                           final_url=url, started=started)
        if kind == "active":
            return _result(State.ACTIVE,
                           f"{paper.short} pass is still active",
                           expiration=_extract_expiration(snap.get("text", "")),
                           final_url=url, started=started)
        if kind == "login":
            return _result(State.SESSION_EXPIRED,
                           f"{paper.short} wants this person to log in "
                           "again. Use Log in on the Accounts page.",
                           final_url=url, started=started)
        if kind == "library_login":
            if library_tries:
                return _result(State.LIBRARY_AUTH_FAILED,
                               f"Library sign-in didn't work (still on {why})."
                               " Check the card number and PIN.",
                               final_url=url, started=started)
            library_tries += 1
            logger.info("signing in to the library at %s", why)
            tab.js(FILL_JS % json.dumps([user, pin]))
            continue
        if kind == "button":
            if clicks >= 4:
                break
            clicks += 1
            logger.info("clicking %r", why)
            tab.js(CLICK_JS % json.dumps(paper.redeem_buttons))
            continue

    buttons = (snap or {}).get("buttons") or []
    return _result(State.UNEXPECTED,
                   f"No clear result after {int(timeout)}s. Pages: "
                   f"{' → '.join(trail[-4:]) or 'none'}. "
                   f"Buttons on the last page: {buttons[:8]}",
                   final_url=(snap or {}).get("url"), started=started)


def keepalive(*, paper: Paper, account_id: int) -> Optional[bool]:
    """Visit the paper's home page with the saved profile so its login
    stays fresh. Returns True/False if we can tell whether the person is
    still logged in, None if we can't (or the profile was busy)."""
    import browser
    from capture_session import profile_exists

    if not profile_exists(account_id):
        return None
    try:
        with browser.profile_lock(account_id), \
                browser.chrome(account_id) as tab:
            tab.go(paper.home_url)
            time.sleep(20)
    except browser.Busy:
        return None
    except Exception as e:  # noqa: BLE001
        logger.warning("keep-alive visit failed: %s", e)
        return None
    if paper.verify == "nyt":
        status, _ = nyt_pass_status(account_id, retries=())
        return None if status == "unknown" else status != "logged_out"
    return None


# ---------- NYT: account data ----------

_NYT_DATA_LAYER = "https://a.nytimes.com/svc/nyt/data-layer"
_VERIFY_RETRY_DELAYS = (5, 10, 20)  # NYT's account data lags a renewal


def nyt_pass_status(account_id: int, retries=_VERIFY_RETRY_DELAYS
                    ) -> tuple[str, Optional[datetime]]:
    """Ask NYT about this account's library pass, using the saved login.

    Returns ("active", end) when a library pass runs into the future,
    ("no_pass", None) when logged in without one, ("logged_out", None),
    or ("unknown", None) if NYT couldn't be asked or kept showing an old
    end date."""
    cookies = extract_cookies(account_id, "nyt")
    if not cookies:
        return "unknown", None
    jar = httpx.Cookies()
    for c in cookies:
        try:
            jar.set(name=c["name"], value=c["value"],
                    domain=c["domain"], path=c.get("path", "/"))
        except Exception:
            pass

    for attempt, delay in enumerate((0,) + tuple(retries)):
        if delay:
            time.sleep(delay)
        try:
            with httpx.Client(cookies=jar, follow_redirects=True, timeout=15,
                              headers={"User-Agent": DEFAULT_UA}) as client:
                data = client.get(_NYT_DATA_LAYER).json()
        except Exception as e:
            logger.warning("NYT account check failed: %s", e)
            return "unknown", None
        user = data.get("user") or {}
        kind = user.get("type")
        if kind not in ("sub", "lgn"):
            return ("logged_out" if kind == "anon" else "no_pass"), None
        subs = (user.get("subInfo") or {}).get("subscriptions") or []
        ada = [s for s in subs if "ADA" in (s.get("bundleType") or "")]
        if not ada:
            return "no_pass", None
        end = _parse_iso(ada[0].get("endDate") or "")
        if end and end > datetime.now(timezone.utc):
            return "active", end
        logger.info("NYT account data shows an old end date (try %d)",
                    attempt + 1)
    return "unknown", None


def _verify_nyt(account_id: int, result: RenewalResult, *,
                started: datetime) -> RenewalResult:
    status, end = nyt_pass_status(account_id)
    if status == "active":
        state = result.state if result.success else State.ACTIVE
        msg = result.message if result.success else "NYT pass is active"
        return _result(state, f"{msg} (until {end:%b %d %H:%M} UTC)",
                       expiration=end, final_url=result.final_url,
                       started=started)
    if status in ("no_pass", "logged_out") and result.success:
        return _result(State.UNEXPECTED,
                       f"The page said '{result.message}', but NYT's account "
                       f"data shows no active pass ({status}).",
                       final_url=result.final_url, started=started)
    return result


VERIFIERS = {"nyt": _verify_nyt}


# ---------- helpers ----------

def _result(state: State, message: str, *,
            expiration: Optional[datetime] = None,
            final_url: Optional[str] = None,
            started: Optional[datetime] = None) -> RenewalResult:
    duration_ms = 0
    if started is not None:
        duration_ms = int((datetime.now(timezone.utc) - started)
                          .total_seconds() * 1000)
    return RenewalResult(state, message, expiration, final_url, duration_ms)


def _parse_iso(value: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


_DATE_PATTERNS = (
    re.compile(r'expire(?:s)?\s+on\s+([A-Z][a-z]+\s+\d{1,2},?\s+\d{4})'),
    re.compile(r'expires?\s+([A-Z][a-z]+\s+\d{1,2},?\s+\d{4})'),
)


def _extract_expiration(text: str) -> Optional[datetime]:
    for pat in _DATE_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        s = m.group(1).replace(",", "")
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None
