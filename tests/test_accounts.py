import base64
import json
import re
import time
import unittest
from unittest import mock

import tornado.gen
from Crypto.Cipher import AES

from pirates import db, mail, security
from pirates.pages import accounts
from tests.helpers import WebsiteTestCase

PASSWORD = 'correct horse battery'


class AccountTestCase(WebsiteTestCase):
    """Accounts tests send real (captured) email, so tokens can be read from it."""

    config_overrides = {'mail': {'enabled': True}}

    def setUp(self):
        super().setUp()
        self.outbox = []
        patcher = mock.patch.object(mail, '_deliver', lambda config, message: self.outbox.append(message))
        patcher.start()
        self.addCleanup(patcher.stop)

    def wait_for_mail(self, count=1):
        deadline = time.time() + 5
        while len(self.outbox) < count and time.time() < deadline:
            self.io_loop.run_sync(lambda: tornado.gen.sleep(0.01))

        self.assertGreaterEqual(len(self.outbox), count, 'expected %d emails' % count)
        return self.outbox[count - 1]

    def link_in(self, message, path):
        content = message.get_body(preferencelist=('plain',)).get_content()
        match = re.search(re.escape(path) + r'([A-Za-z0-9_-]+)', content)
        self.assertIsNotNone(match, content)
        return path + match.group(1)

    def user(self, user_id):
        return self.database.query_one('SELECT * FROM users WHERE id = ?', (user_id,))

    def sign_in(self, username='captain', password=PASSWORD, **extra):
        return self.post('/account/login', dict(username=username, password=password, **extra))

    def register(self, **fields):
        data = dict(username='jacksparrow', email='jack@example.com', password='black pearl forever',
                    confirm_password='black pearl forever', age='1', agree='1')
        data.update(fields)
        return self.post('/account/register', data)


class RegisterTests(AccountTestCase):

    def test_register_signs_in_and_sends_a_verification_link(self):
        response = self.register()
        self.assertEqual(response.code, 302)
        self.assertEqual(response.headers['Location'], '/account')

        user = self.database.query_one("SELECT * FROM users WHERE username = 'jacksparrow'")
        self.assertEqual(user['email'], 'jack@example.com')
        self.assertEqual(user['access_level'], 100)
        self.assertFalse(user['email_verified'])
        self.assertTrue(security.check_password('black pearl forever', user['password_hash']))
        self.assertIn('jacksparrow', self.body(self.get('/account')))

        message = self.wait_for_mail()
        self.assertEqual(message['To'], 'jack@example.com')
        self.assertIn('Verify email address', message.get_body(preferencelist=('html',)).get_content())
        link = self.link_in(message, '/account/verify/')

        # only the hash of the token is stored:
        token = link.rsplit('/', 1)[1]
        rows = self.database.query('SELECT token_hash FROM account_tokens')
        self.assertEqual([row['token_hash'] for row in rows], [security.hash_token(token)])

        self.assertEqual(self.get(link).code, 302)
        self.assertTrue(self.user(user['id'])['email_verified'])

        # verification links work once:
        self.get(link)
        self.assertIn('invalid or has expired', self.body(self.get('/account')))

    def test_validation_errors_keep_the_entered_values(self):
        response = self.register(username='a!', email='not-an-email', password='short', confirm_password='short',
                                 age='', agree='')
        self.assertEqual(response.code, 400)
        body = self.body(response)
        self.assertIn('class="form-error"', body)
        self.assertIn('3 to 20 characters', body)
        self.assertIn("doesn&#x27;t look like an email address", body)
        self.assertIn('at least 10 characters', body)
        self.assertIn('13 or older', body)
        self.assertIn('Terms of Service and the Code of Conduct', body)
        self.assertIn('value="not-an-email"', body)
        self.assertIsNone(self.database.query_one('SELECT * FROM users'))

    def test_entered_values_are_escaped(self):
        body = self.body(self.register(username='"><script>alert(1)</script>', email='"><b>@x.com'))
        self.assertIn("doesn&#x27;t look like an email address", body)
        self.assertNotIn('<script>alert(1)', body)
        self.assertIn('&lt;script&gt;', body)

    def test_usernames_are_unique_ignoring_case_and_some_are_reserved(self):
        self.create_user('JackSparrow')
        self.assertFormError(self.register(), 'already taken')
        self.assertFormError(self.register(username='Admin', email='a@example.com'), 'reserved')
        self.assertFormError(self.register(username='a' * 21, email='b@example.com'), '3 to 20 characters')

    def test_email_must_be_unused(self):
        self.create_user('willturner', email='Jack@Example.com')
        self.assertFormError(self.register(), 'already uses that email')

    def test_passwords_must_match_and_not_be_the_username(self):
        self.assertFormError(self.register(confirm_password='something else'), "don&#x27;t match")
        self.assertFormError(self.register(username='piratepirate', password='PiratePirate',
            confirm_password='PiratePirate'), "can&#x27;t be your username")

    def test_registration_needs_the_xsrf_token(self):
        response = self.post('/account/register', {'_xsrf': '', 'username': 'jacksparrow'})
        self.assertEqual(response.code, 403)

    def test_registrations_are_rate_limited_per_ip(self):
        for index in range(5):
            self.cookies.pop('session', None)
            self.assertEqual(self.register(username='pirate%d' % index, email='p%d@example.com' % index).code, 302)

        self.cookies.pop('session', None)
        response = self.register(username='pirate9', email='p9@example.com')
        self.assertEqual(response.code, 429)
        self.assertIn('Too many accounts', self.body(response))

    def test_signed_in_visitors_go_to_their_account(self):
        self.sign_in_as(self.create_user())
        response = self.get('/account/register')
        self.assertEqual(response.headers['Location'], '/account')


