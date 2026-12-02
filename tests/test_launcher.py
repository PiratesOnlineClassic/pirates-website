import json
import sqlite3
import urllib.parse
from unittest.mock import patch

from pirates import db, security
from pirates.pages import launcher
from tests.helpers import WebsiteTestCase


class LauncherApiTestCase(WebsiteTestCase):
    config_overrides = {
        'game': {'gameserver': 'game.example.test', 'server_version': 'pirates-1.0'},
        'launcher': {'version': '2.1.0', 'minimum_version': '2.0.0',
            'manifest_urls': {'windows': 'https://download.example.test/windows/manifest.json'}},
    }

    def login(self, username, password, version='2.1.0', as_json=True, platform=None):
        fields = {'username': username, 'password': password, 'version': version}
        if platform is not None:
            fields['platform'] = platform
        if as_json:
            response = self.post_json('/api/launcher/login', json.dumps(fields))
        else:
            response = self.request('/api/launcher/login', method='POST', body=urllib.parse.urlencode(fields))

        return response, json.loads(response.body.decode('utf-8'))


class LauncherLoginTests(LauncherApiTestCase):

    def test_sign_in_gives_a_play_token_the_game_reads(self):
        user_id = self.create_user('jacksparrow', access_level=300)
        for as_json in (True, False):
            response, body = self.login('JackSparrow', 'correct horse battery', as_json=as_json)
            self.assertEqual(response.code, 200)
            self.assertTrue(body['success'])
            self.assertEqual(body['gameserver'], 'game.example.test')
            self.assertEqual(body['username'], 'jacksparrow')
            self.assertEqual(body['expiresIn'], 1800)
            self.assertLessEqual(len(body['token']), 256)
            token = security.read_play_token('test-account-secret', body['token'])
            self.assertEqual((token['userid'], token['accesslevel']), (user_id, 300))

        # by email too, and no cookies or xsrf are needed:
        response, body = self.login('jacksparrow@example.com', 'correct horse battery')
        self.assertTrue(body['success'])
        self.assertNotIn('session', self.cookies)

    def test_wrong_password_and_unknown_account_look_the_same(self):
        self.create_user('jacksparrow')
        wrong = self.login('jacksparrow', 'nope nope nope')
        unknown = self.login('nobody', 'nope nope nope')
        for response, body in (wrong, unknown):
            self.assertEqual(response.code, 401)
            self.assertEqual(body, {'success': False, 'errorCode': launcher.ERROR_CREDENTIALS,
                'reason': 'That username or password is incorrect.'})

    def test_repeated_failures_are_rate_limited(self):
        self.create_user('jacksparrow')
        for _ in range(5):
            self.login('jacksparrow', 'nope nope nope')

        response, body = self.login('jacksparrow', 'correct horse battery')
        self.assertEqual(response.code, 429)
        self.assertEqual(body['errorCode'], launcher.ERROR_RATE_LIMITED)

    def test_banned_players_are_told_why(self):
        self.create_user('davyjones', banned=True)
        self.database.execute("UPDATE users SET ban_reason = 'Cheating' WHERE username = 'davyjones'")
        response, body = self.login('davyjones', 'correct horse battery')
        self.assertEqual(response.code, 403)
        self.assertEqual(body['errorCode'], launcher.ERROR_BANNED)
        self.assertIn('Cheating', body['reason'])
        self.assertNotIn('token', body)

    def test_outdated_launchers_are_turned_away(self):
        self.create_user('jacksparrow')
        for version in ('1.0.0', '', 'banana'):
            response, body = self.login('jacksparrow', 'correct horse battery', version=version)
            self.assertEqual(response.code, 426)
            self.assertEqual(body['errorCode'], launcher.ERROR_OUTDATED)

    def test_ios_app_is_not_held_to_the_launcher_version(self):
        self.create_user('jacksparrow')
        response, body = self.login('jacksparrow', 'correct horse battery', version='1.0.0', platform='ios')
        self.assertEqual(response.code, 200)
        self.assertTrue(body['success'])


