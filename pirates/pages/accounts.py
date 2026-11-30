"""
Accounts: registering, email verification, signing in and out, password resets,
the account manager, the play page and staff user management.
"""

import collections
import functools
import re
import sqlite3
import threading
import time
import urllib.parse

import tornado.ioloop
import tornado.template
import tornado.web

from pirates import db, mail, page, security

db.register_schema('accounts', [
    """
    CREATE TABLE account_tokens (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL,
        email TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
    );
    CREATE INDEX account_tokens_user ON account_tokens(user_id, purpose);
    CREATE TABLE account_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        staff_user_id INTEGER NOT NULL,
        staff_username TEXT NOT NULL,
        target_user_id INTEGER NOT NULL,
        target_username TEXT NOT NULL,
        action TEXT NOT NULL,
        details TEXT NOT NULL DEFAULT '',
        ip TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL
    );
    CREATE INDEX account_audit_target ON account_audit(target_user_id, created_at);
    """,
])

db.register_schema('owner_admin_grant', [
    """
    INSERT INTO account_audit (
        staff_user_id, staff_username, target_user_id, target_username,
        action, details, ip, created_at
    )
    SELECT 0, 'account migration', id, username, 'access',
        CAST(access_level AS TEXT) || ' -> 600 (one-time owner grant)',
        '', CAST(strftime('%s', 'now') AS INTEGER)
    FROM users
    WHERE email = 'caleb.marshall108@gmail.com' COLLATE NOCASE
        AND email_verified = 1 AND banned = 0 AND access_level < 600;

    UPDATE users SET access_level = 600
    WHERE email = 'caleb.marshall108@gmail.com' COLLATE NOCASE
        AND email_verified = 1 AND banned = 0 AND access_level < 600;
    """,
])

TOKEN_VERIFY = 'verify'
TOKEN_RESET = 'reset'
TOKEN_PLAY = 'play'
VERIFY_TOKEN_SECONDS = 48 * 3600
RESET_TOKEN_SECONDS = 3600

# The website verifies play tokens for the UberDOG:
PLAY_TOKEN_SECONDS = 1800

USERNAME_PATTERN = re.compile(r'^[A-Za-z0-9_]{3,20}$')
# the address forms browsers accept for <input type=email>:
EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
                           r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$")
EMAIL_MAX_LENGTH = 254
PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 256
BAN_REASON_MAX_LENGTH = 500
DELETE_CONFIRMATION = 'DELETE'

RESERVED_USERNAMES = frozenset([
    'admin', 'administrator', 'staff', 'moderator', 'mod', 'support', 'help', 'system', 'root',
    'official', 'owner', 'team', 'server', 'gm', 'gamemaster', 'disney', 'poc', 'pirates',
    'piratesonline', 'piratesclassic', 'null', 'undefined',
])

ACCESS_NAMES = collections.OrderedDict([
    (page.ACCESS_PLAYER, 'Player'),
    (page.ACCESS_TESTER, 'Tester'),
    (page.ACCESS_MODERATOR, 'Moderator'),
    (page.ACCESS_GAME_MASTER, 'Game Master'),
    (page.ACCESS_LEAD_GAME_MASTER, 'Lead Game Master'),
    (page.ACCESS_ADMIN, 'Admin'),
])

STAFF_PAGE_SIZE = 50

# signed in visitors of any access level:
require_sign_in = page.require_access(0)


class RateLimiter(object):
    """
    Counts events per key (an IP address or account) in a sliding time window,
    in memory. Limits reset when the website restarts, which is fine for
    slowing down password guessing and sign up spam.
    """

    def __init__(self, limit, window):
        self.limit = limit
        self.window = window
        self._events = {}
        self._lock = threading.Lock()
        self._last_sweep = time.monotonic()

    def _recent(self, key, now):
        events = self._events.get(key)
        if events is None:
            return None

        while events and events[0] <= now - self.window:
            events.popleft()

        if not events:
            del self._events[key]
            return None

        return events

    def _sweep(self, now):
        # forget keys that have gone quiet, so the limiter doesn't grow forever:
        if now - self._last_sweep < self.window:
            return

        self._last_sweep = now
        for key in list(self._events):
            self._recent(key, now)

    def is_limited(self, key):
        with self._lock:
            events = self._recent(key, time.monotonic())
            return events is not None and len(events) >= self.limit

    def hit(self, key):
        with self._lock:
            now = time.monotonic()
            self._sweep(now)
            self._events.setdefault(key, collections.deque()).append(now)

    def reset(self, key):
        with self._lock:
            self._events.pop(key, None)


