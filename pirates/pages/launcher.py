"""
The API the game launcher (PiratesOnlineClassic/poc-launcher) talks to.

    GET  /api/launcher/info    what the launcher shows and checks before signing in: the newest
                               launcher, the oldest one still allowed, where the game files are,
                               the latest news and the game's status.
    POST /api/launcher/login   signs a player in with their username (or email) and password and
                               hands back the username and separate play token. The iOS app sends
                               platform "ios" and is held to ios.minimum_version instead.
    POST /api/csm/auth/verify  verifies the issued username/token pair for signed UberDOG requests.

Both answer JSON. Sign ins follow the website's own rules: the same rate limits, bans and email
verification, with errors that never reveal whether an account exists.
"""

import json
import logging
import re
import sqlite3

from pirates import db, page, security
from pirates.pages import accounts
from pirates.pages.names import account_server_path

# Why a launcher sign in failed, the launcher shows `reason` and acts on `errorCode`:
ERROR_CREDENTIALS = 1
ERROR_RATE_LIMITED = 2
ERROR_BANNED = 3
ERROR_UNVERIFIED = 4
ERROR_UNAVAILABLE = 5
ERROR_OUTDATED = 6

VERSION_PATTERN = re.compile(r'^\d+(\.\d+)*$')
logger = logging.getLogger(__name__)


def parse_version(version):
    """'1.2.10' -> (1, 2, 10), or None when it isn't a version number."""
    version = (version or '').strip()
    if not VERSION_PATTERN.match(version):
        return None

    return tuple(int(part) for part in version.split('.'))


def is_outdated(version, minimum):
    minimum = parse_version(minimum)
    if minimum is None:
        return False

    version = parse_version(version)
    return version is None or version < minimum


class LauncherHandlerBase(accounts.AccountHandlerBase):

    def set_default_headers(self):
        super().set_default_headers()
        self.set_header('Content-Type', 'application/json; charset=UTF-8')

    def check_xsrf_cookie(self):
        # the launcher isn't a browser, it has no cookies to forge a request with:
        pass

    def write_json(self, data, status=200):
        self.set_status(status)
        self.finish(json.dumps(data))

    def write_error(self, status_code, **kwargs):
        self.finish(json.dumps({'success': False, 'errorCode': 0, 'reason': self._reason}))

    @property
    def launcher_config(self):
        return self.config.get_value('launcher', default={}) or {}

    def argument(self, name):
        """Reads a field from a JSON body or a form, whichever the launcher sent."""
        if not hasattr(self, '_json_body'):
            self._json_body = {}
            if self.request.headers.get('Content-Type', '').startswith('application/json') and self.request.body:
                try:
                    body = json.loads(self.request.body.decode('utf-8'))
                except (ValueError, UnicodeDecodeError):
                    body = None

                if isinstance(body, dict):
                    self._json_body = body

        if name in self._json_body:
            value = self._json_body[name]
            return value if isinstance(value, str) else ''

        return self.get_argument(name, '')


@page.website_page('/api/launcher/info')
class LauncherInfoHandler(LauncherHandlerBase):

    def get(self):
        launcher = self.launcher_config
        info = {
            'launcherVersion': launcher.get('version', ''),
            'minimumLauncherVersion': launcher.get('minimum_version', ''),
            'launcherDownloadUrl': self.site_url('/download'),
            'manifestUrls': launcher.get('manifest_urls', {}),
            'serverVersion': self.config.get_value('game.server_version', default=''),
            'links': {
                'home': self.site_url('/'),
                'account': self.site_url('/account'),
                'register': self.site_url('/account/register'),
                'forgotPassword': self.site_url('/account/forgot'),
                'news': self.site_url('/news'),
                'help': self.site_url('/help'),
                'status': self.site_url('/status'),
                'community': self.config.get_value('site.discord_url', default='') or self.site_url('/'),
                'reportBug': launcher.get('report_bug_url', '') or self.site_url('/help'),
            },
            'notice': self.config.get_value('site.notice', default=''),
            'news': self.latest_news(),
            'status': self.game_status(),
        }
        self.set_header('Cache-Control', 'public, max-age=60')
        self.write_json(info)

    def latest_news(self):
        try:
            from pirates.pages import news
            posts = news.latest_posts(self.db, 5)
        except (ImportError, sqlite3.Error):
            logger.exception('Could not load launcher news')
            return None

        return [{
            'title': post['title'],
            'summary': post['summary'],
            'category': post['category'],
            'publishedAt': post['published_at'],
            'url': self.site_url('/news/' + post['slug']),
        } for post in posts]

    def game_status(self):
        try:
            from pirates import game_cluster
            status = game_cluster.get_cached_status(self.application)
        except ImportError:
            logger.exception('Could not load game status')
            status = None

        if not status:
            return None

        return {'online': status['online'], 'population': status['population'], 'updatedAt': status['updated_at']}


