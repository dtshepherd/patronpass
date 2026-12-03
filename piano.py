"""Papers whose passes go through Piano (tinypass.com): The Baltimore
Banner.

The library link lands on the paper's own site, which shows a window
from tinypass.com (a frame from another site, so the page itself can't
see inside it): "Use code PRATT to unlock 3 days of access", Get
Started, sign in, type the promo code, complete. While a pass is still
running, no window is shown at all.

What the account has is asked from the page's own Piano script
(tp.api '/access/list'): each access with its end time, to the second.
That decides "still active" before anything is clicked, and proves a
redemption afterwards.

Seen 2026-12-03 with an Enoch Pratt card: the landing address
(thebanner.com/?license=pratt), the first window and its Get Started
button, the sign-in frame (auth.thebaltimorebanner.com), and the access
list of an account holding a pass. NOT yet seen: the promo-code and
confirmation screens (the account's pass was still running), so those
steps go by wording and are logged in detail.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

# The paper's windows: Piano's checkout and the paper's sign-in frame.
FRAMES = r"//(buy\.tinypass\.com|[a-z0-9.-]*piano\.io|auth\.[a-z0-9.-]+)/"
SIGN_IN_FRAME = r"//auth\.|/id/\?"

# In the page: is someone signed in, and what access do they have?
ACCESS_JS = r"""new Promise((res) => {
  const out = {ready: false, user: null, access: []};
  if (!(window.tp && tp.api && tp.pianoId)) return res(out);
  out.ready = true;
  try { out.user = !!tp.pianoId.isUserValid(); } catch (e) {}
  const t = setTimeout(() => res(out), 10000);
  try {
    tp.api.callApi('/access/list', {}, (r) => {
      clearTimeout(t);
      out.access = ((r && r.data) || []).map((a) => ({
        granted: !!a.granted,
        name: (a.resource || {}).name || '',
        expires: a.expire_date || null,
      }));
      res(out);
    });
  } catch (e) { clearTimeout(t); res(out); }
})"""

# In a frame: what it shows.
FRAME_JS = r"""(() => {
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0 &&
      getComputedStyle(e).visibility !== 'hidden'; };
  const label = (b) => (b.innerText || b.value || '').trim()
    .replace(/\s+/g, ' ');
  return {
    url: location.href.slice(0, 120),
    text: (document.body ? document.body.innerText : '')
      .replace(/\s+/g, ' ').slice(0, 1500),
    buttons: [...document.querySelectorAll(
        'button, input[type=submit], input[type=button], a, [role=button]')]
      .filter(vis).map(label).filter(Boolean).slice(0, 25),
    inputs: [...document.querySelectorAll('input, textarea')].filter(vis)
      .map((i) => ({type: i.type, hint: [i.name, i.id, i.placeholder,
        i.getAttribute('aria-label') || ''].join(' ').toLowerCase(),
        filled: !!i.value})).slice(0, 15),
  };
})()"""

# In a frame: put the code in the promo-code box. True if it did.
CODE_JS = r"""((code) => {
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  const box = [...document.querySelectorAll('input, textarea')].find((i) =>
    vis(i) && !i.value && /promo|code|coupon|voucher/i.test(
      [i.name, i.id, i.placeholder, i.getAttribute('aria-label') || '']
        .join(' ')));
  if (!box) return false;
  box.focus();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
    .set.call(box, code);
  for (const ev of ['input', 'change', 'keyup', 'blur'])
    box.dispatchEvent(new Event(ev, { bubbles: true }));
  return true;
})(%s)"""

# In a frame: click the first visible control whose label matches.
CLICK_JS = r"""((pattern) => {
  const rx = new RegExp(pattern, 'i');
  const vis = (e) => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0; };
  for (const b of document.querySelectorAll(
      'button, input[type=submit], input[type=button], a, [role=button]')) {
    const label = (b.innerText || b.value || '').trim().replace(/\s+/g, ' ');
    if (vis(b) && rx.test(label)) { b.click(); return label; }
  }
  return null;
})(%s)"""

# Opens a promo-code box that is folded away behind a link.
REVEAL = r"^(have a |add a? ?|enter a? ?|apply a? ?)?(promo|coupon|discount)" \
         r"( ?code)?\??$|^i have a (promo )?code$"
# Buttons that move the pass forward, in the order to try them.
FORWARD = (r"^(apply|redeem)( code)?$",
           r"^(complete|complete purchase|submit|confirm|continue|next"
           r"|subscribe|get access|start reading|done|finish)$",
           r"^get started$")


def access(tab) -> dict:
    """{'ready', 'user', 'access': [...]} from the page; empty on error."""
    try:
        return tab.js(ACCESS_JS) or {}
    except Exception:  # noqa: BLE001 — page is changing
        return {}


def running_pass(info: dict) -> tuple[bool, Optional[datetime]]:
    """Whether the account has access now, and until when (None if it
    has no end, e.g. a paid subscription)."""
    now = time.time()
    ends = []
    for a in info.get("access") or []:
        if not a.get("granted"):
            continue
        if not a.get("expires"):
            return True, None
        if a["expires"] > now:
            ends.append(a["expires"])
    if not ends:
        return False, None
    return True, datetime.fromtimestamp(max(ends), tz=timezone.utc)


def wait_ready(tab, seconds: float = 25) -> dict:
    """The page's access info once its Piano script has loaded."""
    deadline = time.time() + seconds
    info: dict = {}
    while time.time() < deadline:
        time.sleep(2)
        info = access(tab)
        if info.get("ready") and info.get("user") is not None:
            break
    return info


