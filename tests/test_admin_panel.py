import json
import os
import queue
import secrets
import subprocess
import threading
import unittest
import xmlrpc.client

from pirates import db, page
from pirates.pages import staff
from tests.test_status import ONLINE_WITH_STATS, StatusTestCase
from tests.helpers import WebsiteTestCase


class AdminDashboardTests(StatusTestCase):
    def create_fixture_user(self, **kwargs):
        return self.create_user('crew_' + secrets.token_hex(5), **kwargs)

    def sign_in_admin(self):
        user_id = self.create_fixture_user(access_level=page.ACCESS_ADMIN)
        self.sign_in_as(user_id)
        return user_id

    def test_only_administrators_can_read_dashboard_or_use_controls(self):
        self.assertEqual(self.get('/staff/admin').code, 302)
        self.assertEqual(self.post('/staff/game/message', {'message': 'Hello', 'confirm': 'yes'}).code, 403)
        for level in (page.ACCESS_PLAYER, page.ACCESS_MODERATOR, page.ACCESS_LEAD_GAME_MASTER):
            user_id = self.create_fixture_user(access_level=level)
            self.sign_in_as(user_id)
            self.assertEqual(self.get('/staff/admin').code, 403)
            self.assertEqual(self.post('/staff/game/message', {'message': 'Hello', 'confirm': 'yes'}).code, 403)
            self.assertEqual(self.post('/staff/game/kick', {'target_type': 'everyone', 'confirm': 'yes'}).code, 403)
        self.assertNotIn('href="/staff/admin"', self.body(self.get('/staff')))
        banned = self.create_fixture_user(access_level=page.ACCESS_ADMIN, banned=True)
        self.sign_in_as(banned)
        self.assertEqual(self.get('/staff/admin').code, 302)

    def test_access_revocation_takes_effect_for_an_existing_session(self):
        operator = self.sign_in_admin()
        cluster = self.set_status(None)
        self.assertEqual(self.get('/staff/admin').code, 200)
        self.database.execute('UPDATE users SET access_level = ? WHERE id = ?', (page.ACCESS_GAME_MASTER, operator))
        self.assertEqual(self.get('/staff/admin').code, 403)
        self.assertEqual(self.post('/staff/game/message', {'message': 'Hello', 'confirm': 'yes'}).code, 403)
        self.assertEqual(self.post('/staff/game/holiday',
            {'action': 'start', 'holiday_id': '13', 'hours': '24', 'confirm': 'yes'}).code, 403)
        self.assertEqual(cluster.calls, [])

    def test_dashboard_uses_existing_aggregates_and_live_game_statistics(self):
        now = db.now()
        operator = self.sign_in_admin()
        verified = self.create_fixture_user()
        unverified = self.create_fixture_user(email_verified=False)
        banned = self.create_fixture_user(banned=True)
        self.database.execute('UPDATE users SET created_at = ?, last_login_at = ? WHERE id = ?',
            (now - 3 * 86400, now - 100, verified))
        self.database.execute('UPDATE users SET created_at = ?, last_login_at = ? WHERE id = ?',
            (now - 10 * 86400, now - 8 * 86400, unverified))
        self.database.execute('UPDATE users SET last_login_at = ? WHERE id = ?', (now - 50, operator))
        self.database.execute('UPDATE users SET created_at = ? WHERE id = ?', (now - 86400, banned))
        self.database.execute("INSERT INTO name_requests (avatar_id, name, status, created_at) "
            "VALUES (1, 'Pending', 'PENDING', ?)", (now,))
        self.database.execute("INSERT INTO name_requests (avatar_id, name, status, created_at, reviewed_at) "
            "VALUES (2, 'Reviewed', 'APPROVED', ?, ?)", (now - 200, now - 100))
        self.set_status(ONLINE_WITH_STATS)
        response = self.get('/staff/admin')
        self.assertEqual(response.code, 200)
        self.assertIn('no-store', response.headers['Cache-Control'])
        body = self.body(response)
        self.assertRegex(body, r'staff-stat-value">4</span><span class="staff-stat-label">website accounts')
        self.assertRegex(body, r'staff-stat-value">3</span><span class="staff-stat-label">registrations in the last')
        self.assertRegex(body, r'staff-stat-value">2</span><span class="staff-stat-label">accounts signed in')
        self.assertIn('Verified accounts</span><strong>3</strong>', body)
        self.assertIn('Unverified accounts</span><strong>1</strong>', body)
        self.assertIn('Banned accounts</span><strong>1</strong>', body)
        self.assertIn('Name requests reviewed in the last 7 days</span><strong>1</strong>', body)
        self.assertIn('Registrations by day (UTC)', body)
        self.assertIn('Peak since restart', body)
        self.assertIn('1,234', body)
        self.assertIn('Tortuga &lt;b&gt;', body)
        self.assertIn('pirates created today (UTC)', body)
        self.assertIn('action="/staff/game/message"', body)
        self.assertIn('action="/staff/game/kick"', body)
        self.assertIn('legacy unsigned RPC', body)
        self.assertIn('href="/staff/admin"', self.body(self.get('/staff')))
        self.assertNotIn(self.database.query_one('SELECT email FROM users WHERE id = ?', (verified,))['email'], body)
        self.assertNotIn('password_hash', body)

    def test_news_counts_follow_when_scheduled_posts_actually_publish(self):
        now = db.now()
        self.sign_in_admin()
        published = self.database.query_one("SELECT COUNT(*) AS count FROM news_posts "
            "WHERE status != 'draft' AND published_at <= ?", (now,))['count']
        for slug, timestamp in (('already-live', now - 60), ('upcoming', now + 3600)):
            self.database.execute("INSERT INTO news_posts (title, slug, category, status, created_at, updated_at, "
                "published_at) VALUES (?, ?, 'announcement', 'scheduled', ?, ?, ?)",
                (slug, slug, now, now, timestamp))
        body = self.body(self.get('/staff/admin'))
        self.assertIn('News posts (published / scheduled / draft)</span><strong>%d / 1 / 0</strong>'
            % (published + 1), body)

    def test_existing_account_moderation_appears_in_admin_audit(self):
        self.sign_in_admin()
        target = self.create_fixture_user()
        self.post('/staff/users/%d/access' % target, {'access_level': str(page.ACCESS_GAME_MASTER)})
        row = self.database.query_one('SELECT * FROM account_audit WHERE target_user_id = ?', (target,))
        self.assertEqual((row['action'], row['details']), ('access', '100 -> 400'))
        body = self.body(self.get('/staff/admin'))
        self.assertIn('Recent account moderation', body)
        self.assertIn(row['target_username'], body)
        self.assertIn('100 -&gt; 400', body)

    def test_unknown_stale_offline_and_partial_game_data_are_not_zeroed(self):
        self.sign_in_admin()
        cluster = self.set_status(None)
        self.assertIn('Game status is unavailable', self.body(self.get('/staff/admin')))
        cluster.status = dict(ONLINE_WITH_STATS, updated_at=db.now() - 1000)
        self.assertIn('Game status is unavailable', self.body(self.get('/staff/admin')))
        self.assertNotIn('Peak since restart', self.body(self.get('/staff/admin')))
        self.set_status({'online': False, 'population': 0, 'districts': [], 'stats': None})
        body = self.body(self.get('/staff/admin'))
        self.assertIn('No live districts or game RPC unavailable', body)
        self.assertIn('Game analytics are unavailable', body)
        self.set_status({'online': True, 'population': 2, 'districts': [], 'stats': None})
        self.assertIn('Live game statistics are unavailable', self.body(self.get('/staff/admin')))

    def test_dashboard_warns_about_legacy_and_invalid_signing_configuration(self):
        self.sign_in_admin()
        self.set_status(None)
        game = self._app.config['game']
        self.assertIn('legacy unsigned RPC', self.body(self.get('/staff/admin')))
        secret = secrets.token_hex(32)
        game['broadcast_secret'] = secret
        body = self.body(self.get('/staff/admin'))
        self.assertIn('disabled to prevent an unsigned downgrade', body)
        self.assertNotIn(secret, body)
        game['admin_rpc_mode'] = 'signed'
        self.assertIn('Each signed game control needs its own matching secret', self.body(self.get('/staff/admin')))
        game['kick_secret'] = secret
        self.assertIn('secrets must be different', self.body(self.get('/staff/admin')))
        game['admin_rpc_mode'] = 'unexpected'
        self.assertIn('Invalid game.admin_rpc_mode', self.body(self.get('/staff/admin')))

    def test_controls_require_csrf_confirmation_and_valid_single_line_content(self):
        self.sign_in_admin()
        cluster = self.set_status(None)
        response = self.request('/staff/game/message', method='POST', body='message=Hello&confirm=yes')
        self.assertEqual(response.code, 403)
        response = self.request('/staff/game/kick', method='POST', body='target_type=everyone&confirm=yes')
        self.assertEqual(response.code, 403)
        self.post('/staff/game/message', {'message': 'Hello'})
        for message in ('', ' ' * 3, 'x' * 401, 'two\nlines', 'null\x00byte', 'reverse\u202etext'):
            with self.subTest(message=repr(message)):
                self.post('/staff/game/message', {'message': message, 'confirm': 'yes'})
        self.assertEqual(cluster.calls, [])
        self.assertEqual(self.database.query('SELECT * FROM staff_audit'), [])
        response = self.post('/staff/game/message', {'message': '  Maintenance soon.  ', 'confirm': 'yes',
            'return_to': 'admin'})
        self.assertEqual(response.headers['Location'], '/staff/admin#game')
        self.assertEqual(cluster.calls, [('admin.broadcastSystemMessage', 'Maintenance soon.')])
        row = self.database.query_one('SELECT * FROM staff_audit')
        self.assertEqual((row['action'], row['details']), ('game.system_message', 'Maintenance soon. (submitted)'))
        body = self.body(self.get('/staff/admin'))
        self.assertIn('client delivery is not acknowledged', body)

    def test_message_at_the_limit_is_accepted(self):
        self.sign_in_admin()
        cluster = self.set_status(None)
        message = 'x' * 400
        self.post('/staff/game/message', {'message': message, 'confirm': 'yes'})
        self.assertEqual(cluster.calls, [('admin.broadcastSystemMessage', message)])

    def test_failed_or_unconfigured_game_actions_are_audited_and_not_reported_successful(self):
        self.sign_in_admin()
        cluster = self.set_status(None)
        cluster.fail = True
        self.post('/staff/game/message', {'message': 'Maintenance soon.', 'confirm': 'yes', 'return_to': 'admin'})
        audit = self.database.query_one('SELECT * FROM staff_audit')
        self.assertIn('unconfirmed:', audit['details'])
        body = self.body(self.get('/staff/admin'))
        self.assertIn('Could not confirm', body)
        self.assertIn('may have been submitted', body)
        self.assertNotIn('accepted the system message', body)
        cluster.enabled = False
        self.post('/staff/game/message', {'message': 'Another notice.', 'confirm': 'yes', 'return_to': 'admin'})
        row = self.database.query_one('SELECT * FROM staff_audit ORDER BY id DESC')
        self.assertIn('game.rpc_url is not set', row['details'])

    def test_audit_attempt_is_recorded_before_contacting_the_game(self):
        self.sign_in_admin()
        cluster = self.set_status(None)
        seen = []

        async def submit(action, *args):
            seen.append(self.database.query_one('SELECT details FROM staff_audit')['details'])
            return {'code': 200}

        cluster.admin_call = submit
        self.post('/staff/game/message', {'message': 'Notice', 'confirm': 'yes'})
        self.assertEqual(seen, ['Notice (pending)'])
        self.assertEqual(self.database.query_one('SELECT details FROM staff_audit')['details'], 'Notice (submitted)')

    def test_staff_can_read_holiday_details_but_only_admins_can_change_them(self):
        self.sign_in_as(self.create_fixture_user(access_level=page.ACCESS_MODERATOR))
        cluster = self.set_status(dict(ONLINE_WITH_STATS, holiday_districts=[
            {'name': 'Abassa', 'holidays': [13]},
            {'name': 'Cortola <b>', 'holidays': []},
            {'name': 'Old district', 'holidays': None},
        ]))
        body = self.body(self.get('/staff'))
        self.assertIn('Holidays &amp; events', body)
        self.assertIn('Halloween', body)
        self.assertIn('Jolly Curse', body)
        self.assertIn('Abassa', body)
        self.assertIn('Old district', body)
        self.assertIn('Unknown', body)
        self.assertNotIn('action="/staff/game/holiday"', body)
        response = self.post('/staff/game/holiday',
            {'action': 'start', 'holiday_id': '13', 'hours': '24', 'confirm': 'yes'})
        self.assertEqual(response.code, 403)
        self.assertEqual(cluster.calls, [])

    def test_holiday_state_distinguishes_active_partial_and_missing_reports(self):
        def state(reports, holiday_id):
            status = {'online': True, 'holiday_districts': reports}
            return next(holiday for holiday in staff.holiday_views(status) if holiday['id'] == holiday_id)

        one = {'name': 'Abassa', 'holidays': [13]}
        two = {'name': 'Cortola', 'holidays': []}
        unknown = {'name': 'Old district', 'holidays': None}
        self.assertEqual(state([one], 13)['state'], 'Active')
        self.assertEqual(state([two], 13)['state'], 'Inactive')
        self.assertEqual(state([one, two], 13)['state'], 'Partly active')
        partial = state([one, two, unknown], 13)
        self.assertEqual(partial['state'], 'Partly active / unknown')
        self.assertEqual(partial['active'], ['Abassa'])
        self.assertEqual(partial['inactive'], ['Cortola'])
        self.assertEqual(partial['unknown'], ['Old district'])
        self.assertEqual(state([two, unknown], 13)['state'], 'Unknown')
        self.assertEqual(state([], 13)['state'], 'Unknown')
        self.assertEqual(staff.holiday_views({'online': False, 'holiday_districts': [two]})[0]['state'], 'Unknown')

    def test_holiday_controls_validate_and_audit_submitted_actions(self):
        self.sign_in_admin()
        cluster = self.set_status(None)
        body = self.body(self.get('/staff'))
        self.assertIn('Holiday status is unavailable', body)
        self.assertIn('action="/staff/game/holiday"', body)
        response = self.request('/staff/game/holiday', method='POST',
            body='action=start&holiday_id=13&hours=24&confirm=yes')
        self.assertEqual(response.code, 403)
        for action, holiday_id, hours, confirm in (
                ('start', '8', '24', 'yes'), ('start', '13', '0', 'yes'),
                ('start', '13', '-1', 'yes'), ('start', '13', '8761', 'yes'),
                ('start', '13', '1.5', 'yes'), ('start', '13', '24', ''),
                ('stop', '9999', '', 'yes'), ('other', '13', '', 'yes')):
            with self.subTest(action=action, holiday_id=holiday_id, hours=hours):
                self.post('/staff/game/holiday', {'action': action, 'holiday_id': holiday_id,
                    'hours': hours, 'confirm': confirm})
        self.assertEqual(cluster.calls, [])
        self.assertEqual(self.database.query('SELECT * FROM staff_audit'), [])

        response = self.post('/staff/game/holiday',
            {'action': 'start', 'holiday_id': '20', 'hours': '24', 'confirm': 'yes'})
        self.assertEqual(response.headers['Location'], '/staff?holiday_feedback=1#holidays')
        self.post('/staff/game/holiday', {'action': 'stop', 'holiday_id': '20', 'confirm': 'yes'})
        self.assertEqual(cluster.calls, [('admin.startHoliday', 20, 86400), ('admin.stopHoliday', 20)])
        rows = self.database.query('SELECT action, target, details FROM staff_audit ORDER BY id')
        self.assertEqual([row['action'] for row in rows], ['game.holiday.start', 'game.holiday.stop'])
        self.assertTrue(all('(submitted)' in row['details'] for row in rows))
        body = self.body(self.get('/staff?holiday_feedback=1'))
        self.assertIn('not acknowledged', body.split('id="holidays"', 1)[1])

    def test_failed_holiday_requests_are_unconfirmed_and_audited(self):
        self.sign_in_admin()
        cluster = self.set_status(None)
        cluster.fail = True
        self.post('/staff/game/holiday', {'action': 'stop', 'holiday_id': '13', 'confirm': 'yes'})
        self.assertIn('unconfirmed:', self.database.query_one('SELECT details FROM staff_audit')['details'])
        self.assertIn('Could not confirm', self.body(self.get('/staff')))