class DisabledMailTests(AccountTestCase):
    config_overrides = {'mail': {'enabled': False}}

    def test_links_are_logged_and_flashed_in_debug_mode(self):
        self._app.settings['debug'] = True
        with self.assertLogs(level='INFO') as logs:
            self.register()
            self.io_loop.run_sync(lambda: tornado.gen.sleep(0.05))

        self.assertEqual(self.outbox, [])
        self.assertTrue(any('/account/verify/' in line for line in logs.output))
        self.assertIn('/account/verify/', self.body(self.get('/account')))

    def test_links_are_not_flashed_outside_debug_mode(self):
        self.register()
        self.assertNotIn('/account/verify/', self.body(self.get('/account')))

class ResendAccountTests(WebsiteTestCase):
    config_overrides = {'mail': {'enabled': True, 'provider': 'resend', 'resend_api_key': 'test-key'}}

    @mock.patch.dict('os.environ', {}, clear=True)
    @mock.patch('pirates.mail.requests.post')
    def test_registration_sends_resend_html_and_usable_verification_link(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'id': 'message-id'}
        response = self.post('/account/register', {
            'username': 'jacksparrow', 'email': 'jack@example.com', 'password': 'black pearl forever',
            'confirm_password': 'black pearl forever', 'age': '1', 'agree': '1',
        })
        self.assertEqual(response.code, 302)
        deadline = time.time() + 5
        while not post.called and time.time() < deadline:
            self.io_loop.run_sync(lambda: tornado.gen.sleep(0.01))
        post.assert_called_once()
        payload = post.call_args.kwargs['json']
        self.assertEqual(payload['to'], ['jack@example.com'])
        self.assertIn('Verify email address', payload['html'])
        match = re.search(r'/account/verify/([A-Za-z0-9_-]+)', payload['text'])
        self.assertIsNotNone(match)
        self.assertIn(match.group(0), payload['html'])
        self.get(match.group(0))
        self.assertTrue(self.database.query_one("SELECT email_verified FROM users WHERE username = 'jacksparrow'")
                        ['email_verified'])


