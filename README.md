# PatronPass

PatronPass keeps your public library's newspaper passes active by
themselves. Many libraries give cardholders free passes to papers like
**The New York Times** (72 hours) and **The Wall Street Journal**
(3 days). The pass goes onto your own newspaper account, so the papers'
websites **and apps** just work, but it runs out, and renewing it by
hand every few days gets old. PatronPass renews it for you, right as it
ends, for everyone in the household.

It runs as one Docker container on a machine at home.

> **Credit.** PatronPass began as a fork of
> [newspaparr](https://github.com/Pharaoh-Labs/newspaparr) by
> Pharaoh-Labs (MIT), and owes it the idea and much of the groundwork:
> the dashboard, accounts, encrypted library cards, the browser shown
> inside the dashboard, scheduling and alerts. Thank you! PatronPass has
> since grown in its own direction (below) and is not affiliated with
> newspaparr.

## What it does

- **Any redeem-code paper.** NYT and WSJ are built in. Papers are data
  (`papers.py`): the library link signs you in with your card, lands on
  the paper's redeem page, and the pass goes onto your account.
- **Libraries made easy.** Pick a well-known library (San Francisco,
  Los Angeles, Seattle, San José, Palo Alto) to fill in its redeem
  links, or add your own with custom links.
- **Signs in by itself.** Optionally save each person's newspaper email
  and password (stored encrypted). When a paper logs someone out, the
  next renewal signs back in, step by step like a person: email,
  Continue, password, Log in, "Not now" to extras like passkeys.
- **Real Chrome, no tricks.** Renewals drive real Google Chrome with
  each account's own saved profile, typing and clicking through
  Chrome's own keyboard and mouse events. No CAPTCHA solving: if a
  paper emails a sign-in code or shows a "verify you are human" check,
  you get an alert and finish it once in the dashboard.
- **Renews right as the pass ends.** It reads when each pass ends (NYT:
  its account data, to the minute; WSJ: the last day from its account
  data, or the exact time when PatronPass redeemed it). It starts a few
  minutes early and retries every few minutes until the paper hands out
  the new pass. While a pass is still running it checks the paper
  first and skips the library entirely.
- **Checks its work.** A renewal counts only when the paper says so,
  and for NYT only when its account data shows an active pass. "Still
  active" is a normal result, not a failure.
- **A browser inside the dashboard.** For anything only a person can
  do (an emailed code, a bot check, a first login without a saved
  password), open the account's browser from the dashboard. Ctrl+V
  pastes into it.
- **Several people, several papers.** One account per person per
  paper, each with its own browser profile.
- **Alerts.** Failures and recoveries go to your phone or chat through
  [Apprise](https://github.com/caronc/apprise) (ntfy, Telegram,
  Discord, email and about 100 more).

## What you need

- A library card from a library that offers the passes, and an account
  with the paper (free to create).
- A 64-bit Intel/AMD (x86-64) machine with Docker. Google Chrome has no
  ARM build for Linux, so a Raspberry Pi won't do.
- About 1–2 GB of memory while a renewal runs.

## Install

1. Make a folder and save
   [`docker-compose.example.yml`](docker-compose.example.yml) in it as
   `docker-compose.yml`. Set your time zone (`TZ`), and `PUID`/`PGID` to
   your user (`id -u`, `id -g`).
2. Start it:

   ```
   docker compose up -d
   ```

3. Open `http://<your-machine>:1851`.

**Important:** PatronPass has no login of its own, and it holds library
cards and newspaper logins. Don't expose it to the internet as is. Keep
it on your home network, or put it behind a reverse proxy that asks for
a login (below).

Images are published at `ghcr.io/joyjit/patronpass` (x86-64):
`:2.0.0` for a release (recommended), `:latest` for the newest release,
`:edge` for the newest change on `main`.

## First run

1. **Libraries → Add library.** Pick your library to fill in its
   redeem links, or choose *Custom library* and paste the links from
   your library's website (look for the NYT / WSJ pass page; the link
   you click there is the one to use).
2. **Accounts → Add account**, once per person per paper: library card
   and PIN, and optionally the person's newspaper email and password.