def get_limiters(application):
    """The application's rate limiters, made on first use from the accounts config."""
    limiters = getattr(application, 'account_limiters', None)
    if limiters is None:
        config = application.config
        limit = lambda name, default: int(config.get_value('accounts.' + name, default=default))
        limiters = application.account_limiters = {
            'login_ip': RateLimiter(limit('login_attempts_per_ip', 20), 15 * 60),
            'login_account': RateLimiter(limit('login_attempts_per_account', 5), 15 * 60),
            'register_ip': RateLimiter(limit('registrations_per_ip', 5), 3600),
            'email_ip': RateLimiter(limit('emails_per_ip', 10), 3600),
            'email_account': RateLimiter(limit('emails_per_account', 3), 3600),
        }

    return limiters


def safe_next_url(value):
    """Returns value if it's a path on this website, so sign in can't redirect elsewhere."""
    if not value or not value.startswith('/') or value.startswith('//') or '\\' in value:
        return None

    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return None

    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return None

    return value


def validate_username(username):
    if not username:
        return 'Choose a pirate name for your account.'

    if not USERNAME_PATTERN.match(username):
        return 'Usernames are 3 to 20 characters: letters, numbers and underscores.'

    if username.lower() in RESERVED_USERNAMES:
        return 'That username is reserved, please choose another.'

    return None


def validate_email(email):
    if not email:
        return 'Enter your email address.'

    if len(email) > EMAIL_MAX_LENGTH or not EMAIL_PATTERN.match(email):
        return "That doesn't look like an email address."

    return None


def validate_new_password(password, confirm, username=''):
    if len(password) < PASSWORD_MIN_LENGTH:
        return 'Passwords must be at least %d characters long.' % PASSWORD_MIN_LENGTH

    if len(password) > PASSWORD_MAX_LENGTH:
        return 'Passwords can be at most %d characters long.' % PASSWORD_MAX_LENGTH

    if username and password.lower() == username.lower():
        return "Your password can't be your username."

    if password != confirm:
        return "The passwords don't match."

    return None


def describe_device(user_agent):
    """A short, friendly name for a browser's user agent, like "Firefox on Windows"."""
    if not user_agent:
        return 'Unknown device'

    browsers = (('Edg/', 'Edge'), ('OPR/', 'Opera'), ('Firefox/', 'Firefox'), ('Chrome/', 'Chrome'),
                ('Safari/', 'Safari'))
    systems = (('Windows', 'Windows'), ('iPhone', 'iPhone'), ('iPad', 'iPad'), ('Android', 'Android'),
               ('Mac OS X', 'macOS'), ('CrOS', 'ChromeOS'), ('Linux', 'Linux'))
    browser = next((name for marker, name in browsers if marker in user_agent), 'A browser')
    system = next((name for marker, name in systems if marker in user_agent), None)
    return '%s on %s' % (browser, system) if system else browser


def format_timestamp(timestamp, with_time=True):
    if not timestamp:
        return 'Never'

    return time.strftime('%d %B %Y, %H:%M UTC' if with_time else '%d %B %Y', time.gmtime(timestamp))


def access_name(access_level):
    return ACCESS_NAMES.get(access_level, 'Level %d' % access_level)


_dummy_password_hash = None


def dummy_password_hash():
    # checked against when no account matches a sign in, so a wrong username takes
    # as long to refuse as a wrong password and doesn't reveal which accounts exist:
    global _dummy_password_hash
    if _dummy_password_hash is None:
        _dummy_password_hash = security.hash_password(security.new_token())

    return _dummy_password_hash


