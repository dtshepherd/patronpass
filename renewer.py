"""Renew a redeem-code newspaper pass in real Chrome (see browser.py).

One renewal, for any paper in papers.py:
  1. Open the library's link for the paper, using the account's saved
     profile (so the person is usually still signed in to the paper).
  2. If the library asks for the card, fill in card and PIN and submit.
  3. On the paper's pages, read what they say: renewed, still active, or
     "log in". If it wants a login and the account has the paper email
     and password, sign in (signin.py) and open the library link again.
     Click a redeem button if one is waiting.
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
from datetime import date, datetime, timezone
from enum import Enum
from typing import Optional
from urllib.parse import urlparse

import httpx

from papers import Paper

logger = logging.getLogger(__name__)


DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
)


def _when(end: datetime) -> str:
    """A pass's end as the dashboard's own clock shows it (the TZ
    setting), like every other time on its pages. Not UTC: next to
    local times that reads as hours off."""
    return f"{end.astimezone():%b %d %H:%M}"


class State(str, Enum):
    RENEWED = "renewed"            # a new pass was added
    ACTIVE = "active"              # a pass is still running; nothing to do
    NO_SESSION = "no_session"      # nobody has logged in to the paper yet
    SESSION_EXPIRED = "session_expired"
    CODE_NEEDED = "code_needed"    # paper sent the person a sign-in code
    BLOCKED = "blocked"            # bot check the browser couldn't pass
    PAPER_LOGIN_FAILED = "paper_login_failed"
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
    # The pass's last day when the paper gives only a date, not a time
    # (WSJ). Used for scheduling; `expiration` stays for exact times.
    end_date: Optional[date] = None

    @property
    def success(self) -> bool:
        return self.state in (State.RENEWED, State.ACTIVE)


# ---------- reading a page ----------

# Runs in the page: what the renewal needs to know about it.
SNAPSHOT_JS = r"""(() => {
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  const shown = [...document.querySelectorAll(
      'button, input[type=submit], input[type=button], a[role=button]')]
    .filter(vis).filter((b) => (b.innerText || b.value || '').trim())
    .slice(0, 25);
  const buttons = shown.map((b) => (b.innerText || b.value || '').trim());
  // Per button: does its form still have an empty text box? (e.g. NYT
  // fills the library's code into its box a moment after loading.)
  const textBox = (i) => vis(i) && !i.readOnly && !i.disabled &&
    /^(text|search|tel|number|)$/.test(i.type);
  const unfilled = shown.map((b) => {
    const scope = b.form || b.closest('form') || b.parentElement;
    return !!scope && [...scope.querySelectorAll('input')]
      .some((i) => textBox(i) && !i.value.trim());
  });
  return {
    ready: document.readyState === 'complete',
    url: location.href,
    title: document.title,
    text: (document.body ? document.body.innerText : '')
      .replace(/\s+/g, ' ').slice(0, 20000),
    buttons,
    // Links, for a library page that leads on by one (see
    // Paper.library_links).
    links: [...document.querySelectorAll('a')].filter(vis)
      .map((a) => (a.innerText || '').trim().replace(/\s+/g, ' '))
      .filter(Boolean).slice(0, 60),
    unfilled,
    password: [...document.querySelectorAll('input[type=password]')]
      .some(vis),
    // A library form that asks for the card number only, no PIN
    // (Enoch Pratt): one text box, and wording about the card.
    card_form: [...document.forms].some((f) =>
      /library card|card number|barcode/i.test(f.innerText || '') &&
      [...f.querySelectorAll('input')].filter(textBox).length === 1),
    filled: !!window.__npp_filled,
    clicked: !!window.__npp_clicked,
  };
})()"""

# Fills a library sign-in form: card in the first visible text field of
# the form with the password field, PIN in the password field.
FILL_JS = r"""(([user, pass]) => {
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  const set0 = (el, v) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
      .set.call(el, v);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };
  const pw = [...document.querySelectorAll('input[type=password]')]
    .find(vis);
  if (!pw) {
    // Card number only, no PIN (Enoch Pratt).
    const box = (i) => vis(i) && !i.readOnly && !i.disabled &&
      /^(text|search|tel|number|)$/.test(i.type);
    for (const f of document.forms) {
      const boxes = [...f.querySelectorAll('input')].filter(box);
      if (boxes.length !== 1 ||
          !/library card|card number|barcode/i.test(f.innerText || ''))
        continue;
      set0(boxes[0], user);
      window.__npp_filled = true;
      const go = f.querySelector(
        'button[type=submit], input[type=submit], button:not([type])');
      if (go) go.click();
      else f.requestSubmit ? f.requestSubmit() : f.submit();
      return true;
    }
    return false;
  }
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


# Buttons on a library's own page that lead on to the paper (Enoch
# Pratt: "View Database" on the paper's page in its database list).
LIBRARY_BUTTONS = r"^(view database|view resource|access (the )?database)$"

# Follows a link on a library page, by its wording, in this tab.
LIBRARY_LINK_JS = r"""((pattern) => {
  const rx = new RegExp(pattern, 'i');
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  for (const a of document.querySelectorAll('a')) {
    const label = (a.innerText || '').trim().replace(/\s+/g, ' ');
    if (vis(a) && rx.test(label)) {
      a.removeAttribute('target');
      window.__npp_clicked = true;
      a.click();
      return label;
    }
  }
  return null;
})(%s)"""

# Clicks such a button. Its form may open a new tab (target=...); the
# renewal watches this tab, so stay in it.
LIBRARY_CLICK_JS = r"""((pattern) => {
  const rx = new RegExp(pattern, 'i');
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  for (const b of document.querySelectorAll(
      'button, input[type=submit], input[type=button], a[role=button]')) {
    const label = (b.innerText || b.value || '').trim();
    if (vis(b) && rx.test(label)) {
      const f = b.form || b.closest('form');
      if (f) f.removeAttribute('target');
      window.__npp_clicked = true;
      b.click();
      return label;
    }
  }
  return null;
})(%s)"""


# Ticks the paper's terms checkbox(es): unticked boxes whose label
# matches the pattern. Clicked, not set, so the page notices; such boxes
# are often drawn by the page with the real one hidden. Returns how many.
AGREE_JS = r"""((pattern) => {
  const rx = new RegExp(pattern, 'i');
  let n = 0;
  for (const box of document.querySelectorAll('input[type=checkbox]')) {
    if (box.checked || box.disabled) continue;
    const label = (box.labels && box.labels[0]) || box.closest('label') ||
      box.parentElement;
    const text = ((label && label.innerText) || '').trim()
      .replace(/\s+/g, ' ');
    if (!rx.test(text)) continue;
    box.click();
    if (!box.checked && label) label.click();
    if (box.checked) n++;
  }
  return n;
})(%s)"""


def classify(paper: Paper, snap: dict) -> tuple[str, Optional[str]]:
    """What this page means for the renewal, and why.

    Returns one of: ("renewed"|"active"|"login", signal),
    ("library_login", host), ("library_button", label),
    ("library_link", label),
    ("button", label), ("wait", None)."""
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
    if not on_paper:
        if snap.get("card_form"):
            if not snap.get("filled"):
                return "library_login", host
            return "wait", None
        if snap.get("ready", True) and not snap.get("clicked"):
            for label in snap.get("buttons") or []:
                if re.search(LIBRARY_BUTTONS, label.strip().lower()):
                    return "library_button", label
            if paper.library_links:
                for label in snap.get("links") or []:
                    if re.search(paper.library_links, label.strip().lower()):
                        return "library_link", label
    if on_paper and not snap.get("clicked"):
        unfilled = snap.get("unfilled") or []
        for i, label in enumerate(snap.get("buttons") or []):
            if re.search(paper.redeem_buttons, label.strip().lower()):
                # Never press it on a half-loaded page or with its box
                # still empty: that submits a blank code ("Access code
                # is missing"). The page fills the box itself; wait.
                if not snap.get("ready", True) or \
                        (i < len(unfilled) and unfilled[i]):
                    return "wait", None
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
          paper_email: str | None = None, paper_password: str | None = None,
          timeout: float = 120.0) -> RenewalResult:
    """Run one renewal for an account. Never raises."""
    import browser

    started = datetime.now(timezone.utc)
    can_sign_in = bool(paper_email and paper_password)
    if not can_sign_in and not browser.profile_exists(account_id):
        return _result(State.NO_SESSION,
                       f"No {paper.short} login yet: add the paper's email "
                       "and password to the account, or use Log in on the "
                       "Accounts page.", started=started)
    cookies: list[dict] = []
    try:
        with browser.profile_lock(account_id, wait=30), \
                browser.open_browser(account_id) as tab:
            # Ask the paper first: if the pass is still running, there's
            # nothing to redeem and no need to click through its pages.
            precheck = PRECHECKS.get(paper.id)
            early, end_date = (precheck(tab, started=started) if precheck
                               else (None, None))
            if early is not None:
                return early
            drive = _drive_piano if paper.flow == "piano" else _drive
            result = drive(tab, paper, library_url, library_user,
                            library_pass, timeout, started,
                            (paper_email, paper_password) if can_sign_in
                            else None)
            cookies = tab.cookies()
            if result.state == State.RENEWED and paper.unsubscribe:
                time.sleep(10)   # the sign-up lands a moment after the pass
                gone = unsubscribe_newsletters(tab, paper)
                if gone:
                    result.message += ("; unsubscribed from "
                                       + ", ".join(gone))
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
        result = verify(cookies, result, started=started)
    if result.state == State.ACTIVE and result.end_date is None:
        result.end_date = end_date
    return result