class LauncherIosMinimumVersionTests(LauncherApiTestCase):
    config_overrides = dict(LauncherApiTestCase.config_overrides, ios={'minimum_version': '1.1.0'})

    def test_outdated_ios_apps_are_turned_away(self):
        self.create_user('jacksparrow')
        response, body = self.login('jacksparrow', 'correct horse battery', version='1.0.0', platform='ios')
        self.assertEqual(response.code, 426)
        self.assertEqual(body['errorCode'], launcher.ERROR_OUTDATED)
        self.assertIn('app', body['reason'])


class LauncherVerificationTests(LauncherApiTestCase):
    config_overrides = dict(LauncherApiTestCase.config_overrides,
        accounts={'require_email_verification': True})

    def test_unverified_players_must_verify_first(self):
        self.create_user('jacksparrow', email_verified=False)
        response, body = self.login('jacksparrow', 'correct horse battery')
        self.assertEqual(response.code, 403)
        self.assertEqual(body['errorCode'], launcher.ERROR_UNVERIFIED)


class LauncherUnavailableTests(LauncherApiTestCase):
    config_overrides = dict(LauncherApiTestCase.config_overrides,
        game={'account_server_secret': '', 'gameserver': 'game.example.test'})

    def test_no_secret_means_no_sign_ins(self):
        self.create_user('jacksparrow')
        response, body = self.login('jacksparrow', 'correct horse battery')
        self.assertEqual(response.code, 503)
        self.assertEqual(body['errorCode'], launcher.ERROR_UNAVAILABLE)


