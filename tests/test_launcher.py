import json
import sqlite3
import urllib.parse
from unittest.mock import patch

from pirates import security
from pirates.pages import launcher
from tests.helpers import WebsiteTestCase


class LauncherApiTestCase(WebsiteTestCase):
    config_overrides = {
        'game': {'gameserver': 'game.example.test', 'server_version': 'pirates-1.0'},
        'launcher': {'version': '2.1.0', 'minimum_version': '2.0.0',
            'manifest_urls': {'windows': 'https://download.example.test/windows/manifest.json'}},
    }

    def login(self, username, password, version='2.1.0', as_json=True):
        fields = {'username': username, 'password': password, 'version': version}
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