def promo_code(library_url: str, text: str) -> Optional[str]:
    """The library's promo code: from the link ("...#code=PRATT"), else
    from the window's own words ("Use code PRATT to unlock")."""
    m = re.search(r"[#&?](?:promo|code)=([A-Za-z0-9_-]+)", library_url or "")
    if m:
        return m.group(1)
    m = re.search(r"\b(?:promo )?code:? ([A-Z0-9]{3,20})\b", text or "")
    return m.group(1) if m else None


def step(tab, library_url: str, state: dict) -> Optional[str]:
    """Look at the paper's windows and do the next thing in one of them.
    Returns a short note for the log, "login" if a sign-in form is
    showing, or None if there was nothing to do. `state` carries what
    was already done, between calls."""
    frames = tab.frames(FRAMES)
    try:
        snaps = []
        for f in frames:
            try:
                snaps.append((f, f.js(FRAME_JS) or {}))
            except Exception:  # noqa: BLE001 — frame is changing
                continue
        for f, s in snaps:
            text = s.get("text") or ""
            if text and not state.get("code"):
                state["code"] = promo_code(library_url, text)
            line = f'{s.get("url")} buttons={s.get("buttons")} ' \
                   f'inputs={[i["hint"].strip() for i in s.get("inputs") or []]}'
            if line not in state.setdefault("seen", []):
                state["seen"].append(line)
                logger.info("paper window: %s | %s", line, text[:300])
        # A sign-in form: the person is logged out.
        for f, s in snaps:
            if re.search(SIGN_IN_FRAME, s.get("url") or "") and any(
                    i.get("type") == "password" for i in s.get("inputs") or []):
                return "login"
        code = state.get("code") or promo_code(library_url, "")
        # The promo-code box, if it is showing and empty.
        if code and state.get("typed", 0) < 2:
            for f, s in snaps:
                try:
                    if f.js(CODE_JS % json.dumps(code)):
                        state["typed"] = state.get("typed", 0) + 1
                        return f"typed the code {code}"
                except Exception:  # noqa: BLE001
                    continue
        # Otherwise press what moves it forward (each label twice at most).
        patterns = FORWARD if state.get("typed") else \
            (FORWARD[2], REVEAL, FORWARD[0], FORWARD[1])
        for pattern in patterns:
            for f, s in snaps:
                for label in s.get("buttons") or []:
                    if not re.search(pattern, label.lower()):
                        continue
                    done = state.setdefault("clicks", {})
                    if done.get(label, 0) >= 2:
                        continue
                    try:
                        hit = f.js(CLICK_JS % json.dumps(pattern))
                    except Exception:  # noqa: BLE001
                        continue
                    if hit:
                        done[label] = done.get(label, 0) + 1
                        return f"pressed {hit!r}"
        return None
    finally:
        for f in frames:
            f.close()
