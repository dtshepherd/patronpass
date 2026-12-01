"""NYT account check: nyt_pass_status() asks NYT's account data about the
library pass; _verify_nyt() combines that with what the pages said."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, call, patch

from renewer import (RenewalResult, State, _VERIFY_RETRY_DELAYS, _verify_nyt,
                     nyt_pass_status)

COOKIES = [{"name": "k", "value": "v", "domain": ".nytimes.com"}]


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(user_type="lgn", ada_end=None):
    subs = [] if ada_end is None else [{"bundleType": "ADA", "endDate": ada_end}]
    return {"user": {"type": user_type, "subInfo": {"subscriptions": subs}}}


def _resp(payload):
    r = MagicMock()
    r.json.return_value = payload
    return r


def _serve(*payloads):
    """Patch httpx.Client so each GET returns the next payload."""
    it = iter(payloads)
    p = patch("renewer.httpx.Client")
    cls = p.start()
    cls.return_value.__enter__.return_value.get.side_effect = \
        lambda _url: _resp(next(it))
    return p


@patch("renewer.time.sleep")
def test_active_on_first_try(sleep):
    end = _now() + timedelta(days=3)
    p = _serve(_payload(ada_end=_iso(end)))
    try:
        status, got = nyt_pass_status(COOKIES)
    finally:
        p.stop()
    assert status == "active" and abs((got - end).total_seconds()) < 1
    sleep.assert_not_called()


@patch("renewer.time.sleep")
def test_old_date_then_new_date_retries(sleep):
    p = _serve(_payload(ada_end=_iso(_now() - timedelta(days=1))),
               _payload(ada_end=_iso(_now() + timedelta(days=3))))
    try:
        status, _ = nyt_pass_status(COOKIES)
    finally:
        p.stop()
    assert status == "active"
    sleep.assert_called_once_with(_VERIFY_RETRY_DELAYS[0])


@patch("renewer.time.sleep")
def test_always_old_date_is_unknown_not_a_guess(sleep):
    old = _payload(ada_end=_iso(_now() - timedelta(days=1)))
    p = _serve(*[old] * (1 + len(_VERIFY_RETRY_DELAYS)))
    try:
        status, end = nyt_pass_status(COOKIES)
    finally:
        p.stop()
    assert (status, end) == ("unknown", None)
    assert sleep.call_args_list == [call(d) for d in _VERIFY_RETRY_DELAYS]


def test_logged_out_and_no_pass():
    p = _serve(_payload(user_type="anon"), _payload(ada_end=None))
    try:
        assert nyt_pass_status(COOKIES, retries=())[0] == "logged_out"
        assert nyt_pass_status(COOKIES, retries=())[0] == "no_pass"
    finally:
        p.stop()


def test_no_saved_login_is_unknown():
    assert nyt_pass_status([]) == ("unknown", None)
    # Cookies for other sites don't count.
    other = [{"name": "k", "value": "v", "domain": ".wsj.com"}]
    assert nyt_pass_status(other) == ("unknown", None)


def _page_said(state):
    return RenewalResult(state, "NYT pass redeemed", None, "https://x", 0)


def test_verify_adds_real_end_date():
    end = _now() + timedelta(days=3)
    with patch("renewer.nyt_pass_status", return_value=("active", end)):
        r = _verify_nyt(COOKIES, _page_said(State.RENEWED), started=_now())
    assert r.state == State.RENEWED and r.expiration == end


def test_verify_rescues_an_unclear_page_when_pass_is_active():
    end = _now() + timedelta(days=3)
    with patch("renewer.nyt_pass_status", return_value=("active", end)):
        r = _verify_nyt(COOKIES, _page_said(State.UNEXPECTED), started=_now())
    assert r.state == State.ACTIVE and r.success


def test_verify_catches_a_page_that_lied():
    with patch("renewer.nyt_pass_status", return_value=("no_pass", None)):
        r = _verify_nyt(COOKIES, _page_said(State.RENEWED), started=_now())
    assert r.state == State.UNEXPECTED and not r.success


def test_verify_unknown_keeps_page_result():
    prov = _page_said(State.RENEWED)
    with patch("renewer.nyt_pass_status", return_value=("unknown", None)):
        assert _verify_nyt(COOKIES, prov, started=_now()) is prov


class _Tab:
    """Just enough of browser.Tab for the prechecks."""
    def __init__(self, page_text=""):
        self.page_text = page_text

    def cookies(self):
        return COOKIES

    def go(self, url):
        pass

    def js(self, expression):
        return self.page_text


def test_precheck_stops_when_pass_still_running():
    from renewer import _precheck_nyt
    end = _now() + timedelta(days=2)
    with patch("renewer.nyt_pass_status", return_value=("active", end)):
        r, _ = _precheck_nyt(_Tab(), started=_now())
    assert r.state == State.ACTIVE and r.expiration == end


def test_precheck_goes_ahead_otherwise():
    from renewer import _precheck_nyt
    for status in ("no_pass", "logged_out", "unknown"):
        with patch("renewer.nyt_pass_status", return_value=(status, None)):
            assert _precheck_nyt(_Tab(), started=_now()) == (None, None)


def _wsj(day):
    import json
    return _Tab(json.dumps({"subscriptions": {"data": [
        {"expirationDate": day.strftime("%m/%d/%Y"), "created": "x"}]}}))


@patch("renewer.time.sleep")
def test_wsj_precheck_by_last_day(_sleep):
    import pytz
    from renewer import _precheck_wsj
    today = datetime.now(pytz.timezone("America/New_York")).date()
    later = today + timedelta(days=2)
    r, end = _precheck_wsj(_wsj(later), started=_now())
    assert r.state == State.ACTIVE and r.end_date == later == end
    # On the last day (or after) go ahead, passing the date on.
    assert _precheck_wsj(_wsj(today), started=_now()) == (None, today)
    # Unreadable: go ahead.
    assert _precheck_wsj(_Tab("<html>"), started=_now()) == (None, None)
