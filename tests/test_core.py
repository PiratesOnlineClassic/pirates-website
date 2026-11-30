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


class OwnerAdminMigrationTests(WebsiteTestCase):
    config_overrides = {'deployment': {'bootstrap_admin_email': None}}

    def run_owner_migration(self):
        self.database.execute("DELETE FROM schema_versions WHERE name = 'owner_admin_grant'")
        self.database.migrate()

    def test_only_existing_verified_unbanned_owner_is_promoted_once(self):
        owner = self.create_user('owner', email='CALEB.MARSHALL108@gmail.com')
        other = self.create_user('other')
        self.run_owner_migration()
        self.assertEqual(self.database.query_one('SELECT access_level FROM users WHERE id = ?', (owner,))[0], 600)
        self.assertEqual(self.database.query_one('SELECT access_level FROM users WHERE id = ?', (other,))[0], 100)
        audit = self.database.query_one('SELECT target_user_id, action, details FROM account_audit')
        self.assertEqual(tuple(audit), (owner, 'access', '100 -> 600 (one-time owner grant)'))

        self.database.execute('UPDATE users SET access_level = 100 WHERE id = ?', (owner,))
        self.database.migrate()
        self.assertEqual(self.database.query_one('SELECT access_level FROM users WHERE id = ?', (owner,))[0], 100)
        self.assertEqual(self.database.query_one('SELECT COUNT(*) FROM account_audit')[0], 1)

    def test_missing_unverified_or_banned_owner_is_not_promoted(self):
        self.run_owner_migration()
        self.assertEqual(self.database.query_one('SELECT COUNT(*) FROM users')[0], 0)
        owner = self.create_user('owner', email='caleb.marshall108@gmail.com', email_verified=False)
        self.run_owner_migration()
        self.assertEqual(self.database.query_one('SELECT access_level FROM users WHERE id = ?', (owner,))[0], 100)
        self.database.execute('UPDATE users SET email_verified = 1, banned = 1 WHERE id = ?', (owner,))
        self.run_owner_migration()
        self.assertEqual(self.database.query_one('SELECT access_level FROM users WHERE id = ?', (owner,))[0], 100)
        self.assertEqual(self.database.query_one('SELECT COUNT(*) FROM account_audit')[0], 0)
