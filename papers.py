"""Redeem-code newspapers as data.

A library's link for one of these papers signs the patron in with their
card, then lands on the paper's redeem page; the pass goes onto the
patron's own paper account. Adding a paper is adding an entry here:
where its login page is, and what its pages say (or where they go)
when a pass was added, is still running, or needs the person to log in,
and how its sign-in pages behave.

Page wording is matched on the page's visible text, lowercased.
Addresses are regular expressions matched on the full URL.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Signals:
    texts: tuple[str, ...] = ()
    urls: tuple[str, ...] = ()

    def match(self, url: str, text: str) -> str | None:
        """The first signal found on this page, or None."""
        for t in self.texts:
            if t in text:
                return t
        for u in self.urls:
            if re.search(u, url):
                return u
        return None


# Sign-in pages, for every paper unless it says otherwise.

# The paper emailed or texted a code: only the person can finish.
CODE_NEEDED = Signals(texts=(
    "enter the code", "enter code", "verification code", "we sent a code",
    "we've sent a code", "we just sent", "check your email for",
    "check your inbox", "enter the passcode", "one-time passcode sent",
))
# A bot check the browser couldn't pass by itself.
BLOCKED = Signals(
    texts=("verify you are human", "are you a robot", "press & hold",
           "press and hold", "complete the security check",
           "unusual activity"),
    # Addresses of bot-check frames shown on the page.
    urls=(r"captcha-delivery\.com", r"hcaptcha\.com", r"recaptcha/api2/bframe",
          r"challenges\.cloudflare\.com", r"arkoselabs\.com"),
)
# The paper turned down the email or password.
LOGIN_FAILED = Signals(texts=(
    "incorrect password", "password is incorrect", "wrong password",
    "password you entered", "doesn't match our records",
    "does not match our records", "invalid email or password",
    "invalid username or password", "couldn't find an account",
    "no account found",
))
# Buttons that decline an optional extra offered after the password
# (WSJ: "Create Passkey / Not now"). Anchored, like the ones below.
SKIP_BUTTONS = (r"^(not now|skip|skip for now|maybe later|remind me later"
                r"|no,? thanks|later)$")
# Buttons that move a sign-in forward. Anchored, so "Continue with
# Google" and the like never match.
SIGN_IN_BUTTONS = (r"^(continue|continue with email|next|log ?in|sign ?in"
                   r"|submit)$")


@dataclass(frozen=True)
class Paper:
    id: str
    name: str
    short: str
    host: str              # regex on the hostname: "this is the paper's site"
    login_url: str         # opened when a person logs in from the dashboard
    home_url: str          # visited daily to keep the login fresh
    renewed: Signals       # a pass was just added
    still_active: Signals  # nothing to redeem: a pass is still running
    login_needed: Signals  # the paper wants the person to log in
    # Labels of buttons that move the redemption forward.
    redeem_buttons: str = r"^(redeem|claim|activate)\b"
    # A checkbox that must be ticked before that button works, by its
    # label's wording (lowercased): the paper's own terms, which the
    # person accepted when they made their account and which it asks
    # for again with each pass. Other boxes (offers by email) are left
    # as they are.
    agree: str | None = None
    # A link to follow on the library's own pages, by its wording
    # (lowercased), when the library puts a page of its own between the
    # card and the paper (Enoch Pratt and the Baltimore Sun: "Online
    # Edition" or "Digital Edition").
    library_links: str | None = None
    # The paper asks for the login as a step of every pass, whatever
    # session the browser has (the Baltimore Sun's library link forces
    # it). After signing in, the renewal carries on from where the
    # sign-in lands; opening the library link again would only ask for
    # the login again. Such a paper needs the saved email and password.
    login_in_flow: bool = False
    # Newsletters a new pass signs the person up for again, to be
    # unsubscribed after each renewal and on the daily visit: their
    # names as the paper's newsletter page shows them, and that page.
    # See renewer.unsubscribe_newsletters.
    unsubscribe: tuple[str, ...] = ()
    newsletters_url: str | None = None
    # Extra check after the browser closes; see renewer.VERIFIERS.
    verify: str | None = None
    # How the pass is handed out: "pages" (the paper's own pages, read
    # with the signals above) or "piano" (a window from Piano; piano.py).
    flow: str = "pages"
    # Sign-in pages (see the defaults above).
    code_needed: Signals = CODE_NEEDED
    blocked: Signals = BLOCKED
    login_failed: Signals = LOGIN_FAILED
    sign_in_buttons: str = SIGN_IN_BUTTONS
    skip_buttons: str = SKIP_BUTTONS


PAPERS: dict[str, Paper] = {p.id: p for p in (
    Paper(
        id="nyt", name="The New York Times", short="NYT",
        host=r"(^|\.)nytimes\.com$",
        login_url="https://myaccount.nytimes.com/auth/login",
        home_url="https://www.nytimes.com/",
        renewed=Signals(
            texts=("your pass is active and will expire on",
                   "you've claimed your nytimes pass",
                   "thank you for becoming a subscriber",
                   "you now have unlimited access"),
            urls=(r"purchase-confirmation",),
        ),
        still_active=Signals(
            texts=("already associated with an active new york times "
                   "subscription",),
        ),
        login_needed=Signals(
            texts=("log in or create an account",),
            urls=(r"//myaccount\.nytimes\.com/auth/login",),
        ),
        # The redeem page usually redeems by itself when it loads.
        verify="nyt",
    ),
    Paper(
        id="wsj", name="The Wall Street Journal", short="WSJ",
        host=r"(^|\.)(wsj\.com|dowjones\.com)$",
        login_url="https://www.wsj.com/client/login",
        home_url="https://www.wsj.com/",
        renewed=Signals(
            texts=("redemption successful",
                   "you now have full access to wsj.com",
                   "thank you for subscribing"),
        ),
        still_active=Signals(
            texts=("looks like you already have a subscription",),
            urls=(r"//partner\.wsj\.com/.*/welcome-back",),
        ),
        login_needed=Signals(
            urls=(r"//sso\.accounts\.dowjones\.com/", r"//accounts\.wsj\.com/"),
        ),
        # Enoch Pratt's passes end on a "Create Account" page for the
        # person already signed in: tick "I agree to the Dow Jones Terms
        # of Use...", press REGISTER (seen 2026-12-06).
        redeem_buttons=r"^(redeem|claim|activate|submit|continue|register)\b",
        agree=r"^i agree to the dow jones terms of use",
        # Each new pass turns this daily email back on.
        unsubscribe=("The 10-Point",),
        newsletters_url="https://www.wsj.com/preference-center/newsletters",
    ),
    # The Baltimore Sun (baltimoresun.com, MediaNews Group). Seen
    # 2026-12-10 with an Enoch Pratt card: the library's page
    # (access-medianewsgroup-com.<library proxy>/d/epfl) links to "Online
    # Edition"; access.medianewsgroup.com/login-selection then offers
    # "Yes, sign-in with an account" (a pass for 3 days, on all the
    # person's devices) or anonymous access (24 hours, this browser
    # only: no use here). The sign-in (login.npuserlogin.com) is asked
    # for every time, saved session or not, so the account needs the
    # paper's email and password. After it the browser lands on
    # baltimoresun.com with the pass; a refusal stays on
    # access.medianewsgroup.com (401). The Sun shows no end time, so the
    # next run goes by the library's pass length (72 hours).
    Paper(
        id="sun", name="The Baltimore Sun", short="Sun",
        host=r"(^|\.)(baltimoresun\.com|medianewsgroup\.com"
             r"|npuserlogin\.com)$",
        login_url="https://access.medianewsgroup.com/login"
                  "?connection=mng&continue=%2Faccess-escalation",
        home_url="https://www.baltimoresun.com/",
        renewed=Signals(urls=(r"//www\.baltimoresun\.com/",)),
        still_active=Signals(),
        login_needed=Signals(urls=(r"//login\.npuserlogin\.com/",)),
        redeem_buttons=r"^yes, sign-in with an account$",
        library_links=r"^online edition$",
        login_in_flow=True,
    ),
    # The Baltimore Banner (thebanner.com). Its pass is handed out in a
    # window from Piano, not on pages of its own: see piano.py. The
    # library's promo code (Pratt: PRATT) is read from that window, or
    # from the library link if it ends "#code=...".
    Paper(
        id="banner", name="The Baltimore Banner", short="Banner",
        host=r"(^|\.)(thebanner\.com|thebaltimorebanner\.com)$",
        login_url="https://www.thebanner.com/my-account/",
        home_url="https://www.thebanner.com/",
        renewed=Signals(),
        still_active=Signals(),
        login_needed=Signals(),
        flow="piano",
    ),
)}


def paper(paper_id: str) -> Paper:
    return PAPERS[paper_id]


def choices() -> list[tuple[str, str]]:
    """(id, name) pairs for forms."""
    return [(p.id, p.name) for p in PAPERS.values()]
