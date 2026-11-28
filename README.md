<img src="https://avatars3.githubusercontent.com/u/29313215?v=3&s=200" align="right">

Pirates Online Classic
=================================================
The official website for Pirates Online Classic, the fan revival of Disney's Pirates of the Caribbean Online:
accounts, the play token the game signs in with, news, server status, name approvals and staff tools.

## Running it

Python 3.9 or newer.

```bash
python3 -m pip install -r requirements-dev.txt
```

```bash
python3 application.py --config=config/config_development.json
```

The site listens on `tornado.port` (8888 by default). Secrets go in `config/local.json`, which is git-ignored
and merged over whichever config you start with; copy `config/local.example.json` to make one:

| Key | What |
|---|---|
| `tornado.cookie_secret` | Signs session cookies. Long and random, and never committed. |
| `game.account_server_secret` | Shared with the game, see below. |
| `mail.*` | SMTP for verification and password reset emails. With `mail.enabled` off they're logged instead. |
| `site.url` | The site's public address, used in emailed links. |
| `site.downloads.{windows,mac,linux}` | `{"url", "version", "size", "sha256"}` for the download page; defaults link to the latest public launcher release. Missing entries show "Coming soon". |

Data lives in a SQLite database at `database.path` (`data/website.db`); each section of the site adds its tables
with migrations on start up.

## Tests

```bash
python3 -m pytest -q
```

## Connecting the game

The site is the game's account server. In the game's `config/server.prc`:

```
accountdb-type remote
account-server-endpoint https://<site>/api/csm/
account-server-secret <the same value as game.account_server_secret>
want-rpc-server #t
rpc-port 6484
rpc-whitelist-ip <the website's address>
```

* Players sign in to the site and get a play token from `/play`. It's what the game client reads from `POC_TOKEN`,
  and the game's UberDOG decrypts it with the shared secret. Tokens last 30 minutes.
* Typed pirate names are sent to `/api/csm/names/...` and wait in the staff name queue at `/staff/names`.
* The site polls the UberDOG's RPC server at `game.rpc_url` (`http://<host>:6484/PRPC2`) every 30 seconds for
  `/status`, `/api/status` and the home page.

## Production

`config/config_production.json` turns on secure cookies, `X-Forwarded-*` headers (run it behind a TLS reverse
proxy), email verification, mail and file logging. Before launch:

* set a fresh `tornado.cookie_secret` and `game.account_server_secret` in `config/local.json`,
* set `site.url` to the real address and fill in `mail.*`,
* publish launcher 2.1.0 before deploying the download links and 2.1.0
  minimum launcher version; older launchers cannot read GitHub release manifests,
* publish a game `vMAJOR.MINOR.PATCH` tag with the updated game build workflow;
  the launcher's manifest URLs then follow the latest published GitHub Release,
* have the team review the draft `/rules`, `/terms` and `/privacy` pages,
* make the first admin by setting their `access_level` to 600 in the `users` table.

The launcher repository's tagged workflow publishes the three platform assets to
the public `PiratesOnlineClassic/releases` repository. The configured download
links follow its latest release and return 404 until the first release is published.
Avoid publishing unrelated releases there as latest. `config/local.json` can override
the links if a different distribution host is needed.

## Layout

| Path | What |
|---|---|
| `pirates/pages/` | One module per section, each registering its pages and tables when imported |
| `pirates/db.py`, `pirates/security.py`, `pirates/page.py` | The database, passwords and tokens, and the base handler |
| `pirates/game_cluster.py` | The game status poller and RPC client |
| `templates/`, `static/` | Pages, styles and scripts; shared components are documented at the top of `static/css/main.css`, and `/styleguide` shows them all (debug mode or staff) |

<hr/>

All info/code provided in this repository is confidential to Pirates Online Classic Team.
