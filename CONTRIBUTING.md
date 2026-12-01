# Contributing to PatronPass

PRs and issues welcome. This file is short on purpose — read the README for what the project does, then come back for the workflow.

## Reporting issues

Before opening one, check if it's already filed. When you do open one, include:

- The Activity-row final state from the dashboard (`RENEWED`, `LIBRARY_AUTH_FAILED`, etc.)
- Relevant `docker compose logs patronpass` output
- The version (footer of the dashboard) and how you're running it (Docker, behind a reverse proxy, etc.)
- Steps to reproduce, if applicable

For NYT-side flow regressions (NYT changes their HTML and the renewal stops detecting success), include the final URL and a snippet of the response if you can capture it.

## Submitting code

```bash
git clone git@github.com:joyjit/patronpass.git
cd patronpass
git checkout -b fix/short-description
# …make changes…
git commit -m "fix: short description"
git push origin fix/short-description
# …open a PR against main…
```

Conventional-commit-ish prefixes (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`) are appreciated but not enforced.

Keep PRs focused. One logical change per PR is much easier to review than a grab bag.

## Local development

```bash
./dev.sh
```

Creates a `.venv` on first run and starts gunicorn with `--reload` on `:1851`. Needs Python 3.13.

If you're editing Tailwind classes:

```bash
./scripts/build-css.sh
```

Rebuilds `static/css/app.css`. The script auto-fetches the standalone tailwindcss binary on first run (no npm).

## Testing

```bash
pip install -r requirements-dev.txt
pytest tests/ -v
```

Tests cover page reading, sign-in, scheduling, encryption, routes, and whole renewals in real Chrome against a made-up library and paper (skipped without Chrome). Add tests when you fix a bug or add a non-trivial code path. Tests against the real NYT/WSJ need a library card and aren't part of CI.

## Architecture

See the code map in the README's **Development** section. The short version:

- `app.py` is Flask routes only
- `renewer.py` runs one renewal in Chrome: library sign-in, paper sign-in if needed, redeem, check
- `capture_session.py` runs Xvfb + Chrome + x11vnc + websockify for the in-dashboard login
- `browser.py` runs real Chrome over DevTools with an account's saved profile; `signin.py` signs in to a paper
- `secrets_at_rest.py` Fernet-encrypts library PINs and paper passwords with a `SECRET_KEY`-derived key
- `scheduler.py` / `helpers.py` wrap APScheduler
- `models.py` / `forms.py` / `extensions.py` are SQLAlchemy / WTForms

PatronPass drives real Chrome over the DevTools protocol (no Selenium or Playwright) for renewals and paper sign-ins. It does not solve CAPTCHAs: when a paper shows one, the person finishes in the in-dashboard browser.

## Style

- Python 3.13, PEP 8, type hints where they help
- Keep diffs minimal; don't reformat surrounding code in a feature PR
- No new dependencies without a clear reason — the runtime image is small on purpose

## Code of conduct

Be respectful. Assume good faith. We're a small project; one toxic interaction is one too many.
