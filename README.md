<img src="https://avatars3.githubusercontent.com/u/29313215?v=3&s=200" align="right">

Pirates Online Classic
=================================================
The official website for Pirates Online Classic, the fan revival of Disney's Pirates of the Caribbean Online:
accounts, game sign-in, news, server status, name approvals and staff tools.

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
| `game.admin_rpc_mode` | `legacy` by default, or `signed` after both services and the updater are prepared; see [Administration](#administration). |
| `game.broadcast_secret` / `game.kick_secret` | Separate, random game RPC credentials for announcements and kicks; see [Administration](#administration). |
| `mail.*` | Resend or SMTP for account emails. With `mail.enabled` off they're logged instead. |
| `site.url` | The site's public address, used in emailed links. |
| `site.downloads.{windows,mac,linux}` | `{"url", "version", "size", "sha256"}` for the download page; defaults link to the latest public launcher release (Windows ZIP, macOS ZIP, Linux AppImage). Linux also accepts `deb_url` for a Debian / Ubuntu installer once published. Missing entries show "Coming soon". |
| `ios.registration` | Lets signed-in players register one iPhone each for the Ad Hoc build: `issuer_id`, `key_id` and `private_key` (the `.p8` contents) of an App Store Connect API key with the Developer role or higher, `github_token` (fine-grained, Actions read and write on `github_repository`), `github_repository`, optional `resign_workflow` (`resign-ios.yml`), `resign_ref` (`ios`) and `max_devices` (100, Apple's yearly iPhone limit). |

Publish the matching launcher assets before deploying download-link changes;
GitHub's latest-release links return 404 until those assets are available.

Data lives in a SQLite database at `database.path` (`data/website.db`); each section of the site adds its tables
with migrations on start up.

## Account email with Resend

The site sends verification, password reset and account-change notices with
branded HTML and plain-text alternatives. To enable Resend:

1. Add and verify your sending domain in [Resend](https://resend.com/docs/dashboard/domains/introduction)
   using its DNS instructions. The sender below must use that verified domain.
   Disable click tracking for security links.
2. Add the following `mail` section to the existing, git-ignored `config/local.json`,
   preserving its other secrets. Use your actual Resend key and verified sender:

   ```json
   "mail": {
       "enabled": true,
       "provider": "resend",
       "resend_api_key": "YOUR_RESEND_API_KEY",
       "from_address": "Pirates Online Classic <noreply@piratesclassic.online>"
   }
   ```

   This is a JSON fragment, not a complete file. Never commit the key or post it
   in chat. Restrict the file to the website service account and administrators.
   Alternatively, set `RESEND_API_KEY` in the website service's environment; it
   takes precedence over `mail.resend_api_key`.
3. Ensure `site.url` is the public HTTPS address, restart the website service,
   then register or request a reset for an address you control. Check the inbox,
   spam folder, Resend dashboard and website logs. Provider acceptance does not
   guarantee inbox delivery. Account pages intentionally give the same response
   for password resets regardless of whether an account exists.

Existing SMTP installations remain supported: omit `mail.provider` or set it to
`smtp` and configure `mail.host`, `mail.port`, `mail.username`, `mail.password`
and `mail.use_tls`/`mail.use_ssl`. Until Resend is configured, production keeps
its existing SMTP behavior. When mail is disabled, message contents including
one-use links are logged; only use that mode for local development.

## Tests

```bash
python3 -m pytest -q
```

GitHub Actions runs them on every push. Pushing a version tag such as `v1.0.0`
also publishes a GitHub Release once the tests pass.

To include the client-to-website crash-report integration test, set
`POC_CRASH_CLIENT_REPO` to the game checkout and run
`python3 -m unittest tests.test_client_crashes`.

## Connecting the game

The site is the game's account server. In the game's `config/server.prc`:

```
accountdb-type remote
account-server-endpoint https://<site>/api/csm/
account-server-secret <the same value as game.account_server_secret>
want-rpc-server #t
rpc-hostname <private-interface-reachable-by-the-website>
rpc-port 6484
rpc-whitelist-ip <the website's address>
```

* Players sign in to the launcher, which passes their username as `POC_USERNAME`
  and the separate website-issued token as `POC_TOKEN`. UberDOG signs a JSON POST
  containing both to `/api/csm/auth/verify`. Its signature covers the timestamp,
  a newline and the exact request body. The website checks its stored token hash,
  30-minute expiry, matching username, current ban/verification state and access.
  Tokens may be reused until expiry, but account changes revoke them. Neither
  tokens nor the shared secret should be logged. Deploy the matching launcher,
  client and UberDOG alongside this endpoint; old token-as-username clients
  cannot authenticate. Use HTTPS with certificate verification for this endpoint
  and protect the client-agent connection carrying the bearer token.
* Typed pirate names are sent to `/api/csm/names/...` and wait in the staff name queue at `/staff/names`.
* The site polls the UberDOG's RPC server at `game.rpc_url` (`http://<host>:6484/PRPC2`) every 30 seconds for
  `/status`, `/api/status` and the home page.
  Online requires at least one live AI district, not just a running UberDOG.
  AI heartbeats run every 15 seconds and expire in UberDOG after 60 seconds.
  Expired website caches are unavailable. A website on another host cannot reach
  the default `rpc-hostname 127.0.0.1`: bind to a reachable private interface or
  use a tunnel, allow the website's source IP and firewall the RPC port.
  Each poll also calls `gameStats.getStats` for anonymous live statistics (pirates
  per island, ships, enemies, events, guilds, accounts, peak and uptime), shown on
  `/status` and under `stats` in `/api/status`. A game without that method, or a
  failed call, leaves `stats` as `null` and the district status unchanged.
* `/api/launcher/info` includes up to five published news posts. A news database
  or import failure is logged and returns `news: null` instead of an empty list.
* Python errors that terminate the compiled client are submitted to `/api/client/crashes`
  without account credentials, including a bounded traceback and platform, Python and
  client versions. Source checkouts do not initialize crash reporting. The endpoint
  accepts JSON without a login because play tokens expire during long sessions;
  submissions are untrusted and limited to 60 per IP per hour. Deploy this
  website endpoint before clients that use it. Administrators can review reports
  at `/staff/crashes`; reports are removed after 90 days (the cleanup runs at
  startup and daily), or sooner when the 5,000-report limit is exceeded.
  Tracebacks may contain sensitive
  error details even though the client redacts known credentials.

## Administration

The existing staff dashboard is at `/staff`. Only accounts with access level
**600** can open `/staff/admin`, use its additional aggregate website/game
analytics, or submit system-message, kick and holiday controls. Moderators
retain their existing staff tools. Every request checks the current database
access level and ban state; browser mutations require Tornado's CSRF token and
an explicit confirmation. An administrator may promote a lower-level account
through `/staff/users`; that action is recorded in its account audit. For the
first administrator, back up the website database, positively identify the
account by ID, and change only that row's `users.access_level` to `600` using a
controlled SQLite operation. Direct database changes bypass the UI audit and
must be recorded separately. Existing sessions are checked against the current
account on each request.

The dashboard derives its counts from existing website records and the cached
game status. Unexpired website sessions are not online game players. Website
registration days use UTC; the game's today/peak/creation counters are
game-reported snapshots and reset on UberDOG restart. Missing, stale or offline
game statistics are shown as unavailable, not zero.

The `/staff#holidays` section describes each game holiday, its configured
schedule and the latest reported state in each district. Missing district
reports are unknown, not inactive. Administrators can request a start for
1–8,760 hours (24 by default) or a stop; these actions require confirmation and
are recorded in the staff audit. The request is sent to currently connected
districts, but their acceptance is not acknowledged. Check the refreshed
district reports before retrying. Starting an already-active holiday does not
extend it; stopping an active scheduled holiday suppresses it until that
scheduled window ends. Manual changes are not persisted across district
restarts and do not automatically reach districts joining later. The game may
start a holiday again in a later scheduled window. Some legacy events may only
announce an event or have incomplete gameplay.

Game controls default to `game.admin_rpc_mode: "legacy"` when no signing
secrets are configured. They use the existing IP-whitelisted `cluster` and
`newsManager` methods,
so either the website or game can be upgraded first. **The whitelist is not
authentication:** any whitelisted host can issue these actions. Keep
`game.rpc_url` private behind a firewall and VPN or TLS tunnel; RPC itself
does not provide TLS. The dashboard warns while legacy mode is in use.

To opt into signing without breaking a staggered rollout:

1. Deploy both compatible website and game changes in legacy mode. Generate
   **two different** random secrets of at least 32 UTF-8 bytes, for example
   with `python3 -c 'import secrets; print(secrets.token_hex(32))'`. Never
   reuse the account-server or cookie secret.
2. On the game host, save them in separate protected files, set
   `rpc-broadcast-secret-file` and `rpc-kick-secret-file` in the private PRC,
   and restart UberDOG. Keep legacy RPC enabled during this transition. The
   game service must read both files; grant other announcement senders access
   only to the broadcast credential where possible.
3. Set `game.admin_rpc_mode` to `"signed"` and set `game.broadcast_secret`
   and `game.kick_secret` to the corresponding values in the website's private
   `config/local.json`; restart the website and verify the signed controls.
   Signed mode never falls back to legacy if a secret is absent, invalid,
   rejected or the game is old/unavailable. In legacy mode, **any configured
   secret disables all game controls** until the mode is corrected or the secrets
   are removed, rather than silently sending unsigned requests.
4. Configure and verify the signed update sender before optionally disabling
   legacy game RPC. Follow the exact updater settings and ordering in the
   game's `docs/deployment.md`. Merely setting secrets does not disable legacy
   RPC on the game: whitelisted hosts can still use it until signed-only mode
   is explicitly enabled.

For signed holiday controls, deploy the compatible website and game first, then
generate a **third**, distinct random secret (at least 32 UTF-8 bytes). Save it
in a protected game-host file configured as `rpc-holiday-secret-file`, set
`game.holiday_secret` to the same value in the website's private
`config/local.json`, and restart UberDOG and the website. `rpc-holiday-secret`
in a private PRC is also supported, with the file taking precedence. A missing,
short, reused or mismatched holiday secret disables signed holiday actions
without affecting the signed broadcast or kick credentials. On the updated
game, signed-only mode also rejects the old unsigned `newsManager.startHoliday`
and `newsManager.stopHoliday` methods; migrate other holiday-control clients
before enabling it. An already signed-only game needs the new secret before
holiday controls will work.

Signed controls use HMAC-SHA256 with a fresh, 30-second, one-use game challenge
binding the method and arguments. Outstanding challenges are invalidated on
restart. Other legacy RPC methods still rely on the IP whitelist, even in
signed-only mode, so never expose the RPC endpoint publicly.

Announcements accept 1–400 single-line characters without Unicode control or
formatting characters. Both modes show a single `[System]` prefix to connected
clients, including when the operator already supplied it. The website records
the operator, message and pending/submitted/unconfirmed outcome in `staff_audit`
before and after the request. An accepted response means UberDOG submitted the
global datagram, not that every client or district received it. A timeout may happen after submission; inspect
the game log and audit before retrying. The reusable, authenticated local
announcement command is documented in the game's `docs/deployment.md`; it
needs only the broadcast credential.

To run the cross-repository browser-to-game integration tests, set
`POC_ADMIN_GAME_REPO` to a game checkout and `POC_ADMIN_GAME_PYTHON` to its
Python interpreter, then run `python -m pytest -q tests/test_admin_panel.py`.
Without those settings the cross-repository cases are skipped.

## Production

`config/config_production.json` turns on secure cookies, `X-Forwarded-*` headers (run it behind a TLS reverse
proxy), email verification, mail and file logging. Before launch:

* set a fresh `tornado.cookie_secret` and `game.account_server_secret` in `config/local.json`,
* configure separate announcement and kick secrets when opting into signed game administration,
* set `site.url` to the real address and configure Resend or SMTP as described above,
* publish launcher 2.1.0 before deploying the download links and 2.1.0
  minimum launcher version; older launchers cannot read GitHub release manifests,
* publish a game `vMAJOR.MINOR.PATCH` tag with the updated game build workflow;
  the launcher's manifest URLs then follow the latest published GitHub Release,
* have the team review the draft `/rules`, `/terms` and `/privacy` pages,
* make the first admin by setting their `access_level` to 600 in the `users` table.

On the first website startup after this update, a one-time database migration
grants level 600 to `caleb.marshall108@gmail.com` if that account already exists,
is verified and is not banned. This grant is independent of configuration and
records an account audit entry. It does not create accounts or mark emails
verified. The game reads the website's access level on authentication and
updates existing game accounts, so sign in again to receive the new level.
Later demotions are respected; the migration does not run again.

For a separate deployment bootstrap, put
`"deployment": {"bootstrap_admin_email": "owner@example.com"}` in the
server's private `config/local.json`. The updater grants level 600 once to
the matching verified, unbanned account, recording the change in the account
audit and a one-time marker in the database. It retries while the account or
migrations are not ready; check the updater journal for a pending message.
After the marker is recorded, changing the setting or the account's email
does not grant access to another account, and later demotions are respected.
The configured email address must be verified before the grant. Keep database
backups and the marker together; restoring an older database can repeat the
bootstrap. Remove the setting when it is no longer needed.

The launcher repository's tagged workflow publishes the three platform assets to
the public `PiratesOnlineClassic/releases` repository. The configured download
links follow its latest release and return 404 until the first release is published.
Avoid publishing unrelated releases there as latest. `config/local.json` can override
the links if a different distribution host is needed.

### Ubuntu service and automatic updates

The files in `linux/` provide a systemd service that starts at boot and restarts
the website after an exit, plus a timer that checks `origin/master` every
minute. This restarts the **service**, not the VPS. Follow these steps on the
website VPS as root; they assume a new installation at `/opt/pirates-website`.
If an installation already exists, back it up and adapt the paths and ownership
instead of replacing it.

```bash
apt-get update
apt-get install -y git python3 python3-venv
adduser --system --group --home /nonexistent pirates-deploy
adduser --system --group --home /nonexistent pirates-web
install -d -o pirates-deploy -g pirates-deploy /opt/pirates-website /opt/pirates-website-venvs
install -d -o pirates-web -g pirates-web /var/lib/pirates-website/data /var/log/pirates-website
runuser -u pirates-deploy -- git clone --branch master https://github.com/PiratesOnlineClassic/pirates-website.git /opt/pirates-website
runuser -u pirates-deploy -- ln -s /var/lib/pirates-website/data /opt/pirates-website/data
runuser -u pirates-deploy -- ln -s /var/log/pirates-website /opt/pirates-website/logs
install -o root -g pirates-web -m 640 /opt/pirates-website/config/local.example.json /opt/pirates-website/config/local.json
```

Before starting, edit `/opt/pirates-website/config/local.json` to set fresh,
long random cookie and shared game secrets, the public site URL, and working Resend
or SMTP settings. The production game address defaults to `74.208.25.109`; local settings
override it if necessary. The game's RPC listener must allow the website server
(`66.179.208.91`), and its firewall must restrict port 6484 to that server.
RPC uses unencrypted HTTP by default, so use a private network, VPN, or TLS
tunnel to protect the connection. Never commit or share the local config.
Configure HTTPS with a reverse proxy and firewall the Tornado port 8888 from
public access; the production configuration trusts forwarded headers.
Arrange regular, tested SQLite backups of `/var/lib/pirates-website/data` and
protect the config separately. The updater does not back up or reverse database
migrations.

Then install and start the units:

```bash
install -o root -g root -m 755 /opt/pirates-website/linux/update-website.sh /usr/local/sbin/pirates-website-update
install -o root -g root -m 644 /opt/pirates-website/linux/pirates-website.service /opt/pirates-website/linux/pirates-website-update.service /opt/pirates-website/linux/pirates-website-update.timer /etc/systemd/system/
systemctl daemon-reload
systemctl start pirates-website-update.service
systemctl enable --now pirates-website.service pirates-website-update.timer
systemctl status pirates-website.service pirates-website-update.timer --no-pager
curl -fsS http://127.0.0.1:8888/ -o /dev/null
```

The first update builds a virtual environment and starts the website. Later
checks fetch `master`, reject tracked local changes or non-fast-forward history,
make sure an environment with the target commit's `requirements.txt` exists
(built once per distinct `requirements.txt`, so most deploys reuse one), then
fast-forward and restart only when the commit changed. The website applies
database migrations as it starts, and serves static files from the checkout,
so nothing else needs to run. Failures are reported in
`journalctl -u pirates-website-update.service`; the timer retries on its next
run. `journalctl -u pirates-website.service` shows service failures. A successful
systemd restart does not prove the application is healthy; monitor the site and
its logs. Updates are not automatically rolled back if the new version fails.

Only trusted maintainers should push to `master`: their changes deploy
automatically, including changes to `linux/`. Every run installs the
checkout's `update-website.sh` and unit files if they changed (reloading systemd
and restarting the website for a changed `pirates-website.service`), and keeps
the timer enabled; the updater runs as root, so treat `master` accordingly. Old
environments under `/opt/pirates-website-venvs` are retained and should be
pruned manually after verifying the current environment.

Updaters installed before checks ran every minute don't install themselves, so
upgrade an existing server once, as root:

```bash
runuser -u pirates-deploy -- git -C /opt/pirates-website pull --ff-only origin master
install -o root -g root -m 755 /opt/pirates-website/linux/update-website.sh /usr/local/sbin/pirates-website-update
install -o root -g root -m 644 /opt/pirates-website/linux/pirates-website.service /opt/pirates-website/linux/pirates-website-update.service /opt/pirates-website/linux/pirates-website-update.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable pirates-website.service pirates-website-update.timer
systemctl restart pirates-website-update.timer
systemctl start pirates-website-update.service
```

Check it with `systemctl list-timers pirates-website-update.timer` (the next
run should be under a minute away) and `journalctl -u pirates-website-update -n 50`.

## Layout

| Path | What |
|---|---|
| `pirates/pages/` | One module per section, each registering its pages and tables when imported |
| `pirates/db.py`, `pirates/security.py`, `pirates/page.py` | The database, passwords and tokens, and the base handler |
| `pirates/game_cluster.py` | The game status poller and RPC client |
| `templates/`, `static/` | Pages, styles and scripts; shared components are documented at the top of `static/css/main.css`, and `/styleguide` shows them all (debug mode or staff) |

<hr/>

All info/code provided in this repository is confidential to Pirates Online Classic Team.