class LoginTests(AccountTestCase):

    def test_sign_in_with_username_or_email(self):
        user_id = self.create_user()
        response = self.sign_in()
        self.assertEqual(response.code, 302)
        self.assertEqual(response.headers['Location'], '/account')
        self.assertIsNotNone(self.user(user_id)['last_login_at'])

        self.post('/account/logout')
        self.assertEqual(self.sign_in('CAPTAIN@example.com').code, 302)
        self.assertIn('captain', self.body(self.get('/account')))

    def test_errors_dont_reveal_whether_an_account_exists(self):
        self.create_user()
        wrong_password = self.body(self.sign_in(password='nope nope nope'))
        no_account = self.body(self.sign_in(username='nobody'))
        self.assertIn('That username or password is incorrect.', wrong_password)
        self.assertIn('That username or password is incorrect.', no_account)
        self.assertNotIn('session', self.cookies)

    def test_next_is_only_followed_to_local_paths(self):
        self.create_user()
        self.assertEqual(self.sign_in(next='/play').headers['Location'], '/play')
        for unsafe in ('//evil.example', 'https://evil.example/', '/\\evil.example', 'javascript:alert(1)'):
            self.post('/account/logout')
            self.assertEqual(self.sign_in(next=unsafe).headers['Location'], '/account', unsafe)

    def test_signed_out_visitors_are_sent_to_sign_in_and_back(self):
        response = self.get('/account/settings')
        self.assertEqual(response.headers['Location'], '/account/login?next=%2Faccount%2Fsettings')
        self.assertIn('name="next" value="/account/settings"', self.body(self.get(response.headers['Location'])))

    def test_remember_me_keeps_the_cookie(self):
        self.create_user()
        response = self.sign_in(remember='1')
        session_cookie = [header for header in response.headers.get_list('Set-Cookie')
                          if header.startswith('session=')][0]
        self.assertIn('expires=', session_cookie.lower())
        self.assertIn('HttpOnly', session_cookie)

        session = self.database.query_one('SELECT * FROM sessions')
        self.assertGreater(session['expires_at'], db.now() + 29 * 86400)

    def test_old_password_hashes_are_upgraded(self):
        user_id = self.create_user()
        self.assertTrue(security.needs_rehash(self.user(user_id)['password_hash']))
        self.sign_in()
        password_hash = self.user(user_id)['password_hash']
        self.assertFalse(security.needs_rehash(password_hash))
        self.assertTrue(security.check_password(PASSWORD, password_hash))

    def test_banned_users_see_why_and_get_no_session(self):
        user_id = self.create_user(banned=True)
        self.database.execute("UPDATE users SET ban_reason = 'Scuttling ships' WHERE id = ?", (user_id,))
        response = self.sign_in()
        self.assertEqual(response.code, 403)
        self.assertIn('Scuttling ships', self.body(response))
        self.assertNotIn('session', self.cookies)
        self.assertIsNone(self.database.query_one('SELECT * FROM sessions'))

        # but a wrong password doesn't reveal the ban:
        self.assertNotIn('Scuttling ships', self.body(self.sign_in(password='wrong password')))

    def test_failed_sign_ins_are_rate_limited_per_account(self):
        self.create_user()
        for _ in range(5):
            self.sign_in(password='wrong password')

        response = self.sign_in()
        self.assertEqual(response.code, 429)
        self.assertNotIn('session', self.cookies)

        # the limit applies to names without accounts too, so it reveals nothing:
        for _ in range(5):
            self.sign_in(username='nobody', password='wrong password')
        self.assertEqual(self.sign_in(username='nobody').code, 429)

    def test_failed_sign_ins_are_rate_limited_per_ip(self):
        self.create_user()
        for index in range(20):
            self.sign_in(username='nobody%d' % index, password='wrong password')

        self.assertEqual(self.sign_in().code, 429)

    def test_logout_is_a_post(self):
        self.sign_in_as(self.create_user())
        self.assertEqual(self.get('/account/logout').code, 200)
        self.assertEqual(self.get('/account').code, 200)

        self.assertEqual(self.post('/account/logout').code, 302)
        self.assertEqual(self.get('/account').code, 302)
        self.assertIsNone(self.database.query_one('SELECT * FROM sessions'))