@page.website_page('/api/launcher/login')
class LauncherLoginHandler(LauncherHandlerBase):

    def refuse(self, error_code, reason, status):
        self.write_json({'success': False, 'errorCode': error_code, 'reason': reason}, status)

    async def post(self):
        identifier = self.argument('username').strip()
        password = self.argument('password')
        account_key = 'login:' + identifier.lower()

        if self.argument('platform').strip().lower() == 'ios':
            if is_outdated(self.argument('version'), (self.config.get_value('ios', default={}) or {}).get('minimum_version', '')):
                self.refuse(ERROR_OUTDATED, 'This app is out of date. Please install the newest one from '
                    'the website.', 426)
                return
        elif is_outdated(self.argument('version'), self.launcher_config.get('minimum_version', '')):
            self.refuse(ERROR_OUTDATED, 'Your launcher is out of date. Please download the newest one from '
                'the website.', 426)
            return

        if self.limiters['login_ip'].is_limited(self.client_ip) or \
                self.limiters['login_account'].is_limited(account_key):
            self.refuse(ERROR_RATE_LIMITED, 'Too many failed sign in attempts. Please wait a few minutes and '
                'try again.', 429)
            return

        user = None
        if identifier:
            user = self.db.query_one('SELECT * FROM users WHERE username = ? OR email = ?', (identifier, identifier))

        password_ok = await self.check_password(password,
            user['password_hash'] if user else accounts.dummy_password_hash())
        if user is None or not password_ok:
            self.limiters['login_ip'].hit(self.client_ip)
            self.limiters['login_account'].hit(account_key)
            self.refuse(ERROR_CREDENTIALS, 'That username or password is incorrect.', 401)
            return

        self.limiters['login_account'].reset(account_key)
        if security.needs_rehash(user['password_hash']):
            self.db.execute('UPDATE users SET password_hash = ? WHERE id = ?',
                (await self.hash_password(password), user['id']))

        # only told once the password is right, so it doesn't reveal who's banned:
        if user['banned']:
            reason = 'This account has been banned.'
            if user['ban_reason']:
                reason += ' Reason: %s' % user['ban_reason']

            self.refuse(ERROR_BANNED, reason, 403)
            return

        if self.require_verification and not user['email_verified']:
            self.refuse(ERROR_UNVERIFIED, 'Please verify your email address first, we sent you a link when you '
                'signed up. You can send a new one from your account on the website.', 403)
            return

        secret = self.config.get_value('game.account_server_secret', default='')
        if not secret:
            self.refuse(ERROR_UNAVAILABLE, 'Signing in to the game is unavailable right now, please try again '
                'later.', 503)
            return

        self.db.execute('UPDATE users SET last_login_at = ? WHERE id = ?', (db.now(), user['id']))
        self.write_json({
            'success': True,
            'username': user['username'],
            'token': self.issue_play_token(user, secret),
            'expiresIn': accounts.PLAY_TOKEN_SECONDS,
            'gameserver': self.config.get_value('game.gameserver', default='127.0.0.1'),
        })


@page.website_page(r'(/(?:[^/]+/)*)auth/verify/?')
class GameAuthenticationHandler(LauncherHandlerBase):
    """Only signed UberDOG requests may verify a player's username and token."""

    def post(self, prefix):
        if prefix != account_server_path(self.config):
            self.write_json({'success': False, 'reason': 'Not found.'}, 404)
            return

        secret = self.config.get_value('game.account_server_secret', default='')
        if not secret or not security.verify_csm_request(
                secret, self.request.headers.get('X-CSM-Timestamp'),
                self.request.headers.get('X-CSM-Signature'), body=self.request.body):
            logger.warning('Refused game authentication request with an invalid signature.')
            self.write_json({'success': False, 'reason': 'Forbidden.'}, 403)
            return

        username = self.argument('username')
        token = self.argument('token')
        user = self.find_token(token, accounts.TOKEN_PLAY) if token else None
        if user is None or user['username'] != username or user['banned'] or \
                (self.require_verification and not user['email_verified']):
            self.write_json({'success': False, 'reason': 'Invalid or expired game credentials.'}, 401)
            return

        self.write_json({'success': True, 'username': user['username'], 'userId': user['id'],
                         'accessLevel': user['access_level']})
