"""SQLAlchemy models — the persistent shape of the app.

Three tables:
- Account            one row per (library card + person) pair
- LibraryConfig      one row per library, with its redeem link per paper
- RenewalLog         one row per renewal attempt, success or failure

Imports `db` from extensions.py so the models can be imported anywhere
without dragging app.py along.
"""
import json
from datetime import datetime, timezone

from extensions import db
from papers import PAPERS
from secrets_at_rest import EncryptedString


def _utcnow() -> datetime:
    """Naive UTC datetime, matching the DB column type. Local copy of the
    helper in app.py to avoid a circular import — DB column defaults are
    evaluated at insert time, so cycle would form."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Account(db.Model):
    """One person's library card + one paper (and that paper's saved
    browser profile and, optionally, login)."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    library_type = db.Column(db.String(50), nullable=False)
    library_username = db.Column(db.String(100), nullable=False)
    library_password = db.Column(EncryptedString(500), nullable=False)
    newspaper_type = db.Column(db.String(20), nullable=False, default='nyt')
    # The person's own login for the paper, so renewals can sign in again
    # by themselves. Optional; encrypted like the library PIN.
    paper_email = db.Column(EncryptedString(500), nullable=True)
    paper_password = db.Column(EncryptedString(500), nullable=True)

    renewal_hours = db.Column(db.Integer, default=24)
    renewal_interval = db.Column(db.Integer, nullable=True)  # Override; inherits from library if null
    active = db.Column(db.Boolean, default=True)
    last_renewal = db.Column(db.DateTime)
    next_renewal = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=_utcnow)
    profile_captured_at = db.Column(db.DateTime, nullable=True)

    @property
    def paper(self):
        return PAPERS.get(self.newspaper_type or 'nyt')

    @property
    def library(self):
        return LibraryConfig.query.filter_by(type=self.library_type).first()

    @property
    def card_number(self) -> str:
        """This account's own card, else the library's default card."""
        if self.library_username:
            return self.library_username
        library = self.library
        return (library.default_card if library else None) or ''

    @property
    def card_pin(self) -> str:
        """The PIN that goes with card_number."""
        if self.library_username:
            return self.library_password or ''
        library = self.library
        return (library.default_pin if library else None) or ''

    @property
    def display_name(self):
        return f"{self.name} ({self.paper.short if self.paper else '?'})"

    @property
    def effective_renewal_interval(self):
        """Account override → library default → 24h fallback."""
        if self.renewal_interval is not None:
            return self.renewal_interval
        library = LibraryConfig.query.filter_by(type=self.library_type, active=True).first()
        if library:
            return library.default_renewal_hours
        return self.renewal_hours or 24


class LibraryConfig(db.Model):
    """A library and its redeem links, one per paper."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    type = db.Column(db.String(50), nullable=False)
    homepage = db.Column(db.String(500))
    nyt_url = db.Column(db.String(500))   # pre-fork; read as pass_urls['nyt']
    pass_urls = db.Column(db.Text)        # JSON {paper id: redeem link}
    default_renewal_hours = db.Column(db.Integer, default=24)
    active = db.Column(db.Boolean, default=True)
    # The household's card for this library, used by every account that
    # doesn't have a card of its own. Encrypted like the accounts' PINs.
    default_card = db.Column(EncryptedString(500), nullable=True)
    default_pin = db.Column(EncryptedString(500), nullable=True)

    def pass_url(self, paper_id: str):
        urls = json.loads(self.pass_urls or '{}')
        if paper_id == 'nyt' and not urls.get('nyt'):
            return self.nyt_url or None
        return urls.get(paper_id) or None

    def set_pass_urls(self, urls: dict) -> None:
        self.pass_urls = json.dumps({k: v.strip() for k, v in urls.items()
                                     if v and v.strip()})
        self.nyt_url = None


class RenewalLog(db.Model):
    """One row per renewal attempt — success or failure."""
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey('account.id'), nullable=False)
    timestamp = db.Column(db.DateTime, default=_utcnow)
    success = db.Column(db.Boolean, nullable=False)
    message = db.Column(db.Text)
    duration_seconds = db.Column(db.Integer)
    result_url = db.Column(db.String(500))
    expiration = db.Column(db.DateTime, nullable=True)