class AccountHandlerBase(page.WebsiteHandlerBase):
    NavSection = 'account'

    # pages with a secret token in their path don't pass it on in the Referer header:
    ReferrerPolicy = 'same-origin'

    CONTENT_SECURITY_POLICY = '; '.join([
        "default-src 'self'",
        "img-src 'self' data:",
        "style-src 'self' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "script-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])

    def set_default_headers(self):
        super().set_default_headers()
        self.set_header('X-Frame-Options', 'DENY')
        self.set_header('X-Content-Type-Options', 'nosniff')
        self.set_header('Referrer-Policy', self.ReferrerPolicy)
        self.set_header('Content-Security-Policy', self.CONTENT_SECURITY_POLICY)
        self.set_header('Cache-Control', 'no-store')

    @property
    def limiters(self):
        return get_limiters(self.application)

    @property
    def client_ip(self):
        return self.request.remote_ip or 'unknown'

    @property
    def debug(self):
        return bool(self.settings.get('debug'))

    @property
    def require_verification(self):
        return bool(self.config.get_value('accounts.require_email_verification', default=False))

    def get_template_namespace(self):
        namespace = super().get_template_namespace()
        namespace.update(
            errors={},
            values={},
            access_name=access_name,
            format_timestamp=format_timestamp,
            describe_device=describe_device,
            ACCESS_PLAYER=page.ACCESS_PLAYER,
        )
        return namespace

    def render_form(self, template, status=400, **kwargs):
        self.set_status(status)
        self.render(template, **kwargs)

    def site_url(self, path):
        base = self.config.get_value('site.url', default='') or '%s://%s' % (self.request.protocol, self.request.host)
        return base.rstrip('/') + path

    def session_token_hash(self):
        token = self.get_secure_cookie(page.SESSION_COOKIE, max_age_days=31)
        return security.hash_token(token.decode('utf-8')) if token else None

    def reload_user(self, user_id):
        return self.db.query_one('SELECT * FROM users WHERE id = ?', (user_id,))

    def end_other_sessions(self, user_id):
        self.db.execute('DELETE FROM sessions WHERE user_id = ? AND token_hash != ?',
            (user_id, self.session_token_hash() or ''))

    # passwords are slow to hash on purpose, so do it off the IOLoop:

    async def check_password(self, password, password_hash):
        return await tornado.ioloop.IOLoop.current().run_in_executor(
            None, security.check_password, password, password_hash)

    async def hash_password(self, password):
        return await tornado.ioloop.IOLoop.current().run_in_executor(None, security.hash_password, password)

    async def check_current_password(self, user, password):
        """Checks a signed in user's password, rate limited like signing in."""
        key = 'user:%d' % user['id']
        if self.limiters['login_account'].is_limited(key):
            return False

        if await self.check_password(password, user['password_hash']):
            return True

        self.limiters['login_account'].hit(key)
        return False

    # Account tokens:

    def issue_play_token(self, user, secret):
        token = security.make_play_token(secret, user['id'], user['access_level'])
        now = db.now()
        with self.db.transaction() as database:
            database.execute('DELETE FROM account_tokens WHERE purpose = ? AND expires_at <= ?', (TOKEN_PLAY, now))
            database.execute(
                'INSERT INTO account_tokens (token_hash, user_id, purpose, email, created_at, expires_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (security.hash_token(token), user['id'], TOKEN_PLAY, user['email'], now, now + PLAY_TOKEN_SECONDS))
        return token

    def issue_token(self, user_id, purpose, email, lifetime):
        """Replaces a user's token for this purpose with a new one, returning it."""
        token = security.new_token()
        with self.db.transaction() as database:
            database.execute('DELETE FROM account_tokens WHERE user_id = ? AND purpose = ?', (user_id, purpose))
            database.execute(
                'INSERT INTO account_tokens (token_hash, user_id, purpose, email, created_at, expires_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (security.hash_token(token), user_id, purpose, email, db.now(), db.now() + lifetime))

        return token

    def find_token(self, token, purpose):
        """The token's row joined with its user, if it's valid for this purpose and unexpired."""
        row = self.db.query_one(
            'SELECT account_tokens.user_id, account_tokens.email AS token_email, users.* '
            'FROM account_tokens JOIN users ON users.id = account_tokens.user_id '
            'WHERE account_tokens.token_hash = ? AND account_tokens.purpose = ? AND account_tokens.expires_at > ?',
            (security.hash_token(token), purpose, db.now()))
        if row is None or row['token_email'].lower() != row['email'].lower():
            # a token sent to an address the account no longer uses is no good:
            return None

        return row

    def render_email(self, template, **kwargs):
        # not render_string, whose namespace would take this request's pending flash messages:
        loader = getattr(self.application, 'email_template_loader', None)
        if loader is None:
            loader = self.application.email_template_loader = tornado.template.Loader(
                self.settings['template_path'])

        return loader.load(template).generate(
            site_name=self.config.get_value('site.name', default='Pirates Online Classic'), **kwargs).decode('utf-8')

    def send_account_email(self, to_address, subject, template, link=None, **kwargs):
        """
        Emails a visitor in the background, so how long a page takes doesn't
        reveal whether an email was sent. With mail disabled the email is
        logged, and in debug mode its link is flashed for local testing.
        """

        body = self.render_email(template, link=link, **kwargs)
        html = self.render_email(template.replace('.txt', '.html'), link=link,
            home_url=self.site_url('/'), help_url=self.site_url('/help'),
            recovery_url=self.site_url('/account/forgot'), **kwargs)
        tornado.ioloop.IOLoop.current().spawn_callback(mail.send_mail, self.config, to_address, subject, body, html)
        if link and not mail.is_enabled(self.config) and self.debug:
            self.flash('Mail is disabled, so here is the link we would have emailed: %s' % link, 'info')

    def send_verification_email(self, user_id, username, email):
        token = self.issue_token(user_id, TOKEN_VERIFY, email, VERIFY_TOKEN_SECONDS)
        self.send_account_email(email, 'Verify your email address', 'account/email/verify.txt',
            link=self.site_url('/account/verify/' + token), username=username)


def staff_action(method):
    """Loads the target user for a staff POST action, refusing staff of an equal or higher level."""

    @functools.wraps(method)
    def wrapper(self, user_id):
        target = self.reload_user(int(user_id))
        if target is None:
            raise tornado.web.HTTPError(404)

        if target['id'] == self.current_user['id']:
            self.flash("You can't do that to your own account.", 'danger')
        elif target['access_level'] >= self.current_user['access_level']:
            self.flash("You can't change an account with the same or higher access level as yours.", 'danger')
        else:
            method(self, target)

        self.redirect('/staff/users/%d' % target['id'])

    return wrapper


@page.website_page('/account/register')
class RegisterHandler(AccountHandlerBase):

    def get(self):
        if self.current_user:
            self.redirect('/account')
            return

        self.render('account/register.html')

    async def post(self):
        if self.current_user:
            self.redirect('/account')
            return

        values = {
            'username': self.get_argument('username', '').strip(),
            'email': self.get_argument('email', '').strip(),
            'age': bool(self.get_argument('age', '')),
            'agree': bool(self.get_argument('agree', '')),
        }
        password = self.get_argument('password', '')
        errors = {}

        if self.limiters['register_ip'].is_limited(self.client_ip):
            errors['form'] = 'Too many accounts have been made from your network recently, please try again later.'
            self.render_form('account/register.html', status=429, errors=errors, values=values)
            return

        username_error = validate_username(values['username'])
        if username_error is None and self.db.query_one('SELECT 1 FROM users WHERE username = ?',
                (values['username'],)):
            username_error = 'That username is already taken.'
        if username_error:
            errors['username'] = username_error

        email_error = validate_email(values['email'])
        if email_error is None and self.db.query_one('SELECT 1 FROM users WHERE email = ?', (values['email'],)):
            email_error = 'An account already uses that email address. Forgot your password?'
        if email_error:
            errors['email'] = email_error

        password_error = validate_new_password(password, self.get_argument('confirm_password', ''),
            values['username'])
        if password_error:
            errors['password'] = password_error

        if not values['age']:
            errors['age'] = 'You must be 13 or older to make an account.'
        if not values['agree']:
            errors['agree'] = 'You must agree to the Terms of Service and the Code of Conduct.'

        if errors:
            self.render_form('account/register.html', errors=errors, values=values)
            return

        password_hash = await self.hash_password(password)
        try:
            user_id = self.db.insert(
                'INSERT INTO users (username, email, password_hash, access_level, created_at) '
                'VALUES (?, ?, ?, ?, ?)',
                (values['username'], values['email'], password_hash, page.ACCESS_PLAYER, db.now()))
        except sqlite3.IntegrityError:
            # someone else took the name or address while the password hashed:
            errors['username'] = 'That username or email address is already taken.'
            self.render_form('account/register.html', errors=errors, values=values)
            return

        self.limiters['register_ip'].hit(self.client_ip)
        self.logger.info('Registered account %d (%s) from %s', user_id, values['username'], self.client_ip)
        self.start_session(user_id)
        self.send_verification_email(user_id, values['username'], values['email'])
        self.flash('Welcome aboard, %s! We sent a link to %s to verify your email address.' % (
            values['username'], values['email']), 'success')
        self.redirect('/account')


@page.website_page('/account/login')
class LoginHandler(AccountHandlerBase):

    def get(self):
        next_url = safe_next_url(self.get_argument('next', ''))
        if self.current_user:
            # still hand out the xsrf cookie, the sign in page is where scripts and tests get it:
            self.xsrf_token
            self.redirect(next_url or '/account')
            return

        self.render('account/login.html', next_url=next_url or '')

    async def post(self):
        identifier = self.get_argument('username', '').strip()
        password = self.get_argument('password', '')
        remember = bool(self.get_argument('remember', ''))
        next_url = safe_next_url(self.get_argument('next', ''))
        values = {'username': identifier, 'remember': remember}
        account_key = 'login:' + identifier.lower()

        def refuse(message, status):
            self.render_form('account/login.html', status=status, errors={'form': message}, values=values,
                next_url=next_url or '')

        if self.limiters['login_ip'].is_limited(self.client_ip) or \
                self.limiters['login_account'].is_limited(account_key):
            refuse('Too many failed sign in attempts. Please wait a few minutes and try again.', 429)
            return

        user = None
        if identifier:
            user = self.db.query_one('SELECT * FROM users WHERE username = ? OR email = ?', (identifier, identifier))

        password_ok = await self.check_password(password, user['password_hash'] if user else dummy_password_hash())
        if user is None or not password_ok:
            self.limiters['login_ip'].hit(self.client_ip)
            self.limiters['login_account'].hit(account_key)
            refuse('That username or password is incorrect.', 400)
            return

        self.limiters['login_account'].reset(account_key)
        if security.needs_rehash(user['password_hash']):
            self.db.execute('UPDATE users SET password_hash = ? WHERE id = ?',
                (await self.hash_password(password), user['id']))

        if user['banned']:
            # only shown once the password is right, so it doesn't reveal who's banned:
            self.set_status(403)
            self.render('account/banned.html', banned_user=user)
            return

        if self.get_secure_cookie(page.SESSION_COOKIE, max_age_days=31):
            self.end_session()

        self.start_session(user['id'], remember=remember)
        self.flash('Welcome back, %s!' % user['username'], 'success')
        self.redirect(next_url or '/account')


@page.website_page('/account/logout')
class LogoutHandler(AccountHandlerBase):

    def get(self):
        if not self.current_user:
            self.redirect('/')
            return

        self.render('account/logout.html')

    def post(self):
        self.end_session()
        self.flash('You have signed out. Fair winds!', 'info')
        self.redirect('/')


@page.website_page('/account/verify/([A-Za-z0-9_-]+)')
class VerifyEmailHandler(AccountHandlerBase):
    ReferrerPolicy = 'no-referrer'

    def get(self, token):
        row = self.find_token(token, TOKEN_VERIFY)
        if row is None:
            self.flash('That verification link is invalid or has expired. Sign in to send a new one.', 'danger')
        else:
            with self.db.transaction() as database:
                database.execute('UPDATE users SET email_verified = 1 WHERE id = ?', (row['id'],))
                database.execute('DELETE FROM account_tokens WHERE user_id = ? AND purpose = ?',
                    (row['id'], TOKEN_VERIFY))

            self.flash('Your email address is verified. Thanks!', 'success')

        self.redirect('/account' if self.current_user else '/account/login')


@page.website_page('/account/resend-verification')
class ResendVerificationHandler(AccountHandlerBase):

    @require_sign_in
    def post(self):
        user = self.current_user
        if user['email_verified']:
            self.flash('Your email address is already verified.', 'info')
        elif self.limiters['email_account'].is_limited('verify:%d' % user['id']):
            self.flash("We've sent a few links already, please check your inbox (and spam folder) "
                "or try again in an hour.", 'warning')
        else:
            self.limiters['email_account'].hit('verify:%d' % user['id'])
            self.send_verification_email(user['id'], user['username'], user['email'])
            self.flash('We sent a new verification link to %s.' % user['email'], 'success')

        self.redirect(safe_next_url(self.get_argument('next', '')) or '/account')


@page.website_page('/account/forgot')
class ForgotPasswordHandler(AccountHandlerBase):

    def get(self):
        self.render('account/forgot.html')

    def post(self):
        email = self.get_argument('email', '').strip()
        email_error = validate_email(email)
        if email_error:
            self.render_form('account/forgot.html', errors={'email': email_error}, values={'email': email})
            return

        email_key = 'reset:' + email.lower()
        if not self.limiters['email_ip'].is_limited(self.client_ip) and \
                not self.limiters['email_account'].is_limited(email_key):
            self.limiters['email_ip'].hit(self.client_ip)
            self.limiters['email_account'].hit(email_key)
            user = self.db.query_one('SELECT * FROM users WHERE email = ?', (email,))
            if user is not None:
                token = self.issue_token(user['id'], TOKEN_RESET, user['email'], RESET_TOKEN_SECONDS)
                self.send_account_email(user['email'], 'Reset your password', 'account/email/reset.txt',
                    link=self.site_url('/account/reset/' + token), username=user['username'])

        # the same answer either way, so this can't be used to find out who has an account:
        self.flash('If that address belongs to an account, we sent it a link to reset the password. '
            'The link works for one hour.', 'info')
        self.redirect('/account/forgot')


@page.website_page('/account/reset/([A-Za-z0-9_-]+)')
class ResetPasswordHandler(AccountHandlerBase):
    ReferrerPolicy = 'no-referrer'

    def get(self, token):
        row = self.find_token(token, TOKEN_RESET)
        if row is None:
            self.render_form('account/reset.html', status=400, invalid=True)
            return

        self.render('account/reset.html', invalid=False)

    async def post(self, token):
        row = self.find_token(token, TOKEN_RESET)
        if row is None:
            self.render_form('account/reset.html', status=400, invalid=True)
            return

        password = self.get_argument('password', '')
        password_error = validate_new_password(password, self.get_argument('confirm_password', ''), row['username'])
        if password_error:
            self.render_form('account/reset.html', invalid=False, errors={'password': password_error})
            return

        password_hash = await self.hash_password(password)
        with self.db.transaction() as database:
            # check again, the token is single use even if submitted twice at once:
            if database.execute('DELETE FROM account_tokens WHERE token_hash = ?',
                    (security.hash_token(token),)).rowcount != 1:
                self.render_form('account/reset.html', status=400, invalid=True)
                return

            # following the emailed link proves they own the address too:
            database.execute('UPDATE users SET password_hash = ?, email_verified = 1 WHERE id = ?',
                (password_hash, row['id']))
            database.execute('DELETE FROM account_tokens WHERE user_id = ? AND purpose IN (?, ?)',
                (row['id'], TOKEN_RESET, TOKEN_PLAY))
            database.execute('DELETE FROM sessions WHERE user_id = ?', (row['id'],))

        self.limiters['login_account'].reset('user:%d' % row['id'])
        self.clear_cookie(page.SESSION_COOKIE)
        self.logger.info('Password reset for account %d from %s', row['id'], self.client_ip)
        self.send_account_email(row['email'], 'Your password was changed', 'account/email/password_changed.txt',
            username=row['username'])
        self.flash('Your password has been changed and every device was signed out. Sign in with your new '
            'password.', 'success')
        self.redirect('/account/login')


@page.website_page('/account')
class AccountDashboardHandler(AccountHandlerBase):

    @require_sign_in
    def get(self):
        user = self.current_user
        sessions = self.db.query(
            'SELECT * FROM sessions WHERE user_id = ? AND expires_at > ? ORDER BY created_at DESC',
            (user['id'], db.now()))
        self.render('account/dashboard.html', user=user, sessions=sessions,
            current_session=self.session_token_hash(), require_verification=self.require_verification)


@page.website_page('/account/sessions/end-others')
class EndOtherSessionsHandler(AccountHandlerBase):

    @require_sign_in
    def post(self):
        self.end_other_sessions(self.current_user['id'])
        self.flash('Every other device has been signed out.', 'success')
        self.redirect('/account')


@page.website_page('/account/settings')
class AccountSettingsHandler(AccountHandlerBase):

    @require_sign_in
    def get(self):
        self.render('account/settings.html', user=self.current_user)

    @require_sign_in
    async def post(self):
        action = self.get_argument('action', '')
        if action == 'email':
            await self.change_email()
        elif action == 'password':
            await self.change_password()
        else:
            raise tornado.web.HTTPError(400)

    async def change_email(self):
        user = self.current_user
        email = self.get_argument('email', '').strip()
        values = {'email': email}
        errors = {}

        email_error = validate_email(email)
        if email_error is None and email.lower() == user['email'].lower():
            email_error = 'That is already your email address.'
        if email_error is None and self.db.query_one('SELECT 1 FROM users WHERE email = ? AND id != ?',
                (email, user['id'])):
            email_error = 'Another account already uses that email address.'
        if email_error:
            errors['email'] = email_error
        elif not await self.check_current_password(user, self.get_argument('email_password', '')):
            errors['email_password'] = 'Your current password is incorrect.'

        if errors:
            self.render_form('account/settings.html', user=user, errors=errors, values=values)
            return

        try:
            with self.db.transaction() as database:
                database.execute('UPDATE users SET email = ?, email_verified = 0 WHERE id = ?', (email, user['id']))
                database.execute('DELETE FROM account_tokens WHERE user_id = ?', (user['id'],))
        except sqlite3.IntegrityError:
            errors['email'] = 'Another account already uses that email address.'
            self.render_form('account/settings.html', user=user, errors=errors, values=values)
            return

        self.send_account_email(user['email'], 'Your email address was changed', 'account/email/email_changed.txt',
            username=user['username'], new_email=email)
        self.send_verification_email(user['id'], user['username'], email)
        self.flash('Your email address is now %s. We sent it a link to verify it.' % email, 'success')
        self.redirect('/account/settings')

    async def change_password(self):
        user = self.current_user
        password = self.get_argument('new_password', '')
        errors = {}

        password_error = validate_new_password(password, self.get_argument('confirm_password', ''), user['username'])
        if password_error:
            errors['new_password'] = password_error
        elif not await self.check_current_password(user, self.get_argument('current_password', '')):
            errors['current_password'] = 'Your current password is incorrect.'

        if errors:
            self.render_form('account/settings.html', user=user, errors=errors)
            return

        self.db.execute('UPDATE users SET password_hash = ? WHERE id = ?',
            (await self.hash_password(password), user['id']))
        self.db.execute('DELETE FROM account_tokens WHERE user_id = ? AND purpose IN (?, ?)',
            (user['id'], TOKEN_RESET, TOKEN_PLAY))
        self.end_other_sessions(user['id'])
        self.send_account_email(user['email'], 'Your password was changed', 'account/email/password_changed.txt',
            username=user['username'])
        self.flash('Your password has been changed and your other devices were signed out.', 'success')
        self.redirect('/account/settings')


@page.website_page('/account/delete')
class DeleteAccountHandler(AccountHandlerBase):

    @require_sign_in
    def get(self):
        self.render('account/delete.html', user=self.current_user)

    @require_sign_in
    async def post(self):
        user = self.current_user
        errors = {}
        if self.get_argument('confirm', '').strip() != DELETE_CONFIRMATION:
            errors['confirm'] = 'Type %s in capital letters to confirm.' % DELETE_CONFIRMATION
        elif not await self.check_current_password(user, self.get_argument('password', '')):
            errors['password'] = 'Your password is incorrect.'

        if errors:
            self.render_form('account/delete.html', user=user, errors=errors)
            return

        with self.db.transaction() as database:
            database.execute('DELETE FROM sessions WHERE user_id = ?', (user['id'],))
            database.execute('DELETE FROM account_tokens WHERE user_id = ?', (user['id'],))
            database.execute('DELETE FROM users WHERE id = ?', (user['id'],))

        self.logger.info('Account %d (%s) was deleted by its owner', user['id'], user['username'])
        self.clear_cookie(page.SESSION_COOKIE)
        self.flash('Your account has been deleted. Fair winds, %s.' % user['username'], 'info')
        self.redirect('/')


@page.website_page('/play')
class PlayHandler(AccountHandlerBase):
    NavSection = 'play'

    @require_sign_in
    def get(self):
        user = self.current_user
        secret = self.config.get_value('game.account_server_secret', default='')
        problem = None
        if user['banned']:
            problem = 'banned'
        elif self.require_verification and not user['email_verified']:
            problem = 'unverified'
        elif not secret:
            problem = 'unavailable'

        if problem:
            self.set_status(403 if problem != 'unavailable' else 503)
            self.render('account/play.html', user=user, problem=problem)
            return

        self.render('account/play.html', user=user, problem=None)


class StaffHandlerBase(AccountHandlerBase):
    NavSection = 'staff'

    def audit(self, target, action, details=''):
        self.db.insert(
            'INSERT INTO account_audit (staff_user_id, staff_username, target_user_id, target_username, action, '
            'details, ip, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (self.current_user['id'], self.current_user['username'], target['id'], target['username'], action,
             details, self.client_ip, db.now()))


@page.website_page('/staff/users')
class StaffUsersHandler(StaffHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    def get(self):
        search = self.get_argument('q', '').strip()[:100]
        try:
            page_number = max(1, int(self.get_argument('page', '1')))
        except ValueError:
            page_number = 1

        where, params = '', ()
        if search:
            pattern = '%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            where = "WHERE username LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\' OR id = ?"
            params = (pattern, pattern, int(search) if search.isdigit() else -1)

        total = self.db.query_one('SELECT COUNT(*) AS count FROM users ' + where, params)['count']
        users = self.db.query('SELECT * FROM users %s ORDER BY id DESC LIMIT ? OFFSET ?' % where,
            params + (STAFF_PAGE_SIZE, (page_number - 1) * STAFF_PAGE_SIZE))
        self.render('account/staff_users.html', users=users, search=search, page_number=page_number,
            has_next=page_number * STAFF_PAGE_SIZE < total, total=total)


@page.website_page('/staff/users/([0-9]+)')
class StaffUserHandler(StaffHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    def get(self, user_id):
        target = self.reload_user(int(user_id))
        if target is None:
            raise tornado.web.HTTPError(404)

        audit = self.db.query('SELECT * FROM account_audit WHERE target_user_id = ? ORDER BY id DESC LIMIT 50',
            (target['id'],))
        session_count = self.db.query_one('SELECT COUNT(*) AS count FROM sessions WHERE user_id = ? AND expires_at > ?',
            (target['id'], db.now()))['count']
        can_moderate = target['id'] != self.current_user['id'] and \
            target['access_level'] < self.current_user['access_level']
        access_levels = [level for level in ACCESS_NAMES if level <= self.current_user['access_level']]
        self.render('account/staff_user.html', target=target, audit=audit, session_count=session_count,
            can_moderate=can_moderate, can_change_access=can_moderate and self.has_access(page.ACCESS_ADMIN),
            access_levels=access_levels)


@page.website_page('/staff/users/([0-9]+)/ban')
class StaffBanHandler(StaffHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    @staff_action
    def post(self, target):
        reason = self.get_argument('reason', '').strip()[:BAN_REASON_MAX_LENGTH]
        if not reason:
            self.flash('Give a reason for the ban, the player will see it.', 'danger')
            return

        with self.db.transaction() as database:
            database.execute('UPDATE users SET banned = 1, ban_reason = ? WHERE id = ?', (reason, target['id']))
            database.execute('DELETE FROM sessions WHERE user_id = ?', (target['id'],))

        self.audit(target, 'ban', reason)
        self.flash('%s has been banned.' % target['username'], 'success')


@page.website_page('/staff/users/([0-9]+)/unban')
class StaffUnbanHandler(StaffHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    @staff_action
    def post(self, target):
        if not target['banned']:
            self.flash('%s is not banned.' % target['username'], 'info')
            return

        self.db.execute("UPDATE users SET banned = 0, ban_reason = '' WHERE id = ?", (target['id'],))
        self.audit(target, 'unban', self.get_argument('reason', '').strip()[:BAN_REASON_MAX_LENGTH])
        self.flash('%s has been unbanned.' % target['username'], 'success')


@page.website_page('/staff/users/([0-9]+)/access')
class StaffAccessHandler(StaffHandlerBase):

    @page.require_access(page.ACCESS_ADMIN)
    @staff_action
    def post(self, target):
        try:
            access_level = int(self.get_argument('access_level', ''))
        except ValueError:
            access_level = None

        if access_level not in ACCESS_NAMES or access_level > self.current_user['access_level']:
            self.flash("That isn't an access level you can give.", 'danger')
            return

        if access_level == target['access_level']:
            self.flash('%s is already a %s.' % (target['username'], access_name(access_level)), 'info')
            return

        self.db.execute('UPDATE users SET access_level = ? WHERE id = ?', (access_level, target['id']))
        self.audit(target, 'access', '%d -> %d' % (target['access_level'], access_level))
        self.flash('%s is now a %s.' % (target['username'], access_name(access_level)), 'success')