GAME_REPO = os.environ.get('POC_ADMIN_GAME_REPO')
GAME_PYTHON = os.environ.get('POC_ADMIN_GAME_PYTHON')


@unittest.skipUnless(GAME_REPO and GAME_PYTHON, 'Set POC_ADMIN_GAME_REPO and POC_ADMIN_GAME_PYTHON for cross-repo RPC')
class RealGameFixture(WebsiteTestCase):
    require_signatures = False

    def setUp(self):
        self.secret = secrets.token_hex(32)
        self.kick_secret = secrets.token_hex(32)
        self.holiday_secret = secrets.token_hex(32)
        env = dict(os.environ, POC_ADMIN_TEST_SECRET=self.secret, POC_ADMIN_TEST_KICK_SECRET=self.kick_secret,
            POC_ADMIN_TEST_HOLIDAY_SECRET=self.holiday_secret,
            POC_ADMIN_TEST_REQUIRE_SIGNED='1' if self.require_signatures else '0', PYTHONDONTWRITEBYTECODE='1')
        self.process = subprocess.Popen([GAME_PYTHON, '-m', 'tests.test_admin_rpc', '--serve'],
            cwd=GAME_REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.addCleanup(self.stop_game)
        ready = queue.Queue()

        def drain():
            for line in self.process.stdout:
                if line.startswith('ADMIN_RPC_TEST_PORT='):
                    ready.put(int(line.split('=', 1)[1]))

        self.reader = threading.Thread(target=drain, daemon=True)
        self.reader.start()
        try:
            port = ready.get(timeout=20)
        except queue.Empty:
            self.fail('The real game RPC fixture did not start.')
        self.url = 'http://127.0.0.1:%d/PRPC2' % port
        self.config_overrides = {'game': {'rpc_url': self.url, 'rpc_timeout': 2, 'admin_rpc_mode': 'signed',
            'broadcast_secret': self.secret, 'kick_secret': self.kick_secret, 'holiday_secret': self.holiday_secret}}
        super().setUp()
        self.sign_in_as(self.create_user('crew_' + secrets.token_hex(5), access_level=page.ACCESS_ADMIN))

    def stop_game(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.reader.join(timeout=5)
        self.process.stdout.close()

    def tearDown(self):
        if self._app.game_cluster is not None:
            self._app.game_cluster.stop()
        super().tearDown()

    def packets(self):
        with xmlrpc.client.ServerProxy(self.url) as game:
            return json.loads(game.test.snapshot())['packets']

    def game_snapshot(self):
        with xmlrpc.client.ServerProxy(self.url) as game:
            return json.loads(game.test.snapshot())


class RealGameForwardingTests(RealGameFixture):

    def test_browser_to_real_game_system_datagram_and_authenticated_kick(self):
        self.assertEqual(self.get('/staff/admin').code, 200)
        message = 'The game server is rebooting for an update.'
        response = self.post('/staff/game/message', {'message': message, 'confirm': 'yes', 'return_to': 'admin'})
        self.assertEqual(response.code, 302)
        packets = self.packets()
        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0]['channel'], 10)
        self.assertEqual(packets[0]['client_type'], 10)
        self.assertEqual(packets[0]['message'], '[System] ' + message)
        self.assertEqual(self.database.query_one('SELECT details FROM staff_audit')['details'], message + ' (submitted)')

        unicode_message = 'Avast, café! ⚓'
        self.post('/staff/game/message', {'message': unicode_message, 'confirm': 'yes', 'return_to': 'admin'})
        self.assertEqual(self.packets()[1]['message'], '[System] ' + unicode_message)
        self.post('/staff/game/kick', {'target_type': 'avatar', 'target': '123', 'confirm': 'yes',
            'return_to': 'admin'})
        self.assertEqual(self.packets()[2]['channel'], (1 << 32) + 123)

    def test_signed_and_legacy_website_messages_have_identical_single_prefixes(self):
        self.get('/staff/admin')
        cluster = self._app.game_cluster
        for message in ('Avast, café! ⚓', '[System] Already labelled', '[SYSTEM]\u00a0Already labelled', '[System]'):
            for mode in ('signed', 'legacy'):
                cluster.admin_rpc_mode = mode
                cluster.broadcast_secret = self.secret if mode == 'signed' else ''
                cluster.kick_secret = self.kick_secret if mode == 'signed' else ''
                cluster.holiday_secret = self.holiday_secret if mode == 'signed' else ''
                self.post('/staff/game/message', {'message': message, 'confirm': 'yes', 'return_to': 'admin'})
            signed, legacy = self.packets()[-2:]
            self.assertEqual(signed['message'], legacy['message'])
            self.assertEqual(signed['message'].count('[System]'), 1)

    def test_holiday_controls_reach_real_game_in_signed_and_legacy_modes(self):
        self.get('/staff')
        self.assertEqual(sorted(staff.HOLIDAYS), self.game_snapshot()['holiday_ids'])
        cluster = self._app.game_cluster
        for mode in ('signed', 'legacy'):
            cluster.admin_rpc_mode = mode
            cluster.broadcast_secret = self.secret if mode == 'signed' else ''
            cluster.kick_secret = self.kick_secret if mode == 'signed' else ''
            cluster.holiday_secret = self.holiday_secret if mode == 'signed' else ''
            self.post('/staff/game/holiday',
                {'action': 'start', 'holiday_id': '20', 'hours': '24', 'confirm': 'yes'})
            self.post('/staff/game/holiday', {'action': 'stop', 'holiday_id': '20', 'confirm': 'yes'})
        self.assertEqual(self.game_snapshot()['holidays'], [
            ['startHoliday', [20, 86400, True]], ['stopHoliday', [20]],
            ['startHoliday', [20, 86400, True]], ['stopHoliday', [20]],
        ])

    def test_wrong_holiday_secret_does_not_fall_back_to_legacy(self):
        self.get('/staff')
        self._app.game_cluster.holiday_secret = secrets.token_hex(32)
        self.post('/staff/game/holiday', {'action': 'start', 'holiday_id': '13', 'hours': '24', 'confirm': 'yes'})
        self.assertEqual(self.game_snapshot()['holidays'], [])
        self.assertIn('unconfirmed:', self.database.query_one('SELECT details FROM staff_audit')['details'])
        self.assertIn('Could not confirm', self.body(self.get('/staff')))

    def test_wrong_secret_and_server_outage_are_visible_and_audited(self):
        self.get('/staff/admin')
        self._app.game_cluster.broadcast_secret = secrets.token_hex(32)
        self.post('/staff/game/message', {'message': 'Wrong key', 'confirm': 'yes', 'return_to': 'admin'})
        self.assertEqual(self.packets(), [])
        self.assertIn('unconfirmed', self.database.query_one('SELECT details FROM staff_audit')['details'])
        self.assertIn('Could not confirm', self.body(self.get('/staff/admin')))

        self._app.game_cluster.broadcast_secret = self.secret
        self.process.terminate()
        self.process.wait(timeout=5)
        self.post('/staff/game/message', {'message': 'Game down', 'confirm': 'yes', 'return_to': 'admin'})
        self.assertIn('unconfirmed', self.database.query_one('SELECT details FROM staff_audit ORDER BY id DESC')['details'])
        body = self.body(self.get('/staff/admin'))
        self.assertIn('Could not confirm', body)
        self.assertNotIn('accepted the system message', body)


