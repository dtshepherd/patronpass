"""WTForms classes for the account and library editors."""
from flask_wtf import FlaskForm
from wtforms import (BooleanField, IntegerField, PasswordField, SelectField,
                     StringField)
from wtforms.validators import DataRequired, NumberRange, Optional

from libraries import choices as library_choices
from papers import PAPERS, choices as paper_choices


class AccountForm(FlaskForm):
    """New-account form: one person + one paper. library_password is
    required.

    The paper's email and password are optional: with them, renewals sign
    in again by themselves when the paper logs the person out. Without
    them, the person logs in once in the dashboard's embedded browser."""
    name = StringField('Account Name', validators=[DataRequired()])
    newspaper_type = SelectField('Newspaper', choices=paper_choices())
    library_type = SelectField('Library Type', choices=[])
    library_username = StringField('Library Card Number', validators=[])
    # Optional: some libraries (Enoch Pratt) ask for the card number only.
    library_password = PasswordField('Library Password/PIN (if the library asks for one)', validators=[])
    paper_email = StringField('Newspaper Email or Username')
    paper_password = PasswordField('Newspaper Password', validators=[])
    # Blank means "use the library's default".
    renewal_interval = IntegerField('Renewal Interval Override (hours)',
                                    validators=[Optional(), NumberRange(min=1)])
    active = BooleanField('Active', default=True)


class EditAccountForm(FlaskForm):
    """Edit-account form. library_password and paper_password are
    OPTIONAL — leaving one blank keeps the saved encrypted value.
    The paper can't change: the saved login belongs to it."""
    name = StringField('Account Name', validators=[DataRequired()])
    library_type = SelectField('Library Type', choices=[])
    library_username = StringField('Library Card Number', validators=[])
    library_password = PasswordField('Library Password/PIN', validators=[])
    paper_email = StringField('Newspaper Email or Username')
    paper_password = PasswordField('Newspaper Password', validators=[])
    forget_paper_login = BooleanField('Forget the saved newspaper login')
    # Blank means "use the library's default".
    renewal_interval = IntegerField('Renewal Interval Override (hours)',
                                    validators=[Optional(), NumberRange(min=1)])
    active = BooleanField('Active', default=True)


class LibraryForm(FlaskForm):
    """Library configuration: a redeem link per paper (fields url_<paper>,
    added below) and a couple of defaults.

    `preset` only pre-fills the form (in the browser) when adding a
    library; every field stays editable."""
    preset = SelectField('Start from', choices=library_choices(),
                         default='custom', validate_choice=False)
    name = StringField('Library Name', validators=[DataRequired()])
    homepage = StringField(
        'Library Homepage (optional)',
        description='Main library website URL for linking',
    )
    # Used by accounts that have no card of their own.
    default_card = StringField('Library Card Number')
    default_pin = PasswordField('Library Password/PIN (if the library asks for one)')
    default_renewal_hours = IntegerField(
        'Default Renewal Hours',
        validators=[NumberRange(min=1, max=168)],
        default=72,
        description='How long a pass lasts; also the retry interval '
                    'after a failed renewal',
    )
    active = BooleanField('Active', default=True)

    def paper_fields(self):
        return [getattr(self, f'url_{p}') for p in PAPERS]


for _p in PAPERS.values():
    setattr(LibraryForm, f'url_{_p.id}', StringField(
        f'{_p.name} redeem link',
        description=f"The library's link for {_p.short} (leave empty if "
                    "this library doesn't offer it)"))