class PasswordResetTests(AccountTestCase):

    def forgot(self, email):
        return self.post('/account/forgot', {'email': email})

    def test_the_answer_is_the_same_whether_or_not_the_account_exists(self):
        self.create_user()
        for email in ('captain@example.com', 'nobody@example.com'):
            response = self.forgot(email)
            self.assertEqual(response.code, 302)
            self.assertIn('If that address belongs to an account', self.body(self.get('/account/forgot')))

        self.wait_for_mail()
        self.io_loop.run_sync(lambda: tornado.gen.sleep(0.05))
        self.assertEqual([message['To'] for message in self.outbox], ['captain@example.com'])

    def test_reset_changes_the_password_once_and_ends_every_session(self):
        user_id = self.create_user()
        self.sign_in_as(user_id)
        self.forgot('captain@example.com')
        link = self.link_in(self.wait_for_mail(), '/account/reset/')

        response = self.get(link)
        self.assertEqual(response.code, 200)
        self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')

        self.assertFormError(self.post(link, {'password': 'short', 'confirm_password': 'short'}), 'at least 10')
        response = self.post(link, {'password': 'a brand new password', 'confirm_password': 'a brand new password'})
        self.assertEqual(response.headers['Location'], '/account/login')
        self.assertIsNone(self.database.query_one('SELECT * FROM sessions'))
        self.assertEqual(self.get('/account').code, 302)
        self.assertEqual(self.sign_in(password='a brand new password').code, 302)
        notice = self.wait_for_mail(2)
        self.assertEqual(notice['Subject'], 'Your password was changed')
        self.assertIn('Your password was changed', notice.get_body(preferencelist=('html',)).get_content())

        # single use:
        response = self.post(link, {'password': 'another new password', 'confirm_password': 'another new password'})
        self.assertEqual(response.code, 400)
        self.assertIn('invalid, has already been used or has expired', self.body(response))

    def test_reset_links_expire_after_an_hour(self):
        self.create_user()
        self.forgot('captain@example.com')
        link = self.link_in(self.wait_for_mail(), '/account/reset/')
        self.database.execute('UPDATE account_tokens SET expires_at = ?', (db.now() - 1,))
        self.assertEqual(self.get(link).code, 400)
        response = self.post(link, {'password': 'a brand new password', 'confirm_password': 'a brand new password'})
        self.assertEqual(response.code, 400)
        self.assertTrue(security.check_password(PASSWORD, self.user(1)['password_hash']))

    def test_reset_tokens_last_one_hour(self):
        self.create_user()
        self.forgot('captain@example.com')
        self.wait_for_mail()
        token = self.database.query_one('SELECT * FROM account_tokens')
        self.assertEqual(token['purpose'], 'reset')
        self.assertEqual(token['expires_at'] - token['created_at'], 3600)

    def test_reset_requests_are_rate_limited(self):
        self.create_user()
        for _ in range(5):
            self.forgot('captain@example.com')

        self.wait_for_mail(3)
        self.io_loop.run_sync(lambda: tornado.gen.sleep(0.05))
        self.assertEqual(len(self.outbox), 3)


