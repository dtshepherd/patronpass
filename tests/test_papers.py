"""Reading renewal pages (made-up pages only), scheduling by outcome,
the account/library forms, and the profile lock."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from papers import PAPERS
from renewer import RenewalResult, State, classify

NYT, WSJ = PAPERS["nyt"], PAPERS["wsj"]


def page(url, text="", buttons=(), password=False, filled=False,
         clicked=False):
    return {"url": url, "title": "t", "text": text, "buttons": list(buttons),
            "password": password, "filled": filled, "clicked": clicked}


# ---------- classify ----------

def test_library_sign_in_page():
    p = page("https://ezproxy.sfpl.org/login?url=x", "Library card",
             ["Log in"], password=True)
    assert classify(NYT, p) == ("library_login", "ezproxy.sfpl.org")


def test_library_form_sent_waits_instead_of_refilling():
    p = page("https://ezproxy.sfpl.org/login", password=True, filled=True)
    assert classify(NYT, p) == ("wait", None)


def test_nyt_renewed_by_address_and_by_wording():
    assert classify(NYT, page(
        "https://www.nytimes.com/subscription/purchase-confirmation"))[0] \
        == "renewed"
    assert classify(NYT, page(
        "https://www.nytimes.com/activate-access/x",
        "Your pass is active and will expire on December 4, 2026"))[0] \
        == "renewed"


def test_nyt_login_page_means_log_in_again():
    p = page("https://myaccount.nytimes.com/auth/login?redirect=x",
             "Log in or create an account", password=True)
    assert classify(NYT, p)[0] == "login"


def test_password_field_on_paper_means_log_in_again():
    p = page("https://www.wsj.com/something", "Sign in", password=True)
    assert classify(WSJ, p)[0] == "login"


def test_wsj_still_active_page_seen_2026_12_01():
    p = page("https://partner.wsj.com/p/1148200010/welcome-back",
             "Welcome Back, J Looks like you already have a subscription...",
             ["OK, LET'S GO"])
    assert classify(WSJ, p)[0] == "active"


def test_wsj_redeem_button_then_success():
    p = page("https://partner.wsj.com/p/1148200010/enter-redemption-code/X",
             "Enter your code", ["Redeem"])
    assert classify(WSJ, p) == ("button", "Redeem")
    assert classify(WSJ, {**p, "clicked": True}) == ("wait", None)
    assert classify(WSJ, page("https://partner.wsj.com/p/1/done",
                              "Redemption successful!"))[0] == "renewed"


def test_success_wording_on_the_library_site_does_not_count():
    p = page("https://sfpl.org/help", "Redemption successful means ...")
    assert classify(WSJ, p) == ("wait", None)


def test_unrelated_buttons_are_left_alone():
    p = page("https://www.nytimes.com/", "Today's paper", ["Subscribe"])
    assert classify(NYT, p) == ("wait", None)


# ---------- scheduling ----------

def _result(state, expiration=None):
    return RenewalResult(state, "m", expiration, None, 0)


def test_next_run_by_outcome():
    from helpers import BUSY_RETRY, FAILED_RETRY, STILL_ACTIVE_RECHECK, next_run
    now = datetime(2026, 12, 1, 12, 0)
    acct = SimpleNamespace(effective_renewal_interval=72)
    end = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    # Known end: start 5 minutes early.
    assert next_run(_result(State.RENEWED, end), acct, now) == \
        datetime(2026, 12, 4, 11, 55)
    # Redeemed, no date from the paper: one pass length, 5 minutes early.
    assert next_run(_result(State.RENEWED), acct, now) == \
        now + timedelta(hours=72) - timedelta(minutes=5)
    assert next_run(_result(State.ACTIVE), acct, now) == now + STILL_ACTIVE_RECHECK
    assert next_run(_result(State.BUSY), acct, now) == now + BUSY_RETRY
    assert next_run(_result(State.SESSION_EXPIRED), acct, now) == now + FAILED_RETRY
    # An end long past is ignored.
    past = datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert next_run(_result(State.ACTIVE, past), acct, now) == \
        now + STILL_ACTIVE_RECHECK


def test_near_the_end_it_retries_every_few_minutes():
    """Pass ends 9:00. Tried at 8:55, WSJ says "still active": try again
    at 8:58, 9:01... until the new pass comes, for up to an hour."""
    from helpers import next_run
    acct = SimpleNamespace(effective_renewal_interval=72)
    end = datetime(2026, 12, 4, 9, 0)
    still = _result(State.ACTIVE)  # WSJ gives no time; the app knows it
    assert next_run(still, acct, datetime(2026, 12, 4, 8, 55), end) == \
        datetime(2026, 12, 4, 8, 58)
    assert next_run(still, acct, datetime(2026, 12, 4, 9, 40), end) == \
        datetime(2026, 12, 4, 9, 43)
    # More than an hour late: the guess was wrong; back to every 6 hours.
    assert next_run(still, acct, datetime(2026, 12, 4, 10, 5), end) == \
        datetime(2026, 12, 4, 16, 5)


def test_end_known_only_as_a_date():
    """WSJ's data says the last day is Dec 3 (no time). Before then, wait
    for the start of that day (New York time); on it, every 30 min."""
    from datetime import date
    from helpers import next_run
    acct = SimpleNamespace(effective_renewal_interval=72)
    r = _result(State.ACTIVE)
    r.end_date = date(2026, 12, 3)
    start_of_day = datetime(2026, 12, 3, 5, 0)  # midnight New York, in UTC
    assert next_run(r, acct, datetime(2026, 12, 1, 22, 0)) == start_of_day
    assert next_run(r, acct, datetime(2026, 12, 3, 14, 0)) == \
        datetime(2026, 12, 3, 14, 30)


# ---------- forms (also covers the upstream "Add account" crash) ----------

def test_add_library_and_wsj_account(app_client, monkeypatch):
    app_mod, client = app_client
    monkeypatch.setattr(app_mod, "schedule_account_renewal", lambda a: None)
    r = client.post("/libraries/add", data={
        "name": "SFPL", "preset": "custom", "homepage": "",
        "default_renewal_hours": 72, "active": "y",
        "url_nyt": "https://ezproxy.sfpl.org/login/nyt",
        "url_wsj": "https://ezproxy.sfpl.org/login?url=https://partner.wsj.com/x",
    })
    assert r.status_code == 302
    r = client.post("/accounts/add", data={
        "name": "Test", "newspaper_type": "wsj", "library_type": "sfpl",
        "library_username": "123", "library_password": "4567",
        # A browser sends the optional override even when it's blank.
        "renewal_interval": "", "active": "y",
    })
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    with app_mod.app.app_context():
        lib = app_mod.LibraryConfig.query.filter_by(name="SFPL").one()
        acct = app_mod.Account.query.filter_by(name="Test").one()
        assert lib.pass_url("wsj").startswith("https://ezproxy.sfpl.org/")
        assert acct.newspaper_type == "wsj"
        assert acct.display_name == "Test (WSJ)"


def test_rejected_form_says_why(app_client):
    _, client = app_client
    r = client.post("/accounts/add", data={
        "name": "X", "newspaper_type": "nyt", "library_type": "sfpl",
        "library_username": "1", "library_password": "2",
        "renewal_interval": "abc"})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Please fix the following" in html
    assert "Renewal Interval Override" in html


def test_each_library_gets_its_own_key(app_client):
    """Accounts find their library by key, so two libraries (from the
    same preset, or custom ones) must never share one."""
    app_mod, client = app_client
    with app_mod.app.app_context():
        before = {lib.type for lib in app_mod.LibraryConfig.query.all()}
    for preset, name in (("sfpl", "SFPL"), ("sfpl", "SFPL again"),
                         ("custom", "My Library"), ("custom", "My Library")):
        r = client.post("/libraries/add", data={
            "preset": preset, "name": name, "default_renewal_hours": 72,
            "url_nyt": "https://example.org/nyt"})
        assert r.status_code == 302
    with app_mod.app.app_context():
        keys = [lib.type for lib in app_mod.LibraryConfig.query.all()
                if lib.type not in before]
    assert len(keys) == len(set(keys)) == 4
    assert {k.split("-")[0] for k in keys if "my" not in k} == {"sfpl"}
    assert "my-library" in keys or "my-library-2" in keys


def test_add_library_page_lists_known_libraries(app_client):
    _, client = app_client
    html = client.get("/libraries/add").get_data(as_text=True)
    assert "San Francisco Public Library" in html
    assert "ezproxy.sfpl.org/login/nyt" in html
    assert "Custom library" in html


def test_old_nyt_url_still_read():
    from models import LibraryConfig
    lib = LibraryConfig(name="x", type="x", nyt_url="https://old/nyt")
    assert lib.pass_url("nyt") == "https://old/nyt"
    assert lib.pass_url("wsj") is None
    lib.set_pass_urls({"nyt": " https://new/nyt ", "wsj": ""})
    assert lib.pass_url("nyt") == "https://new/nyt"
    assert lib.pass_url("wsj") is None


# ---------- profile lock ----------

def test_profile_lock_keeps_runs_apart(tmp_path, monkeypatch):
    import browser
    import capture_session
    monkeypatch.setattr(capture_session, "PROFILES_DIR", str(tmp_path))
    with browser.profile_lock(7):
        with pytest.raises(browser.Busy):
            with browser.profile_lock(7):
                pass
        with browser.profile_lock(8):  # other accounts are free
            pass
    with browser.profile_lock(7):  # released after use
        pass


def test_paper_login_saved_kept_and_forgotten(app_client, monkeypatch):
    app_mod, client = app_client
    monkeypatch.setattr(app_mod, "schedule_account_renewal", lambda a: None)
    monkeypatch.setattr(app_mod, "cancel_account_renewal", lambda i: None)
    client.post("/libraries/add", data={
        "preset": "custom", "name": "Login Lib",
        "default_renewal_hours": 72, "url_nyt": "https://x/nyt",
        "active": "y"})
    with app_mod.app.app_context():
        key = app_mod.LibraryConfig.query.filter_by(name="Login Lib").one().type
    base = {"name": "Signer", "library_type": key,
            "library_username": "1", "library_password": "",
            "renewal_interval": "", "active": "y"}
    r = client.post("/accounts/add", data={
        **base, "newspaper_type": "nyt", "library_password": "2",
        "paper_email": " me@example.com ", "paper_password": "pw1"})
    assert r.status_code == 302

    def saved():
        with app_mod.app.app_context():
            a = app_mod.Account.query.filter_by(name="Signer").one()
            raw = app_mod.db.session.execute(app_mod.db.text(
                "SELECT paper_password FROM account WHERE id = :i"),
                {"i": a.id}).scalar()
            return a.id, a.paper_email, a.paper_password, raw

    acct_id, email, pw, raw = saved()
    assert (email, pw) == ("me@example.com", "pw1")
    assert raw and raw != "pw1"  # encrypted in the database

    # Edit with the password box blank keeps the saved password.
    client.post(f"/accounts/{acct_id}/edit", data={
        **base, "paper_email": "new@example.com", "paper_password": ""})
    assert saved()[1:3] == ("new@example.com", "pw1")

    client.post(f"/accounts/{acct_id}/edit", data={
        **base, "paper_email": "new@example.com",
        "forget_paper_login": "y"})
    assert saved()[1:3] == (None, None)


def test_new_account_renews_soon_and_edit_keeps_schedule(app_client,
                                                         monkeypatch):
    from datetime import datetime, timedelta
    app_mod, client = app_client
    monkeypatch.setattr(app_mod, "schedule_account_renewal", lambda a: None)
    monkeypatch.setattr(app_mod, "cancel_account_renewal", lambda i: None)
    client.post("/libraries/add", data={
        "preset": "custom", "name": "Sched Lib", "active": "y",
        "default_renewal_hours": 72, "url_nyt": "https://x/nyt"})
    with app_mod.app.app_context():
        key = app_mod.LibraryConfig.query.filter_by(name="Sched Lib").one().type
    form = {"name": "Soon", "library_type": key, "library_username": "1",
            "library_password": "2", "renewal_interval": "", "active": "y"}
    client.post("/accounts/add", data={**form, "newspaper_type": "nyt"})
    with app_mod.app.app_context():
        a = app_mod.Account.query.filter_by(name="Soon").one()
        assert a.next_renewal - app_mod.utcnow() < timedelta(minutes=2)
        pass_end = datetime(2030, 1, 1, 9, 0)
        a.next_renewal = pass_end  # as if a renewal read the pass's end
        app_mod.db.session.commit()
        acct_id = a.id
    client.post(f"/accounts/{acct_id}/edit", data={**form, "name": "Soon2"})
    with app_mod.app.app_context():
        assert app_mod.Account.query.get(acct_id).next_renewal == pass_end


def test_redeem_waits_for_the_page_to_fill_the_code():
    """NYT puts the library's code into its box a moment after loading;
    pressing REDEEM before that sends a blank code."""
    url = "https://www.nytimes.com/subscription/redeem/all-access?gift_code=x"
    p = page(url, "Redeem your code", ["REDEEM"])
    assert classify(NYT, {**p, "unfilled": [True]}) == ("wait", None)
    assert classify(NYT, {**p, "ready": False}) == ("wait", None)
    assert classify(NYT, {**p, "unfilled": [False], "ready": True}) == \
        ("button", "REDEEM")