_SIGN_IN_STATES = {"code": State.CODE_NEEDED, "blocked": State.BLOCKED,
                   "failed": State.PAPER_LOGIN_FAILED,
                   "timeout": State.PAPER_LOGIN_FAILED}


def _drive(tab, paper: Paper, library_url: str, user: str, pin: str,
           timeout: float, started: datetime,
           paper_login: Optional[tuple[str, str]] = None) -> RenewalResult:
    from signin import sign_in

    tab.go(library_url)
    signed_in = False
    trail: list[str] = []
    snap: Optional[dict] = None
    clicks = 0
    library_clicks = 0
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
        if kind == "login" and paper_login and not signed_in:
            signed_in = True
            logger.info("%s wants a login; signing in", paper.short)
            r = sign_in(tab, paper, *paper_login)
            if not r.ok:
                return _result(_SIGN_IN_STATES[r.state], r.message,
                               final_url=url, started=started)
            trail.append(f"signed in to {paper.short}")
            deadline = max(deadline, time.time() + 60)
            if paper.login_in_flow:
                continue  # the pass follows the sign-in by itself
            library_tries = 0  # the library may ask for the card again
            tab.go(library_url)
            continue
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
        if kind == "library_button":
            if library_clicks >= 3:
                break
            library_clicks += 1
            logger.info("library page: clicking %r", why)
            tab.js(LIBRARY_CLICK_JS % json.dumps(LIBRARY_BUTTONS))
            continue
        if kind == "library_link":
            if library_clicks >= 4:
                break
            library_clicks += 1
            logger.info("library page: following %r", why)
            tab.js(LIBRARY_LINK_JS % json.dumps(paper.library_links))
            continue
        if kind == "button":
            if clicks >= 4:
                break
            clicks += 1
            if paper.agree:
                ticked = tab.js(AGREE_JS % json.dumps(paper.agree))
                if ticked:
                    logger.info("ticked the paper's terms box")
                    trail.append("agreed to the paper's terms")
                    time.sleep(0.8)
            logger.info("clicking %r", why)
            tab.js(CLICK_JS % json.dumps(paper.redeem_buttons))
            continue

    buttons = (snap or {}).get("buttons") or []
    return _result(State.UNEXPECTED,
                   f"No clear result after {int(timeout)}s. Pages: "
                   f"{' → '.join(trail[-4:]) or 'none'}. "
                   f"Buttons on the last page: {buttons[:8]}",
                   final_url=(snap or {}).get("url"), started=started)


