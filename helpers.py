"""Renewal-related helpers shared across routes and the scheduler.

Lives in its own module so app.py is just routes + factory. The two
public functions:

  utcnow()           — naive UTC datetime (replaces deprecated datetime.utcnow)
  execute_renewal()  — run one renewal, write the log, schedule next, notify
  execute_keepalive() — daily visit that keeps a paper login fresh
"""
from datetime import datetime, timedelta, timezone

import notify
from extensions import db
from models import LibraryConfig, RenewalLog
from renewer import State, keepalive, renew
from scheduler import schedule_account_renewal


def utcnow() -> datetime:
    """Naive UTC datetime, matching the DB column type."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _record_renewal_log(account, *, success, message, duration_ms,
                        result_url=None, expiration=None):
    """Append one RenewalLog row for this attempt."""
    log = RenewalLog(
        account_id=account.id,
        success=success,
        message=message,
        duration_seconds=int((duration_ms or 0) / 1000),
        result_url=result_url,
        expiration=expiration.replace(tzinfo=None) if expiration else None,
    )
    db.session.add(log)
    db.session.commit()


# When to try again, by outcome (the pass end date wins when known).
STILL_ACTIVE_RECHECK = timedelta(hours=6)  # e.g. WSJ won't renew early
FAILED_RETRY = timedelta(hours=1)
BUSY_RETRY = timedelta(minutes=10)


def next_run(result, account, now):
    """When to run this account's next renewal, given this result."""
    if result.success and result.expiration:
        end = result.expiration.replace(tzinfo=None)
        if end > now:
            return end + timedelta(minutes=1)
    if result.state == State.RENEWED:
        return now + timedelta(hours=account.effective_renewal_interval)
    if result.state == State.ACTIVE:
        return now + STILL_ACTIVE_RECHECK
    if result.state == State.BUSY:
        return now + BUSY_RETRY
    return now + FAILED_RETRY


def execute_renewal(account):
    """Run one renewal end-to-end: browser run → write log → reschedule
    → fire notifications on state transitions.

    Returns the renewer.RenewalResult, or None if the library has no
    redeem link for this account's paper (recorded as a failure)."""
    paper = account.paper
    library = LibraryConfig.query.filter_by(type=account.library_type).first()
    url = library.pass_url(account.newspaper_type) if library else None
    if paper is None or not url:
        msg = (f"No redeem link for {paper.short if paper else '?'} in "
               "this account's library settings.")
        _record_renewal_log(account, success=False, message=msg, duration_ms=0)
        notify.notify_renewal_failed(account.display_name, msg)
        return None

    # Detect transitions (failed → ok, ok → failed) so notifications only
    # fire on state changes — not on every successful renewal.
    previous = (RenewalLog.query.filter_by(account_id=account.id)
                .order_by(RenewalLog.id.desc()).first())
    was_failing = previous is not None and not previous.success

    result = renew(
        paper=paper,
        library_url=url,
        library_user=account.library_username,
        library_pass=account.library_password,
        account_id=account.id,
    )

    now = utcnow()
    if result.state != State.BUSY:
        _record_renewal_log(
            account,
            success=result.success, message=result.message,
            duration_ms=result.duration_ms, result_url=result.final_url,
            expiration=result.expiration,
        )
        account.last_renewal = now
    account.next_renewal = next_run(result, account, now)
    db.session.commit()
    schedule_account_renewal(account)

    if result.state == State.BUSY:
        pass
    elif not result.success:
        notify.notify_renewal_failed(account.display_name, result.message)
    elif was_failing:
        notify.notify_renewal_recovered(account.display_name)

    return result


def execute_keepalive(account):
    """Daily visit to the paper with the saved profile, so the login stays
    fresh. If the paper shows the person is logged out, say so now rather
    than at the next renewal."""
    paper = account.paper
    if paper is None:
        return None
    logged_in = keepalive(paper=paper, account_id=account.id)
    if logged_in is False:
        msg = (f"{paper.short} has logged this person out. Use Log in on "
               "the Accounts page.")
        previous = (RenewalLog.query.filter_by(account_id=account.id)
                    .order_by(RenewalLog.id.desc()).first())
        _record_renewal_log(account, success=False, message=msg,
                            duration_ms=0)
        if previous is None or previous.success:
            notify.notify_renewal_failed(account.display_name, msg)
    return logged_in