class GameAuthenticationTests(LauncherApiTestCase):
    config_overrides = dict(LauncherApiTestCase.config_overrides,
                            accounts={'require_email_verification': True})

    def setUp(self):
        super().setUp()
        self.user_id = self.create_user('captain', access_level=300)
        _, self.credentials = self.login('captain', 'correct horse battery')

    def verify(self, username='captain', token=None, timestamp=None, sign_body=True):
        body = json.dumps({'username': username, 'token': token or self.credentials['token']}).encode()
        timestamp = str(db.now() if timestamp is None else timestamp)
        signature = security.sign_csm_request('test-account-secret', timestamp, body if sign_body else None)
        response = self.post_json('/api/csm/auth/verify', body, headers={
            'X-CSM-Timestamp': timestamp, 'X-CSM-Signature': signature})
        return response, json.loads(response.body)

    def test_issued_token_matches_username_and_current_access(self):
        self.database.execute('UPDATE users SET access_level = 100 WHERE id = ?', (self.user_id,))
        response, result = self.verify()
        self.assertEqual(response.code, 200)
        self.assertEqual(result, {'success': True, 'username': 'captain', 'userId': self.user_id,
                                  'accessLevel': 100})
        self.assertEqual(self.verify()[0].code, 200)
        stored = self.database.query_one("SELECT token_hash FROM account_tokens WHERE purpose = 'play'")
        self.assertEqual(stored['token_hash'], security.hash_token(self.credentials['token']))

    def test_owner_migration_reaches_game_authentication_without_deployment_config(self):
        self.database.execute('UPDATE users SET email = ? WHERE id = ?',
                              ('caleb.marshall108@gmail.com', self.user_id))
        _, self.credentials = self.login('captain', 'correct horse battery')
        self.database.execute("DELETE FROM schema_versions WHERE name = 'owner_admin_grant'")
        self.database.migrate()

        response, result = self.verify()
        self.assertEqual(response.code, 200)
        self.assertEqual(result['userId'], self.user_id)
        self.assertEqual(result['accessLevel'], 600)
        response, credentials = self.login('captain', 'correct horse battery')
        self.assertEqual(response.code, 200)
        token = security.read_play_token('test-account-secret', credentials['token'])
        self.assertEqual(token['accesslevel'], 600)

    def test_wrong_username_unissued_and_modified_tokens_are_rejected(self):
        for username, token in (
                ('someoneelse', self.credentials['token']),
                ('captain', security.make_play_token('test-account-secret', self.user_id, 600)),
                ('captain', self.credentials['token'][:-4] + 'AAAA')):
            with self.subTest(username=username, token_kind=token == self.credentials['token']):
                response, result = self.verify(username, token)
                self.assertEqual(response.code, 401)
                self.assertFalse(result['success'])
                self.assertNotIn('userId', result)

    def test_expired_token_and_newly_banned_account_are_rejected(self):
        self.database.execute('UPDATE account_tokens SET expires_at = ?', (db.now() - 1,))
        self.assertEqual(self.verify()[0].code, 401)
        _, self.credentials = self.login('captain', 'correct horse battery')
        self.database.execute('UPDATE users SET banned = 1 WHERE id = ?', (self.user_id,))
        self.assertEqual(self.verify()[0].code, 401)

    def test_signature_binds_the_body_and_must_be_recent(self):
        self.assertEqual(self.verify(sign_body=False)[0].code, 403)
        self.assertEqual(self.verify(timestamp=db.now() - 301)[0].code, 403)
        body = json.dumps({'username': 'captain', 'token': self.credentials['token']}).encode()
        timestamp = str(db.now())
        response = self.post_json('/api/csm/auth/verify', body + b' ', headers={
            'X-CSM-Timestamp': timestamp,
            'X-CSM-Signature': security.sign_csm_request('test-account-secret', timestamp, body)})
        self.assertEqual(response.code, 403)

    def test_verification_requirement_is_rechecked(self):
        self.database.execute('UPDATE users SET email_verified = 0 WHERE id = ?', (self.user_id,))
        self.assertEqual(self.verify()[0].code, 401)

    def test_password_change_revokes_game_tokens(self):
        self.sign_in_as(self.user_id)
        response = self.post('/account/settings', {'action': 'password',
            'current_password': 'correct horse battery', 'new_password': 'a new strong password',
            'confirm_password': 'a new strong password'})
        self.assertEqual(response.code, 302)
        self.assertEqual(self.verify()[0].code, 401)

    def test_password_reset_revokes_game_tokens(self):
        reset_token = security.new_token()
        self.database.execute(
            'INSERT INTO account_tokens (token_hash, user_id, purpose, email, created_at, expires_at) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (security.hash_token(reset_token), self.user_id, 'reset', 'captain@example.com', db.now(), db.now() + 60))
        response = self.post('/account/reset/' + reset_token, {'password': 'a new strong password',
                                                             'confirm_password': 'a new strong password'})
        self.assertEqual(response.code, 302)
        self.assertEqual(self.verify()[0].code, 401)


class LauncherInfoTests(LauncherApiTestCase):

    def test_info(self):
        response = self.get('/api/launcher/info')
        self.assertEqual(response.code, 200)
        self.assertTrue(response.headers['Content-Type'].startswith('application/json'))
        info = json.loads(response.body.decode('utf-8'))
        self.assertEqual(info['launcherVersion'], '2.1.0')
        self.assertEqual(info['minimumLauncherVersion'], '2.0.0')
        self.assertEqual(info['serverVersion'], 'pirates-1.0')
        self.assertEqual(info['manifestUrls']['windows'], 'https://download.example.test/windows/manifest.json')
        self.assertEqual(info['links']['register'], 'http://localhost/account/register')
        self.assertIn('Welcome Aboard, Pirates!', [post['title'] for post in info['news']])
        self.assertTrue(info['news'][0]['url'].startswith('http://localhost/news/'))
        self.assertIsNone(info['status'])

    def test_news_failure_is_reported_without_disabling_launcher_info(self):
        with patch('pirates.pages.news.latest_posts', side_effect=sqlite3.OperationalError('database unavailable')):
            with self.assertLogs('pirates.pages.launcher', level='ERROR'):
                response = self.get('/api/launcher/info')
        self.assertEqual(response.code, 200)
        self.assertIsNone(json.loads(response.body.decode('utf-8'))['news'])

    def test_versions(self):
        self.assertFalse(launcher.is_outdated('2.0.10', '2.0.9'))
        self.assertTrue(launcher.is_outdated('2.0.9', '2.0.10'))
        self.assertFalse(launcher.is_outdated('anything', ''))