def _drive_piano(tab, paper: Paper, library_url: str, user: str, pin: str,
                 timeout: float, started: datetime,
                 paper_login: Optional[tuple[str, str]] = None
                 ) -> RenewalResult:
    """A renewal for a paper whose pass is handed out in a window from
    Piano (see piano.py): library steps as usual, then work that window
    until the paper's own access list shows a running pass."""
    import piano

    tab.go(library_url.split("#")[0])
    trail: list[str] = []
    snap: Optional[dict] = None
    state: dict = {}
    library_tries = library_clicks = 0
    acted = False
    deadline = time.time() + max(timeout, 150)
    while time.time() < deadline:
        time.sleep(2.5)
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
        url = snap.get("url") or ""
        host = (urlparse(url).hostname or "").lower()

        if not re.search(paper.host, host):
            kind, why = classify(paper, snap)
            if kind == "library_login":
                if library_tries:
                    return _result(State.LIBRARY_AUTH_FAILED,
                                   f"Library sign-in didn't work (still on "
                                   f"{why}). Check the card number and PIN.",
                                   final_url=url, started=started)
                library_tries += 1
                logger.info("signing in to the library at %s", why)
                tab.js(FILL_JS % json.dumps([user, pin]))
            elif kind == "library_button" and library_clicks < 3:
                library_clicks += 1
                logger.info("library page: clicking %r", why)
                tab.js(LIBRARY_CLICK_JS % json.dumps(LIBRARY_BUTTONS))
            continue

        info = piano.access(tab)
        if not info.get("ready"):
            continue
        has, end = piano.running_pass(info)
        if has:
            until = f" (until {_when(end)})" if end else ""
            if acted:
                return _result(State.RENEWED,
                               f"{paper.short} pass redeemed{until}",
                               expiration=end, final_url=url, started=started)
            return _result(State.ACTIVE,
                           f"{paper.short} pass is still active{until}",
                           expiration=end, final_url=url, started=started)
        did = piano.step(tab, library_url, state)
        if did == "login" or (did is None and info.get("user") is False
                              and not acted and len(state.get("seen", [])) > 0
                              and time.time() > deadline - 60):
            return _result(State.SESSION_EXPIRED,
                           f"{paper.short} wants this person to log in "
                           "again. Use Log in on the Accounts page.",
                           final_url=url, started=started)
        if did:
            # Before sign-in "Get Started" only opens the login form.
            acted = acted or bool(info.get("user"))
            trail.append(did)
            logger.info("paper window: %s", did)

    seen = state.get("seen") or []
    return _result(State.UNEXPECTED,
                   f"No {paper.short} pass after {int(max(timeout, 150))}s. "
                   f"Steps: {' → '.join(trail[-6:]) or 'none'}. "
                   f"Last window: {(seen[-1] if seen else 'none')[:300]}",
                   final_url=(snap or {}).get("url"), started=started)


