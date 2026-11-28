import functools
import json
import logging
import os
import tornado
import tornado.web

from pirates import db, security


class WebsitePageManager(object):

    def __init__(self):
        self.pages = {}

    def add_page(self, page, url):
        if url in self.pages and self.pages[url] is not page:
            raise ValueError('Two pages registered for %s!' % url)

        self.pages[url] = page

page_manager = WebsitePageManager()


class WebsitePageDecorator(object):

    def __init__(self, url):
        self.url = url

    def __call__(self, handler):
        page_manager.add_page(handler, self.url)
        return handler

website_page = WebsitePageDecorator


_start_hooks = []


def on_application_start(callback):
    """
    Registers callback(application) to run once for every application, as it
    handles its first request. The IOLoop is running by then, so a hook may
    schedule work on it (such as a background poll).
    """

    _start_hooks.append(callback)
    return callback


def run_start_hooks(application):
    if getattr(application, '_start_hooks_run', False):
        return

    application._start_hooks_run = True
    for callback in _start_hooks:
        try:
            callback(application)
        except Exception:
            logging.getLogger().exception('Application start hook %r failed!' % callback)


# The game's access levels (see otp/ai/MagicWordGlobal.py), the website uses
# the same ones for its staff pages:
ACCESS_PLAYER = 100
ACCESS_TESTER = 200
ACCESS_MODERATOR = 300
ACCESS_GAME_MASTER = 400
ACCESS_LEAD_GAME_MASTER = 500
ACCESS_ADMIN = 600

SESSION_COOKIE = 'session'
FLASH_COOKIE = 'flash'


def require_access(access_level):
    """
    Restricts a handler method to signed in users with at least this access level.
    Signed out visitors are sent to the login page, others get a 403.
    """

    def decorator(method):
        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            if not self.current_user:
                if self.request.method in ('GET', 'HEAD'):
                    self.redirect(self.get_login_url() + '?next=' + tornado.escape.url_escape(self.request.uri))
                    return

                raise tornado.web.HTTPError(403)

            if self.current_user['access_level'] < access_level:
                raise tornado.web.HTTPError(403)

            return method(self, *args, **kwargs)

        return wrapper

    return decorator


class WebsiteHandlerBase(tornado.web.RequestHandler):
    logger = logging.getLogger()
    SidebarEnabled = False

    def __init__(self, application, request, **kwargs):
        run_start_hooks(application)
        super().__init__(application, request, **kwargs)

    @property
    def config(self):
        return self.application.config

    @property
    def db(self):
        return self.application.db

    @property
    def game_cluster(self):
        return self.application.game_cluster

    def get_current_user(self):
        token = self.get_secure_cookie(SESSION_COOKIE, max_age_days=31)
        if not token:
            return None

        row = self.db.query_one(
            'SELECT users.* FROM sessions JOIN users ON users.id = sessions.user_id '
            'WHERE sessions.token_hash = ? AND sessions.expires_at > ?',
            (security.hash_token(token.decode('utf-8')), db.now()))
        if row is None or row['banned']:
            return None

        return row

    def start_session(self, user_id, remember=False):
        """Signs a user in on this browser."""
        token = security.new_token()
        lifetime = self.config.get_value('accounts.remember_seconds', default=30 * 86400) if remember \
            else self.config.get_value('accounts.session_seconds', default=86400)
        self.db.execute(
            'INSERT INTO sessions (token_hash, user_id, created_at, expires_at, ip, user_agent) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (security.hash_token(token), user_id, db.now(), db.now() + lifetime,
             self.request.remote_ip or '', self.request.headers.get('User-Agent', '')[:256]))
        self.db.execute('UPDATE users SET last_login_at = ? WHERE id = ?', (db.now(), user_id))
        self.set_secure_cookie(SESSION_COOKIE, token, expires_days=(lifetime / 86400.0) if remember else None,
            httponly=True, secure=self.secure_cookies, samesite='Lax')

    def end_session(self):
        """Signs the current browser out."""
        token = self.get_secure_cookie(SESSION_COOKIE, max_age_days=31)
        if token:
            self.db.execute('DELETE FROM sessions WHERE token_hash = ?',
                (security.hash_token(token.decode('utf-8')),))

        self.clear_cookie(SESSION_COOKIE)

    @property
    def secure_cookies(self):
        return bool(self.config.get_value('tornado.secure_cookies', default=False))

    def flash(self, message, category='info'):
        """Shows a message on the next page the visitor sees."""
        messages = self._pending_flashes()
        messages.append([category, message])
        self.set_secure_cookie(FLASH_COOKIE, json.dumps(messages), expires_days=None,
            httponly=True, secure=self.secure_cookies, samesite='Lax')

    def _pending_flashes(self):
        if not hasattr(self, '_flashes'):
            raw = self.get_secure_cookie(FLASH_COOKIE, max_age_days=1)
            try:
                self._flashes = json.loads(raw) if raw else []
            except ValueError:
                self._flashes = []

        return self._flashes

    def pop_flashes(self):
        messages = list(self._pending_flashes())
        self._flashes = []
        if messages:
            self.clear_cookie(FLASH_COOKIE)

        return messages

    def has_access(self, access_level):
        return bool(self.current_user) and self.current_user['access_level'] >= access_level

    def write_error(self, status_code, **kwargs):
        template = 'error/%d.html' % status_code
        if not os.path.exists(os.path.join(self.application.settings['template_path'], template)):
            template = 'error/500.html' if status_code >= 500 else 'error/404.html'

        self.render(template, status_code=status_code)

    def get_template_namespace(self):
        namespace = super().get_template_namespace()
        namespace.update(
            site_name=self.config.get_value('site.name', default='Pirates Online Classic'),
            game_notice=self.config.get_value('site.notice', default=''),
            has_access=self.has_access,
            ACCESS_MODERATOR=ACCESS_MODERATOR,
            ACCESS_ADMIN=ACCESS_ADMIN,
            nav_section=getattr(self, 'NavSection', ''),
        )
        if 'flashes' not in namespace:
            namespace['flashes'] = self.pop_flashes()

        return namespace

    def render_page(self, filename, **kwargs):
        file_path = os.path.join(self.application.settings['template_path'], filename)
        if not os.path.exists(file_path):
            self.logger.warning('Could not open template file \"%s\"', file_path)
            self.send_error(404)
            return

        self.render(filename, **kwargs)


class Website404Handler(WebsiteHandlerBase):

    def prepare(self):
        raise tornado.web.HTTPError(404)