class AccountManagerTests(AccountTestCase):

    def test_dashboard(self):
        user_id = self.create_user(access_level=300, email_verified=False)
        self.sign_in()
        body = self.body(self.get('/account'))
        self.assertIn('captain@example.com', body)
        self.assertIn('Not verified', body)
        self.assertIn('Moderator', body)
        self.assertIn('This device', body)
        self.assertIn('Resend the link', body)
        self.assertIn('href="/play"', body)
        self.assertIsNotNone(self.user(user_id)['created_at'])

    def test_players_have_no_staff_badge(self):
        self.sign_in_as(self.create_user())
        self.assertNotIn('badge-warning', self.body(self.get('/account')))

    def test_sign_out_other_sessions(self):
        user_id = self.create_user()
        self.sign_in()
        self.database.execute('INSERT INTO sessions (token_hash, user_id, created_at, expires_at, user_agent) '
            "VALUES ('other', ?, ?, ?, 'Mozilla/5.0 (Windows NT 10.0) Chrome/120.0')", (user_id, db.now(), db.now() + 60))
        self.assertIn('Chrome on Windows', self.body(self.get('/account')))

        self.post('/account/sessions/end-others')
        rows = self.database.query('SELECT token_hash FROM sessions')
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0]['token_hash'], 'other')
        self.assertEqual(self.get('/account').code, 200)

    def test_resend_verification(self):
        self.sign_in_as(self.create_user(email_verified=False))
        self.post('/account/resend-verification')
        link = self.link_in(self.wait_for_mail(), '/account/verify/')
        self.get(link)
        self.assertIn('Verified', self.body(self.get('/account')))

    def test_change_email(self):
        user_id = self.create_user()
        self.sign_in_as(user_id)
        self.create_user('willturner')

        self.assertFormError(self.post('/account/settings', {'action': 'email', 'email': 'new@example.com',
            'email_password': 'wrong password'}), 'current password is incorrect')
        self.assertFormError(self.post('/account/settings', {'action': 'email', 'email': 'WillTurner@example.com',
            'email_password': PASSWORD}), 'already uses that email')

        response = self.post('/account/settings', {'action': 'email', 'email': 'new@example.com',
            'email_password': PASSWORD})
        self.assertEqual(response.code, 302)
        user = self.user(user_id)
        self.assertEqual(user['email'], 'new@example.com')
        self.assertFalse(user['email_verified'])

        self.wait_for_mail(2)
        self.assertEqual(sorted(message['To'] for message in self.outbox), ['captain@example.com', 'new@example.com'])
        verification = [message for message in self.outbox if message['To'] == 'new@example.com'][0]
        self.get(self.link_in(verification, '/account/verify/'))
        self.assertTrue(self.user(user_id)['email_verified'])

    def test_old_verification_links_stop_working_when_the_email_changes(self):
        user_id = self.create_user(email_verified=False)
        self.sign_in_as(user_id)
        self.post('/account/resend-verification')
        old_link = self.link_in(self.wait_for_mail(), '/account/verify/')
        self.database.execute("UPDATE users SET email = 'other@example.com' WHERE id = ?", (user_id,))
        self.get(old_link)
        self.assertFalse(self.user(user_id)['email_verified'])

    def test_change_password_ends_other_sessions(self):
        user_id = self.create_user()
        self.sign_in()
        self.database.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
            "VALUES ('other', ?, ?, ?)", (user_id, db.now(), db.now() + 60))

        self.assertFormError(self.post('/account/settings', {'action': 'password', 'current_password': 'wrong one',
            'new_password': 'the new password', 'confirm_password': 'the new password'}), 'current password is incorrect')
        self.assertFormError(self.post('/account/settings', {'action': 'password', 'current_password': PASSWORD,
            'new_password': 'the new password', 'confirm_password': 'different'}), "don&#x27;t match")

        response = self.post('/account/settings', {'action': 'password', 'current_password': PASSWORD,
            'new_password': 'the new password', 'confirm_password': 'the new password'})
        self.assertEqual(response.code, 302)
        self.assertTrue(security.check_password('the new password', self.user(user_id)['password_hash']))
        self.assertEqual(len(self.database.query('SELECT * FROM sessions')), 1)
        self.assertEqual(self.get('/account').code, 200)

    def test_delete_account(self):
        user_id = self.create_user()
        self.sign_in()
        self.assertFormError(self.post('/account/delete', {'password': PASSWORD, 'confirm': 'delete'}),
            'Type DELETE')
        self.assertFormError(self.post('/account/delete', {'password': 'wrong one', 'confirm': 'DELETE'}),
            'password is incorrect')
        self.assertIsNotNone(self.user(user_id))

        response = self.post('/account/delete', {'password': PASSWORD, 'confirm': 'DELETE'})
        self.assertEqual(response.headers['Location'], '/')
        self.assertIsNone(self.user(user_id))
        self.assertIsNone(self.database.query_one('SELECT * FROM sessions'))
        self.assertEqual(self.get('/account').code, 302)

    def test_account_pages_send_security_headers(self):
        self.sign_in_as(self.create_user())
        response = self.get('/account')
        self.assertEqual(response.headers['X-Frame-Options'], 'DENY')
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])

    def test_post_actions_need_the_xsrf_token(self):
        self.sign_in_as(self.create_user())
        for path in ('/account/logout', '/account/settings', '/account/delete', '/account/sessions/end-others',
                     '/account/resend-verification'):
            self.assertEqual(self.post(path, {'_xsrf': 'bad'}).code, 403, path)