# ---------- newsletters a pass turns back on ----------

# On the paper's newsletter page (WSJ's Preference Center, seen
# 2026-12-06): each newsletter is a card that starts with its name and
# has a button, "Signed up" (aria-label "Unsubscribe from...") or
# "Sign up". Pressing "Signed up" only marks the change; a "Save
# Changes" button then appears and has to be pressed.
# Returns the centre of the named newsletter's unsubscribe button
# (scrolled into view), or null if it isn't signed up or isn't there.
NEWSLETTER_BUTTON_JS = r"""((name) => {
  for (const b of document.querySelectorAll(
      'button[data-testid^="signup-newsletter"]')) {
    if (!/^unsubscribe/i.test(b.getAttribute('aria-label') || '')) continue;
    let card = b.parentElement;
    for (let i = 0; i < 8 && card && (card.innerText || '')
        .replace(/\s+/g, ' ').trim().length < 60; i++)
      card = card.parentElement;
    const text = ((card && card.innerText) || '').replace(/\s+/g, ' ').trim();
    if (!text.toLowerCase().startsWith(name.toLowerCase())) continue;
    b.scrollIntoView({block: 'center'});
    const c = b.getBoundingClientRect();
    return {x: c.x + c.width / 2, y: c.y + c.height / 2};
  }
  return null;
})(%s)"""


