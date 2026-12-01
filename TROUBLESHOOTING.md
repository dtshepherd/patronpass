# Troubleshooting

Common problems and how to fix them. For an overview of how a renewal works, see the README.

## Renewal results

Every attempt is in **Activity**; click a row for the full message,
which lists the pages the browser went through.

| Result | What happened | What to do |
|---|---|---|
| Renewed | A new pass was redeemed | Nothing |
| Still active | The pass hasn't run out yet (WSJ won't renew early) | Nothing: PatronPass tries again as it ends |
| No login yet | No saved newspaper password and nobody has logged in | Add the paper's email and password (Edit), or log in once with the key icon |
| Wants a login | The paper logged the person out and there's no saved password | Same as above |
| Sent a code | The paper emailed or texted a sign-in code | Key icon → type the code in the dashboard's browser → Save & close |
| Bot check | The paper showed a "verify you are human" check | Key icon → get past it once → Save & close |
| Didn't accept the email or password | The paper turned the saved login down | Fix it on the account's Edit page, then **Sign in now** |
| Library sign-in didn't work | The library turned down the card or PIN | See *Library sign-in* below |
| Browser problem | Chrome failed | Usually memory: give the container more, and keep `shm_size: 1gb` |
| No clear result | The pages didn't say what happened | The message lists the pages and buttons seen; please open an issue with it |

## The dashboard's browser (key icon)

It streams a Chrome running in the container to your dashboard
(port 6100, or `/websockify` through your proxy).

- **"Connecting…" forever** — port 6100 isn't reachable. Behind a
  reverse proxy, send `/websockify*` to port 6100 (with WebSockets) and
  set `NOVNC_WS_PATH=websockify`.
- **Black screen** — Chrome didn't start. Close it, try again; if it
  keeps happening, check `docker compose logs patronpass`.
- **Can't paste** — press Ctrl+V inside the window (the remote browser's
  own right-click Paste can't see your clipboard), or use the *Type into
  the browser* box above it.
- **Save & close** keeps whatever you did (logins, codes typed) in the
  account's browser profile for the next renewals.

## Library sign-in

"Library sign-in didn't work" is the most common failure. Things to check:

1. **PIN format** — some libraries use the last 4 digits of your phone number, your birthdate (MMDDYY or MMDDYYYY), or a custom PIN you set. Try the same value that works on the library's own website.
2. **The redeem link is current** — libraries occasionally change it. Compare the link under *Libraries* with the one your library's NYT / WSJ page shows today.
3. **Card not yet activated** — newly issued cards sometimes need 24h before EZproxy recognizes them.

## Scheduling

- **Times look hours off** — set `TZ` on the container.
- **When the next try is** — from the pass's end: NYT's account data
  gives it to the minute; for WSJ, the last day from its account data,
  or the exact time when PatronPass redeemed it. The first try is a few
  minutes early, then every few minutes until the new pass comes. With
  no end known, it checks every 6 hours; after a failure, every hour.

## Docker

- **Port 1851 in use** — change the host-side port in `docker-compose.yml` (e.g. `"8080:1851"`).
- **Permission errors on `data/`** — match `PUID` / `PGID` in compose to the owner of the bind-mounted directory.
- **Container restart loop** — `docker compose logs --tail=100 patronpass` to see why. The most common causes are a malformed `APPRISE_URLS` value or a corrupted SQLite file (rare; restore from a backup of `data/`).

## Debug logging

Set `DEBUG_MODE=true` in your compose environment for verbose logging:

```yaml
environment:
  - DEBUG_MODE=true
```

Logs go to stdout (`docker compose logs -f patronpass`) and to `data/logs/`.

## SECRET_KEY and at-rest encryption

Library-card passwords are encrypted with a Fernet key derived from `SECRET_KEY`. If `data/secret_key` is lost or `SECRET_KEY` is rotated, every stored library password becomes unreadable — you'll need to re-enter them. Include `data/secret_key` in any backup of `data/`.

## Inspecting the database

```bash
docker compose exec patronpass python -c "
from app import app
from models import Account
with app.app_context():
    for a in Account.query.all():
        print(f'{a.id}: {a.name} ({a.library.name if a.library else \"-\"})')
"
```

## Getting help

If none of the above fixes it, open an issue at <https://github.com/Pharaoh-Labs/newspaparr/issues> with:

- The Activity-row final state and message
- Relevant lines from `docker compose logs patronpass`
- The version (visible in the dashboard footer)
- Whether you're behind a reverse proxy
