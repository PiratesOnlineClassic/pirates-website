import time

from pirates import db, security
from tests.helpers import WebsiteTestCase


class SecurityTests(WebsiteTestCase):

    def test_passwords(self):
        password_hash = security.hash_password('hunter22', iterations=1000)
        self.assertTrue(security.check_password('hunter22', password_hash))
        self.assertFalse(security.check_password('hunter23', password_hash))
        self.assertTrue(security.needs_rehash(password_hash))
        self.assertFalse(security.check_password('x', 'garbage'))

    def test_play_token_round_trips_like_the_game_reads_it(self):
        token = security.make_play_token('test-account-secret', 42, 100, paid_access='FULL')
        decoded = security.read_play_token('test-account-secret', token)
        self.assertEqual(decoded['userid'], 42)
        self.assertEqual(decoded['accesslevel'], 100)
        self.assertEqual(decoded['access'], 'FULL')
        self.assertLessEqual(abs(decoded['timestamp'] - time.time()), 2)

    def test_csm_signatures(self):
        now = int(time.time())
        signature = security.sign_csm_request('secret', now)
        self.assertTrue(security.verify_csm_request('secret', now, signature))
        self.assertFalse(security.verify_csm_request('other', now, signature))
        self.assertFalse(security.verify_csm_request('secret', now - 3600, security.sign_csm_request('secret', now - 3600)))


class CoreSiteTests(WebsiteTestCase):

    def test_pages_render(self):
        for path in ('/', '/download', '/help', '/team'):
            response = self.get(path)
            self.assertEqual(response.code, 200, path)
            self.assertIn('Pirates Online Classic', self.body(response))

    def test_missing_page_is_a_404(self):
        response = self.get('/no-such-page')
        self.assertEqual(response.code, 404)
        self.assertIn('Page not found', self.body(response))

    def test_signed_in_user_shows_in_the_header(self):
        self.sign_in_as(self.create_user('jacksparrow'))
        self.assertIn('jacksparrow', self.body(self.get('/')))

    def test_banned_users_are_signed_out(self):
        self.sign_in_as(self.create_user('bootstrap', banned=True))
        self.assertNotIn('bootstrap', self.body(self.get('/')))

    def test_migrations_are_recorded(self):
        row = self.database.query_one("SELECT version FROM schema_versions WHERE name = 'core'")
        self.assertEqual(row['version'], 1)