def unsubscribe_newsletters(tab, paper: Paper) -> list[str]:
    """Unsubscribe from the newsletters the paper signs the person up
    for with each pass (paper.unsubscribe). Returns the names it
    unsubscribed from; never raises (a renewal doesn't fail over this)."""
    done: list[str] = []
    if not (paper.unsubscribe and paper.newsletters_url):
        return done
    try:
        tab.go(paper.newsletters_url)
        time.sleep(10)
        for name in paper.unsubscribe:
            find = NEWSLETTER_BUTTON_JS % json.dumps(name)
            if not tab.js(find):
                continue          # not signed up (or the page changed)
            time.sleep(0.6)       # let the scroll settle
            hit = tab.js(find)
            if not hit:
                continue
            tab._click_at(hit["x"], hit["y"])
            time.sleep(1.5)
            if tab.click_button(r"^save changes$") is None:
                logger.warning("newsletters: no Save Changes after "
                               "unsubscribing from %s", name)
                continue
            time.sleep(4)
            done.append(name)
        if done:
            # Believe it only if a fresh copy of the page agrees.
            tab.go(paper.newsletters_url)
            time.sleep(8)
            done = [n for n in done
                    if not tab.js(NEWSLETTER_BUTTON_JS % json.dumps(n))]
            logger.info("newsletters: unsubscribed from %s",
                        ", ".join(done) or "nothing (it didn't stick)")
    except Exception as e:  # noqa: BLE001
        logger.warning("newsletters: couldn't unsubscribe: %s", e)
    return done


def keepalive(*, paper: Paper, account_id: int,
              paper_email: str | None = None,
              paper_password: str | None = None):
    """Visit the paper with the saved profile so its login stays fresh,
    signing in again if the paper has logged the person out (and the
    account has the paper email and password).

    Returns a signin.SignInResult: "ok" when signed in, "logged_out" when
    logged out with no way to sign in, "unknown" if we can't tell, or a
    sign-in failure ("code", "blocked", "failed", "timeout"). "busy" if
    the profile was in use."""
    import browser
    from signin import SignInResult, sign_in

    can_sign_in = bool(paper_email and paper_password)
    if not can_sign_in and not browser.profile_exists(account_id):
        return SignInResult("unknown", "no login yet")
    try:
        with browser.profile_lock(account_id), \
                browser.open_browser(account_id) as tab:
            tab.go(paper.home_url)
            time.sleep(15)
            status = signed_in_status(paper, tab.cookies())
            if status is False and not can_sign_in:
                return SignInResult("logged_out", (
                    f"{paper.short} has logged this person out. Add the "
                    "paper's email and password to the account, or use "
                    "Log in on the Accounts page."))
            if status is not False:
                # In case a pass turned a newsletter back on later than
                # the renewal looked.
                unsubscribe_newsletters(tab, paper)
            if status is True or not can_sign_in or paper.login_in_flow:
                # (A paper that asks for the login with every pass gains
                # nothing from signing in between passes.)
                return SignInResult("ok" if status else "unknown",
                                    f"{paper.short} visit done")
            # Logged out, or we can't tell: the login page says which.
            result = sign_in(tab, paper, paper_email, paper_password,
                             start_url=paper.login_url)
            if result.ok:
                tab.go(paper.home_url)
                time.sleep(10)
            return result
    except browser.Busy:
        return SignInResult("busy", "profile in use")
    except Exception as e:  # noqa: BLE001
        logger.warning("keep-alive visit failed: %s", e)
        return SignInResult("unknown", f"visit failed: {e}")


def signed_in_status(paper: Paper, cookies: list[dict]) -> Optional[bool]:
    """Whether the paper's own data says the person is signed in, or None
    if this paper has no such check."""
    if paper.verify == "nyt":
        status, _ = nyt_pass_status(cookies, retries=())
        return None if status == "unknown" else status != "logged_out"
    return None


# ---------- NYT: account data ----------

_NYT_DATA_LAYER = "https://a.nytimes.com/svc/nyt/data-layer"
_VERIFY_RETRY_DELAYS = (5, 10, 20)  # NYT's account data lags a renewal


def nyt_pass_status(cookies: list[dict], retries=_VERIFY_RETRY_DELAYS
                    ) -> tuple[str, Optional[datetime]]:
    """Ask NYT about this account's library pass, using the browser's
    cookies (the saved login).

    Returns ("active", end) when a library pass runs into the future,
    ("no_pass", None) when logged in without one, ("logged_out", None),
    or ("unknown", None) if NYT couldn't be asked or kept showing an old
    end date."""
    cookies = [c for c in cookies or []
               if (c.get("domain") or "").lstrip(".").endswith("nytimes.com")]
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
        subs = (user.get("subInfo") or {}).get("subscriptions")
        if subs is None and kind == "sub":
            # NYT counts the person as a subscriber but lists no
            # subscriptions (seen 2026-12-03 with an Enoch Pratt 24-hour
            # pass): can't tell from here, so the page's word stands.
            return "unknown", None
        subs = subs or []
        ada = [s for s in subs if "ADA" in (s.get("bundleType") or "")]
        if not ada:
            return "no_pass", None
        end = _parse_iso(ada[0].get("endDate") or "")
        if end and end > datetime.now(timezone.utc):
            return "active", end
        logger.info("NYT account data shows an old end date (try %d)",
                    attempt + 1)
    return "unknown", None


