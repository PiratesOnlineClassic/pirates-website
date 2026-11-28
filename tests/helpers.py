"""
Shared test harness for the website: an app on an in-memory database with test
config, plus helpers to create users, sign in and post forms with the xsrf token.
"""

import http.cookies
import re
import urllib.parse

from tornado.testing import AsyncHTTPTestCase

from pirates import config, db, pages, security, server

TEST_CONFIG = {
    'site': {'name': 'Pirates Online Classic', 'url': 'http://localhost', 'discord_url': '#'},
    'tornado': {'cookie_secret': 'test-cookie-secret', 'settings': {}},
    'accounts': {'require_email_verification': False},
    'mail': {'enabled': False, 'from_address': 'test@example.com'},
    'game': {'account_server_secret': 'test-account-secret', 'rpc_url': '', 'gameserver': '127.0.0.1'},
    'logging': {'file_logging': False},
}


class WebsiteTestCase(AsyncHTTPTestCase):
    # override in a test case to change config values, merged over TEST_CONFIG:
    config_overrides = {}

    def get_app(self):
        settings = config.ConfigFile(TEST_CONFIG).merged(config.ConfigFile(self.config_overrides))
        # every section registers its tables on import, so load them all before the database is made:
        pages.load_all()
        self.database = db.Database(':memory:')
        self.cookies = {}
        return server.PiratesWebsiteApplication(settings, database=self.database)

    def tearDown(self):
        super().tearDown()
        self.database.close()

    # requests that keep cookies like a browser:

    def request(self, path, method='GET', body=None, headers=None, follow_redirects=False, **kwargs):
        headers = dict(headers or {})
        if self.cookies:
            headers['Cookie'] = '; '.join('%s=%s' % item for item in self.cookies.items())

        response = self.fetch(path, method=method, body=body, headers=headers,
            follow_redirects=follow_redirects, raise_error=False, **kwargs)
        for header in response.headers.get_list('Set-Cookie'):
            cookie = http.cookies.SimpleCookie(header)
            for name, morsel in cookie.items():
                if morsel.value == '' or 'expires=Thu, 01 Jan 1970' in header:
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.value

        return response

    def get(self, path, **kwargs):
        return self.request(path, **kwargs)

    def xsrf_token(self):
        if '_xsrf' not in self.cookies:
            # any page sets the xsrf cookie when a form on it asks for the token:
            self.get('/account/login')

        if '_xsrf' not in self.cookies:
            self.request('/__xsrf__')

        return self.cookies.get('_xsrf', '')

    def post(self, path, data=None, **kwargs):
        data = dict(data or {})
        data.setdefault('_xsrf', self.xsrf_token())
        return self.request(path, method='POST', body=urllib.parse.urlencode(data, doseq=True), **kwargs)

    def post_json(self, path, body, headers=None, **kwargs):
        headers = dict(headers or {})
        headers.setdefault('Content-Type', 'application/json')
        return self.request(path, method='POST', body=body, headers=headers, **kwargs)

    # accounts:

    def create_user(self, username='captain', email=None, password='correct horse battery', access_level=100,
                    email_verified=True, banned=False):
        return self.database.insert(
            'INSERT INTO users (username, email, password_hash, access_level, email_verified, banned, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (username, email or '%s@example.com' % username, security.hash_password(password, iterations=1000),
             access_level, int(email_verified), int(banned), db.now()))

    def sign_in_as(self, user_id):
        """Signs this test's browser in as a user without going through the login form."""
        token = security.new_token()
        self.database.execute(
            'INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)',
            (security.hash_token(token), user_id, db.now(), db.now() + 3600))
        from tornado.web import create_signed_value
        self.cookies['session'] = create_signed_value('test-cookie-secret', 'session', token).decode('ascii')

    def body(self, response):
        return response.body.decode('utf-8', 'replace')

    def assertFormError(self, response, text):
        self.assertIn(text, self.body(response))
