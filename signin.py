"""Sign in to a paper with the account's saved email and password.

Works the way a person does, one page at a time: type the email, press
Continue, type the password, press Log in. Papers split this over one or
two pages; the loop handles either. It stops, and says why, when only
the person can go on: the paper sent them a code, or showed a bot check
the browser couldn't pass. There's no CAPTCHA solving here, by design.

Reading a page (classify) is a pure function so it can be tested with
made-up pages.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Optional

from papers import Paper

logger = logging.getLogger(__name__)

# Only fields a person could use: pages also carry hidden decoys for
# password managers (NYT: a 2px password box, skipped by Tab, hidden from
# screen readers). Size is checked too, in the page and in browser.py.
_USABLE = ':not([tabindex="-1"]):not([aria-hidden="true"]):not([disabled])'
_NOT_TEXT = ":not([type=hidden]):not([type=password]):not([type=checkbox])" \
            ":not([type=radio]):not([type=submit]):not([type=button])"
# Fields that take the email (or username).
EMAIL_FIELD = ", ".join(f"input{a}{_NOT_TEXT}{_USABLE}" for a in (
    "[type=email]", "[autocomplete=username]", "[autocomplete=email]",
    "[name*=email i]", "[name*=user i]", "[id*=email i]", "[id*=user i]"))
PASSWORD_FIELD = f"input[type=password]{_USABLE}"

# Runs in the page: what sign-in needs to know about it.
SNAPSHOT_JS = r"""((emailSel, pwSel) => {
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width >= 8 && r.height >= 8 &&
      getComputedStyle(e).visibility !== 'hidden'; };
  const big = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  const email = [...document.querySelectorAll(emailSel)].find(vis);
  return {
    url: location.href,
    ready: document.readyState === 'complete',
    text: (document.body ? document.body.innerText : '')
      .replace(/\s+/g, ' ').slice(0, 20000),
    email: !!email,
    email_filled: !!(email && email.value),
    password: [...document.querySelectorAll(pwSel)].some(vis),
    buttons: [...document.querySelectorAll(
        'button, input[type=submit], input[type=button], [role=button]')]
      .filter(vis).map((b) => (b.innerText || b.value || '').trim())
      .filter(Boolean).slice(0, 25),
    frames: [...document.querySelectorAll('iframe')].filter(big)
      .map((f) => f.src || '').filter(Boolean).slice(0, 10),
  };
})(%s, %s)"""


@dataclass
class SignInResult:
    state: str      # "ok", "code", "blocked", "failed", "timeout"
    message: str

    @property
    def ok(self) -> bool:
        return self.state == "ok"


def classify(paper: Paper, snap: dict) -> tuple[str, Optional[str]]:
    """What this sign-in page asks for, and why.

    One of: ("blocked"|"code"|"failed", signal), ("password", None),
    ("email", None), ("skip", button label), ("signed_in", None),
    ("wait", None)."""
    import re
    from urllib.parse import urlparse
    url = snap.get("url") or ""
    text = (snap.get("text") or "").lower()

    hit = paper.blocked.match(url, text)
    if not hit:
        hit = next((f for f in snap.get("frames") or []
                    if paper.blocked.match(f, "")), None)
    if hit:
        return "blocked", hit
    hit = paper.login_failed.match(url, text)
    if hit:
        return "failed", hit
    if snap.get("password"):
        return "password", None
    if snap.get("email"):
        return "email", None
    # Only now: a password page may well mention codes in passing.
    hit = paper.code_needed.match(url, text)
    if hit:
        return "code", hit
    # An optional extra after the password (e.g. "create a passkey"),
    # still on the sign-in pages: decline it and carry on.
    if paper.login_needed.match(url, text):
        for label in snap.get("buttons") or []:
            if re.search(paper.skip_buttons, label.strip().lower()):
                return "skip", label
    if not paper.login_needed.match(url, text):
        # Away from the sign-in pages, with no login box showing. A page
        # that never finishes loading (the Baltimore Sun's front page,
        # with its ads) counts too once it is the paper's own site; the
        # caller wants this twice in a row either way.
        host = (urlparse(url).hostname or "").lower()
        if snap.get("ready") or re.search(paper.host, host):
            return "signed_in", None
    return "wait", None


def sign_in(tab, paper: Paper, email: str, password: str, *,
            start_url: Optional[str] = None,
            timeout: float = 90.0) -> SignInResult:
    """Sign in to the paper in this tab. Opens start_url first if given
    (else signs in on the page the tab is on). Never raises."""
    import json
    try:
        if start_url:
            tab.go(start_url)
        snap_js = SNAPSHOT_JS % (json.dumps(EMAIL_FIELD),
                                 json.dumps(PASSWORD_FIELD))
        emails = passwords = skips = 0
        signed_in_seen = 0
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(2)
            try:
                snap = tab.js(snap_js)
            except Exception:  # noqa: BLE001 — page is changing
                continue
            kind, why = classify(paper, snap or {})
            if kind != "wait":
                logger.info("sign-in page: %s (%s)", kind, why or "")

            if kind == "blocked":
                return SignInResult("blocked", (
                    f"{paper.short} showed a bot check ({why}). Use Log in "
                    "on the Accounts page to get past it once."))
            if kind == "code":
                return SignInResult("code", (
                    f"{paper.short} sent a sign-in code to this person. Use "
                    "Log in on the Accounts page and type it in."))
            if kind == "failed" and passwords:
                return SignInResult("failed", (
                    f"{paper.short} didn't accept the email or password "
                    f'("{why}"). Check them on the account\'s Edit page.'))
            if kind == "signed_in":
                # Twice in a row, so a page in mid-change doesn't count.
                signed_in_seen += 1
                if signed_in_seen >= 2:
                    return SignInResult("ok", f"Signed in to {paper.short}")
                continue
            signed_in_seen = 0

            if kind == "skip":
                if skips >= 3:
                    return SignInResult("failed", (
                        f"{paper.short} kept offering \"{why}\" after "
                        "sign-in."))
                skips += 1
                tab.click_button(paper.skip_buttons)
                logger.info("sign-in: declined %r", why)
            elif kind == "password":
                if passwords >= 2:
                    return SignInResult("failed", (
                        f"{paper.short} kept asking for the password. Check "
                        "it on the account's Edit page."))
                passwords += 1
                if snap.get("email") and not snap.get("email_filled"):
                    tab.type_into(EMAIL_FIELD, email)
                tab.type_into(PASSWORD_FIELD, password)
                _submit(tab, paper)
            elif kind == "email":
                if emails >= 2:
                    return SignInResult("failed", (
                        f"{paper.short} didn't move on from the email page."))
                emails += 1
                tab.type_into(EMAIL_FIELD, email)
                _submit(tab, paper)
        return SignInResult("timeout", (
            f"Signing in to {paper.short} didn't finish in "
            f"{int(timeout)}s."))
    except Exception as e:  # noqa: BLE001 — report, don't crash the caller
        logger.exception("sign-in error")
        return SignInResult("timeout", f"Sign-in problem: {e}")


def _submit(tab, paper: Paper) -> None:
    label = tab.click_button(paper.sign_in_buttons)
    if label is None:
        tab.press_enter()
    logger.info("sign-in: pressed %s", label or "Enter")