def _verify_nyt(cookies: list[dict], result: RenewalResult, *,
                started: datetime) -> RenewalResult:
    status, end = nyt_pass_status(cookies)
    if status == "active":
        state = result.state if result.success else State.ACTIVE
        msg = result.message if result.success else "NYT pass is active"
        return _result(state, f"{msg} (until {_when(end)})",
                       expiration=end, final_url=result.final_url,
                       started=started)
    if status in ("no_pass", "logged_out") and result.success:
        return _result(State.UNEXPECTED,
                       f"The page said '{result.message}', but NYT's account "
                       f"data shows no active pass ({status}).",
                       final_url=result.final_url, started=started)
    return result


VERIFIERS = {"nyt": _verify_nyt}


def _precheck_nyt(tab, *, started: datetime):
    """Before redeeming: if NYT's account data shows a pass running into
    the future, report it and stop. Returns (result or None, None)."""
    status, end = nyt_pass_status(tab.cookies(), retries=())
    if status != "active":
        return None, None
    return _result(State.ACTIVE,
                   f"NYT pass is still active (until {_when(end)});"
                   " nothing to redeem", expiration=end,
                   started=started), None


_WSJ_SUBSCRIPTIONS = "https://customercenter.wsj.com/api/mh/subscriptions"
_EASTERN = "America/New_York"   # WSJ's dates are its own (New York) days


def wsj_pass_end_date(tab) -> Optional[date]:
    """The last day of the WSJ pass, from WSJ's account data (it gives a
    date, no time), or None if it can't be read."""
    tab.go(_WSJ_SUBSCRIPTIONS)
    for _ in range(10):
        time.sleep(1.5)
        try:
            data = json.loads(tab.js(
                "document.body ? document.body.innerText : ''") or "")
            break
        except Exception:  # noqa: BLE001 — not loaded yet, or not JSON
            continue
    else:
        return None
    days = []
    for sub in ((data.get("subscriptions") or {}).get("data") or []):
        try:
            days.append(datetime.strptime(sub.get("expirationDate") or "",
                                          "%m/%d/%Y").date())
        except ValueError:
            continue
    return max(days) if days else None


def _precheck_wsj(tab, *, started: datetime):
    """Before redeeming: if WSJ's pass runs past today (New York time),
    stop (WSJ won't renew early). On its last day, or if the date can't
    be read, go ahead; the date is passed on for scheduling."""
    import pytz
    end_date = wsj_pass_end_date(tab)
    today = datetime.now(pytz.timezone(_EASTERN)).date()
    if end_date and end_date > today:
        result = _result(State.ACTIVE,
                         f"WSJ pass is still active (last day {end_date:%b %d});"
                         " nothing to redeem", started=started)
        result.end_date = end_date
        return result, end_date
    return None, end_date


def _precheck_banner(tab, *, started: datetime):
    """Before redeeming: if the Banner's own access list shows a pass
    running into the future, report it (with its end time) and stop."""
    import piano
    tab.go(PAPER_HOME["banner"])
    has, end = piano.running_pass(piano.wait_ready(tab))
    if not has:
        return None, None
    until = f" (until {_when(end)})" if end else ""
    return _result(State.ACTIVE,
                   f"Banner pass is still active{until}; nothing to redeem",
                   expiration=end, started=started), None


PAPER_HOME = {"banner": "https://www.thebanner.com/"}

# Checks run before opening the library link, by paper id. Each returns
# (a result to stop with, or None; the pass's last day if only that is
# known).
PRECHECKS = {"nyt": _precheck_nyt, "wsj": _precheck_wsj,
             "banner": _precheck_banner}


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
