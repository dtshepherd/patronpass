"""Project paths. Resolves data dirs relative to the project root by default,
overridable via PATRONPASS_DATA_DIR. Works both in-container (project at /app)
and in a venv on the host."""

import os

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get('PATRONPASS_DATA_DIR', os.path.join(PROJECT_ROOT, 'data'))
LOGS_DIR = os.path.join(DATA_DIR, 'logs')
DB_PATH = os.path.join(DATA_DIR, 'patronpass.db')
DEFAULT_DB_URL = f'sqlite:///{DB_PATH}'


def adopt_old_database() -> None:
    """The app was called newspaparr-ng; its database was newspaparr.db.
    Rename it once so an existing install keeps its accounts."""
    old = os.path.join(DATA_DIR, 'newspaparr.db')
    if os.path.exists(old) and not os.path.exists(DB_PATH):
        os.rename(old, DB_PATH)


adopt_old_database()