class SignedOnlyGameForwardingTests(RealGameFixture):
    require_signatures = True

    def test_strict_game_accepts_signed_and_reports_legacy_misconfiguration(self):
        self.get('/staff/admin')
        self.post('/staff/game/message', {'message': 'Signed notice', 'confirm': 'yes', 'return_to': 'admin'})
        self.assertEqual(self.packets()[0]['message'], '[System] Signed notice')
        game = self._app.config['game']
        game.update(admin_rpc_mode='legacy', broadcast_secret='', kick_secret='')
        cluster = self._app.game_cluster
        cluster.admin_rpc_mode, cluster.broadcast_secret, cluster.kick_secret, cluster.holiday_secret = 'legacy', '', '', ''
        self.post('/staff/game/message', {'message': 'Legacy notice', 'confirm': 'yes', 'return_to': 'admin'})
        self.assertEqual(len(self.packets()), 1)
        row = self.database.query_one('SELECT details FROM staff_audit ORDER BY id DESC')
        self.assertIn('Signed administration is required', row['details'])
        self.assertIn('Could not confirm', self.body(self.get('/staff/admin')))

    def test_strict_game_rejects_unsigned_holiday_action(self):
        self.get('/staff')
        cluster = self._app.game_cluster
        cluster.admin_rpc_mode, cluster.broadcast_secret, cluster.kick_secret, cluster.holiday_secret = 'legacy', '', '', ''
        self.post('/staff/game/holiday', {'action': 'start', 'holiday_id': '1', 'hours': '24', 'confirm': 'yes'})
        self.assertEqual(self.game_snapshot()['holidays'], [])
        self.assertIn('Signed administration is required',
            self.database.query_one('SELECT details FROM staff_audit ORDER BY id DESC')['details'])