def decrypt_like_the_game(token, account_server_secret):
    """
    The steps of the game's ClientServicesManagerUD.RemoteAccountDB.lookup,
    reimplemented here so the website's tokens are checked against them exactly.
    """

    token = base64.b64decode(token)
    if (not token) or ((len(token) % 16) != 0):
        raise ValueError('Invalid token length.')

    accountServerSecret = account_server_secret.encode('utf-8')
    if len(accountServerSecret) > AES.block_size:
        accountServerSecret = accountServerSecret[:AES.block_size]
    elif len(accountServerSecret) < AES.block_size:
        accountServerSecret += b'\x80'
        while len(accountServerSecret) < AES.block_size:
            accountServerSecret += b'\x00'

    iv = token[:AES.block_size]
    cipherText = token[AES.block_size:]
    cipher = AES.new(accountServerSecret, mode=AES.MODE_CBC, IV=iv)
    token = json.loads(cipher.decrypt(cipherText).replace(b'\x00', b'').decode('utf-8'))
    for key in ('timestamp', 'userid', 'accesslevel'):
        if (key not in token) or (not isinstance(token[key], int)):
            raise ValueError('Invalid token.')

    if int(time.time()) - token['timestamp'] > 1800:
        raise ValueError('This token has expired.')

    return token


