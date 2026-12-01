"""Reading sign-in pages (signin.classify) with made-up pages."""
from papers import PAPERS
from signin import classify

NYT = PAPERS["nyt"]
WSJ = PAPERS["wsj"]


def _snap(url, text="", **kw):
    return {"url": url, "text": text, "ready": True, **kw}


def test_email_then_password_pages():
    url = "https://myaccount.nytimes.com/auth/enter-email"
    assert classify(NYT, _snap(url, "Log in or create an account",
                               email=True))[0] == "email"
    assert classify(NYT, _snap(url, "Log in", email=True,
                               password=True))[0] == "password"


def test_wsj_page_offering_a_passcode_is_not_a_code_request():
    url = "https://sso.accounts.dowjones.com/login-page"
    text = "Sign In Email or username Continue Send One-Time Passcode"
    assert classify(WSJ, _snap(url, text, email=True))[0] == "email"


def test_code_request():
    url = "https://myaccount.nytimes.com/auth/verify"
    text = "Check your inbox. Enter the code we sent to you."
    assert classify(NYT, _snap(url, text))[0] == "code"


def test_bot_check_by_text_or_frame():
    url = "https://www.wsj.com/"
    assert classify(WSJ, _snap(url, "Press & Hold to confirm"))[0] == \
        "blocked"
    frame = "https://geo.captcha-delivery.com/captcha/?x=1"
    assert classify(WSJ, _snap(url, "", frames=[frame]))[0] == "blocked"


def test_wrong_password():
    url = "https://myaccount.nytimes.com/auth/login"
    text = "The password you entered is incorrect"
    assert classify(NYT, _snap(url, text, password=True))[0] == "failed"


def test_signed_in_only_once_off_the_login_page():
    assert classify(NYT, _snap("https://www.nytimes.com/",
                               "Today's paper"))[0] == "signed_in"
    still_loading = _snap("https://www.nytimes.com/", "", ready=False)
    assert classify(NYT, still_loading)[0] == "wait"
    login = _snap("https://myaccount.nytimes.com/auth/login", "")
    assert classify(NYT, login)[0] == "wait"



def test_passkey_offer_after_password_is_declined():
    url = "https://sso.accounts.dowjones.com/login-page?client=x"
    text = "Sign in faster on this device. Create Passkey Not now"
    snap = _snap(url, text, buttons=["Create Passkey", "Not now"])
    assert classify(WSJ, snap) == ("skip", "Not now")


def test_not_now_off_the_sign_in_pages_is_ignored():
    snap = _snap("https://www.wsj.com/", "Cookies? Not now",
                 buttons=["Not now"])
    assert classify(WSJ, snap)[0] == "signed_in"