3. That's it. The first renewal runs a minute later. Watch **Activity**
   for the result. If there's no saved password, or the paper asks for
   something only a person can do, use the account's key icon to log in
   once in the dashboard's browser, then **Save & close**.

**Accounts** shows each account's state; **Renew now** and **Sign in
now** run them on demand.

## Settings

Set these as environment variables on the container.

| Setting | Default | What it does |
|---|---|---|
| `TZ` | UTC | Time zone for the dashboard and logs |
| `PUID`, `PGID` | 1000 | Owner of the data folder on the host |
| `APPRISE_URLS` | none | Where to send alerts; comma-separated [Apprise URLs](https://github.com/caronc/apprise/wiki) |
| `BEHIND_PROXY` | `false` | `true` behind a reverse proxy (trusts its `X-Forwarded-*` headers) |
| `NOVNC_WS_PATH` | none | Path the dashboard's browser uses through the proxy, e.g. `websockify` |
| `SECRET_KEY` | made on first start | Encryption key for cards and passwords; stored in `data/secret_key` if not set |

## Behind a reverse proxy

Send `/websockify*` to port 6100 and everything else to port 1851, and
set `BEHIND_PROXY=true` and `NOVNC_WS_PATH=websockify`. The container's
ports then only need to be reachable from the proxy, not published on
the host. For example, with [Caddy](https://caddyserver.com) asking
[Authelia](https://www.authelia.com) for a login first:

```
patronpass.example.com {
  forward_auth authelia:9091 {
    uri /api/authz/forward-auth
    copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
  }
  handle /websockify* {
    reverse_proxy patronpass:6100
  }
  handle {
    reverse_proxy patronpass:1851
  }
}
```

## Your data

Everything lives in the mounted `data/` folder: the database (library
cards, PINs and newspaper passwords, encrypted), each account's browser
profile (its newspaper logins), and `secret_key`, the key for the
encrypted parts. Treat the folder like a password file: keep it private
and back it up. Without `secret_key` the stored PINs and passwords
can't be read, and you'd need to enter them again.

## Updating

Change the image tag in `docker-compose.yml` to the new version, then:

```
docker compose pull
docker compose up -d
```

Releases are listed on the
[releases page](https://github.com/joyjit/patronpass/releases).

## Adding a paper or a library

Both are data, not code:

- **A paper** (`papers.py`): its name, address, login page, and what its
  pages say when a pass was added, is still running, or needs a login.
- **A library** (`libraries.py`): its name, homepage and redeem link
  per paper, used to fill in the *Add library* form.

Pull requests with more libraries are welcome. Please only add links
that the library publishes itself.

## Development

```
python3 -m venv --upgrade-deps .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
./dev.sh          # the app on http://localhost:1851
```

The browser tests need Google Chrome installed; they're skipped
without it. Code map:

```
app.py               web routes
renewer.py           one renewal: library sign-in, paper sign-in if needed, redeem, check
signin.py            signing in to a paper with the saved email and password
browser.py           real Chrome over its DevTools connection, with each account's profile
capture_session.py   the browser shown inside the dashboard (Xvfb, x11vnc, websockify)
papers.py            each paper as data
libraries.py         well-known libraries and their redeem links
helpers.py           running a renewal, logging it, scheduling the next one
scheduler.py         the schedule (APScheduler)
secrets_at_rest.py   encryption of cards and passwords
notify.py            alerts (Apprise)
```

**Dependencies.** `requirements.txt` lists what the app needs;
`requirements.lock` pins the exact versions the Docker image installs.
After changing `requirements.txt`, regenerate the lock in a fresh
environment:

```
python3 -m venv --upgrade-deps /tmp/lock
/tmp/lock/bin/pip install -r requirements.txt
/tmp/lock/bin/pip freeze > requirements.lock
```

**Releases.** Every change on `main` is tested and published as
`:edge`. For a release, set `__version__` in `app.py`, commit, and tag
it, e.g. `git tag v2.0.1 && git push origin v2.0.1`. The build checks
that the tag and `__version__` agree, then publishes `:2.0.1`, `:2.0`
and `:latest`.

## License

MIT, like newspaparr: see [LICENSE](LICENSE). Use it only with library
passes you're entitled to, and follow your library's and the papers'
terms.