class PlayTests(AccountTestCase):

    def play_token(self, body):
        match = re.search(r'<code id="play-token">([^<]+)</code>', body)
        self.assertIsNotNone(match, body)
        return match.group(1)

    def test_play_needs_a_sign_in(self):
        response = self.get('/play')
        self.assertEqual(response.code, 302)
        self.assertEqual(response.headers['Location'], '/account/login?next=%2Fplay')

    def test_play_token_decrypts_the_way_the_game_reads_it(self):
        user_id = self.create_user(access_level=300)
        self.sign_in_as(user_id)
        response = self.get('/play')
        self.assertEqual(response.code, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        body = self.body(response)
        token = self.play_token(body)

        decoded = decrypt_like_the_game(token, 'test-account-secret')
        self.assertEqual(decoded['userid'], user_id)
        self.assertEqual(decoded['accesslevel'], 300)
        self.assertLessEqual(abs(decoded['timestamp'] - time.time()), 5)
        with self.assertRaises(Exception):
            decrypt_like_the_game(token, 'a-different-secret')

        # launch commands for each system, with the token and the game server:
        self.assertIn('set "POC_TOKEN=%s"' % token, body)
        self.assertIn('$env:POC_GAMESERVER = "127.0.0.1"', body)
        self.assertIn('export POC_TOKEN="%s"' % token, body)
        self.assertNotIn(token, response.effective_url)
        self.assertIn('30 minutes', body)
        self.assertIn('data-copy="play-token"', body)

    def test_long_secrets_are_truncated_like_the_game_does(self):
        self._app.config._dictionary['game'] = dict(self._app.config['game'],
            account_server_secret='a-very-long-account-server-secret')
        self.sign_in_as(self.create_user())
        token = self.play_token(self.body(self.get('/play')))
        self.assertEqual(decrypt_like_the_game(token, 'a-very-long-account-server-secret')['accesslevel'], 100)

    def test_unverified_players_cant_play_when_verification_is_required(self):
        self._app.config._dictionary['accounts'] = {'require_email_verification': True}
        self.sign_in_as(self.create_user(email_verified=False))
        response = self.get('/play')
        self.assertEqual(response.code, 403)
        body = self.body(response)
        self.assertIn('Verify your email first', body)
        self.assertIn('action="/account/resend-verification"', body)
        self.assertNotIn('play-token', body)

    def test_unverified_players_can_play_when_verification_is_optional(self):
        self.sign_in_as(self.create_user(email_verified=False))
        self.assertEqual(self.get('/play').code, 200)

    def test_no_tokens_without_an_account_server_secret(self):
        self._app.config._dictionary['game'] = {'account_server_secret': '', 'gameserver': '127.0.0.1'}
        self.sign_in_as(self.create_user())
        response = self.get('/play')
        self.assertEqual(response.code, 503)
        self.assertIn('Play tokens are unavailable', self.body(response))


class StaffTests(AccountTestCase):

    def setUp(self):
        super().setUp()
        self.player_id = self.create_user('bootstrap')
        self.moderator_id = self.create_user('norrington', access_level=300)
        self.admin_id = self.create_user('tiadalma', access_level=600)

    def audit(self):
        return self.database.query('SELECT * FROM account_audit ORDER BY id')

    def test_players_cant_see_staff_pages(self):
        self.sign_in_as(self.player_id)
        self.assertEqual(self.get('/staff/users').code, 403)
        self.assertEqual(self.post('/staff/users/%d/ban' % self.moderator_id, {'reason': 'x'}).code, 403)

    def test_search(self):
        self.sign_in_as(self.moderator_id)
        body = self.body(self.get('/staff/users?q=boot'))
        self.assertIn('/staff/users/%d' % self.player_id, body)
        self.assertNotIn('/staff/users/%d"' % self.admin_id, body)
        self.assertIn('tiadalma', self.body(self.get('/staff/users')))
        self.assertIn('bootstrap', self.body(self.get('/staff/users?q=%d' % self.player_id)))
        # LIKE wildcards are matched literally:
        self.assertIn('No accounts found', self.body(self.get('/staff/users?q=%25')))

    def test_view_user(self):
        self.sign_in_as(self.moderator_id)
        body = self.body(self.get('/staff/users/%d' % self.player_id))
        self.assertIn('bootstrap@example.com', body)
        self.assertIn('/staff/users/%d/ban' % self.player_id, body)
        self.assertNotIn('/access', body)
        self.assertEqual(self.get('/staff/users/9999').code, 404)

    def test_ban_and_unban(self):
        self.sign_in_as(self.moderator_id)
        player_session = security.hash_token('player-session')
        self.database.execute('INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)',
            (player_session, self.player_id, db.now(), db.now() + 60))

        self.post('/staff/users/%d/ban' % self.player_id, {'reason': ''})
        self.assertFalse(self.user(self.player_id)['banned'])

        self.post('/staff/users/%d/ban' % self.player_id, {'reason': 'Griefing <b>everyone</b>'})
        player = self.user(self.player_id)
        self.assertTrue(player['banned'])
        self.assertEqual(player['ban_reason'], 'Griefing <b>everyone</b>')
        self.assertIsNone(self.database.query_one('SELECT * FROM sessions WHERE user_id = ?', (self.player_id,)))
        body = self.body(self.get('/staff/users/%d' % self.player_id))
        self.assertIn('Griefing &lt;b&gt;everyone&lt;/b&gt;', body)

        self.post('/staff/users/%d/unban' % self.player_id, {'reason': 'Appealed'})
        self.assertFalse(self.user(self.player_id)['banned'])
        self.assertEqual([(row['action'], row['staff_username'], row['target_username']) for row in self.audit()],
            [('ban', 'norrington', 'bootstrap'), ('unban', 'norrington', 'bootstrap')])

    def test_staff_cant_ban_their_equals_or_themselves(self):
        other_moderator = self.create_user('gillette', access_level=300)
        self.sign_in_as(self.moderator_id)
        self.post('/staff/users/%d/ban' % other_moderator, {'reason': 'Mutiny'})
        self.post('/staff/users/%d/ban' % self.admin_id, {'reason': 'Mutiny'})
        self.post('/staff/users/%d/ban' % self.moderator_id, {'reason': 'Mutiny'})
        self.assertEqual(self.database.query_one('SELECT COUNT(*) AS count FROM users WHERE banned = 1')['count'], 0)
        self.assertEqual(self.audit(), [])

    def test_only_admins_change_access_levels(self):
        self.sign_in_as(self.moderator_id)
        self.assertEqual(self.post('/staff/users/%d/access' % self.player_id, {'access_level': '300'}).code, 403)
        self.assertEqual(self.user(self.player_id)['access_level'], 100)

    def test_admins_change_access_levels_up_to_their_own(self):
        self.sign_in_as(self.admin_id)
        self.assertIn('/staff/users/%d/access' % self.player_id,
            self.body(self.get('/staff/users/%d' % self.player_id)))

        self.post('/staff/users/%d/access' % self.player_id, {'access_level': '400'})
        self.assertEqual(self.user(self.player_id)['access_level'], 400)

        for level in ('700', '150', 'lots'):
            self.post('/staff/users/%d/access' % self.player_id, {'access_level': level})
            self.assertEqual(self.user(self.player_id)['access_level'], 400, level)

        self.post('/staff/users/%d/access' % self.admin_id, {'access_level': '100'})
        self.assertEqual(self.user(self.admin_id)['access_level'], 600)
        self.assertEqual([(row['action'], row['details']) for row in self.audit()], [('access', '100 -> 400')])


class HelperTests(unittest.TestCase):

    def test_safe_next_url(self):
        for safe in ('/', '/play', '/account/settings?tab=email'):
            self.assertEqual(accounts.safe_next_url(safe), safe)

        for unsafe in ('', None, '//evil.example', 'https://evil.example', '/\\evil.example', 'play',
                       '/\nSet-Cookie: x', 'javascript:alert(1)'):
            self.assertIsNone(accounts.safe_next_url(unsafe), unsafe)

    def test_rate_limiter_window(self):
        limiter = accounts.RateLimiter(2, 60)
        with mock.patch('time.monotonic', return_value=1000.0):
            limiter.hit('a')
            self.assertFalse(limiter.is_limited('a'))
            limiter.hit('a')
            self.assertTrue(limiter.is_limited('a'))
            self.assertFalse(limiter.is_limited('b'))

        with mock.patch('time.monotonic', return_value=1061.0):
            self.assertFalse(limiter.is_limited('a'))

        limiter.hit('a')
        limiter.hit('a')
        limiter.reset('a')
        self.assertFalse(limiter.is_limited('a'))

    def test_describe_device(self):
        self.assertEqual(accounts.describe_device('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Version/17.0 '
            'Safari/605.1.15'), 'Safari on macOS')
        self.assertEqual(accounts.describe_device(''), 'Unknown device')
