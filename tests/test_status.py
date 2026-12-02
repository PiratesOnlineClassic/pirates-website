import json
import time

from pirates import db, game_cluster, page, pages
from tests.helpers import WebsiteTestCase

XSRF_TOKEN = '5eedc0ffee5eedc0ffee5eedc0ffee00'

ONLINE = {
    'online': True,
    'population': 162,
    'districts': [
        {'name': 'Abassa', 'population': 12, 'status': 'open'},
        {'name': 'Cortola <b>', 'population': 150, 'status': 'busy'},
    ],
}

ONLINE_WITH_STATS = dict(ONLINE, stats=game_cluster.parse_stats({
    'serverVersion': 'poc-alpha-1.0.0', 'revision': 'c43f2dc', 'startedAt': 1700000000, 'uptime': 93784,
    'peakPopulation': 1234, 'peakTime': 1700000500,
    'areas': [{'name': 'Tortuga <b>', 'population': 9}, {'name': 'At Sea', 'population': 4}],
    'events': ['Double XP Holiday All'], 'guilds': 4, 'accounts': 321,
    'createdToday': {'accounts': 2, 'pirates': 5},
    'playerShips': 6, 'playerShipsDocked': 2, 'playerShipsAtSea': 4, 'npcShips': 50, 'flagships': 3,
    'enemies': 400, 'enemiesInCombat': 12, 'playersInCombat': 8,
}))

# WebsiteTestCase makes its database before the application loads the pages,
# load them first so their tables are registered:
pages.load_all()


class FakeCluster(object):
    """Stands in for the game cluster, recording the calls the staff pages make."""

    def __init__(self, status=None, fail=False):
        self.status = status
        self.fail = fail
        self.calls = []
        self.enabled = True
        self.interval = 30.0
        self.timeout = 5.0

    def start(self):
        pass

    def stop(self):
        pass

    async def call(self, method, *params):
        self.calls.append((method,) + params)
        if self.fail:
            raise game_cluster.GameClusterError('%s failed: connection refused' % method)

        return {'code': 200, 'message': 'Success'}

    async def admin_call(self, action, *params):
        return await self.call('admin.' + action, *params)


class StatusTestCase(WebsiteTestCase):

    def setUp(self):
        super().setUp()
        # a version 1 (plain hex) xsrf cookie, the forms post it back:
        self.cookies['_xsrf'] = XSRF_TOKEN

    def set_status(self, status):
        if status is not None:
            status = dict(status, updated_at=int(time.time()) - 12)

        self._app.game_cluster = FakeCluster(status)
        return self._app.game_cluster


class StatusPageTests(StatusTestCase):

    def test_online(self):
        self.set_status(ONLINE)
        response = self.get('/status')
        self.assertEqual(response.code, 200)
        body = self.body(response)
        self.assertIn('Online', body)
        self.assertIn('162', body)
        self.assertIn('Abassa', body)
        self.assertIn('Cortola &lt;b&gt;', body)
        self.assertIn('Busy', body)
        self.assertIn('12 seconds ago', body)
        self.assertIn('class="active"', body.split('/status"', 1)[1][:40])

    def test_live_statistics(self):
        self.set_status(ONLINE_WITH_STATS)
        body = self.body(self.get('/status'))
        self.assertIn('Live from the Caribbean', body)
        self.assertIn('1,234', body)
        self.assertIn('Peak since restart', body)
        self.assertIn('4 at sea, 2 docked', body)
        self.assertIn('3 flagships', body)
        self.assertIn('12 in a fight', body)
        self.assertIn('1d 2h', body)
        self.assertIn('Tortuga &lt;b&gt;', body)
        self.assertIn('Double XP Holiday All', body)
        self.assertIn('New pirates today', body)
        self.assertIn('poc-alpha-1.0.0', body)

    def test_partial_statistics(self):
        self.set_status(dict(ONLINE, stats=game_cluster.parse_stats({'enemies': 7})))
        body = self.body(self.get('/status'))
        self.assertIn('Enemies roaming', body)
        self.assertNotIn('Guilds', body)
        self.assertNotIn('Uptime', body)
        self.assertIn('No pirates ashore or at sea right now', body)
        self.assertIn('No holiday events are running', body)

    def test_without_statistics(self):
        self.set_status(ONLINE)
        self.assertNotIn('Live from the Caribbean', self.body(self.get('/status')))

    def test_offline(self):
        self.set_status({'online': False, 'population': 0, 'districts': [], 'stats': ONLINE_WITH_STATS['stats']})
        body = self.body(self.get('/status'))
        self.assertIn('Offline', body)
        self.assertNotIn('Live from the Caribbean', body)
        self.assertIn('No districts are up', body)

    def test_before_the_first_poll(self):
        self.set_status(None)
        body = self.body(self.get('/status'))
        self.assertIn('Checking', body)

    def test_without_a_game_connection(self):
        # the test config has no game.rpc_url, so the cluster never polls:
        response = self.get('/status')
        self.assertEqual(response.code, 200)
        self.assertIsNotNone(self._app.game_cluster)
        self.assertFalse(self._app.game_cluster.enabled)
        self.assertIn('Checking', self.body(response))

    def test_maintenance_notices(self):
        self.set_status(ONLINE)
        now = db.now()
        self.database.execute('INSERT INTO status_notices (title, body, starts_at, ends_at, created_at) '
            'VALUES (?, ?, ?, ?, ?)', ('Patch <day>', 'New ships!', now + 3600, now + 7200, now))
        self.database.execute('INSERT INTO status_notices (title, body, starts_at, ends_at, created_at) '
            'VALUES (?, ?, ?, ?, ?)', ('Long gone', '', now - 7200, now - 3600, now))
        self.database.execute('INSERT INTO status_notices (title, body, starts_at, ends_at, created_at) '
            'VALUES (?, ?, ?, ?, ?)', ('Happening now', '', now - 60, None, now))
        body = self.body(self.get('/status'))
        self.assertIn('Planned maintenance: Patch &lt;day&gt;', body)
        self.assertIn('Maintenance underway: Happening now', body)
        self.assertNotIn('Long gone', body)


class StatusApiTests(StatusTestCase):

    def test_json(self):
        self.set_status(ONLINE)
        now = db.now()
        self.database.execute('INSERT INTO status_notices (title, body, starts_at, ends_at, created_at) '
            'VALUES (?, ?, ?, ?, ?)', ('Patch day', 'New ships!', now + 3600, None, now))
        response = self.get('/api/status')
        self.assertEqual(response.code, 200)
        self.assertTrue(response.headers['Content-Type'].startswith('application/json'))
        self.assertEqual(response.headers['Access-Control-Allow-Origin'], '*')
        self.assertIn('max-age=30', response.headers['Cache-Control'])
        data = json.loads(response.body)
        self.assertTrue(data['online'])
        self.assertEqual(data['population'], 162)
        self.assertEqual(data['districts'][1], {'name': 'Cortola <b>', 'population': 150, 'status': 'busy'})
        self.assertIsInstance(data['updated_at'], int)
        self.assertEqual(data['notices'], [{'title': 'Patch day', 'body': 'New ships!', 'starts_at': now + 3600,
            'ends_at': None, 'active': False}])

    def test_before_the_first_poll(self):
        self.set_status(None)
        data = json.loads(self.get('/api/status').body)
        self.assertEqual(data, {'online': None, 'population': 0, 'districts': [], 'stats': None, 'updated_at': None,
            'notices': []})

    def test_json_statistics(self):
        self.set_status(ONLINE_WITH_STATS)
        data = json.loads(self.get('/api/status').body)
        self.assertEqual(data['stats']['ships']['player_at_sea'], 4)
        self.assertEqual(data['stats']['areas'][0], {'name': 'Tortuga <b>', 'population': 9})
        self.assertEqual(data['stats']['created_today'], {'accounts': 2, 'pirates': 5})

        self.set_status(ONLINE)
        self.assertIsNone(json.loads(self.get('/api/status').body)['stats'])

    def test_internal_holiday_district_reports_are_not_in_public_json(self):
        self.set_status(dict(ONLINE, holiday_districts=[{'name': 'Abassa', 'holidays': [13]}]))
        self.assertNotIn('holiday_districts', json.loads(self.get('/api/status').body))

    def test_cors_preflight(self):
        response = self.request('/api/status', method='OPTIONS')
        self.assertEqual(response.code, 204)
        self.assertEqual(response.headers['Access-Control-Allow-Origin'], '*')
        self.assertIn('GET', response.headers['Access-Control-Allow-Methods'])

    def test_post_is_not_allowed(self):
        response = self.request('/api/status', method='POST', body='')
        self.assertIn(response.code, (403, 405))


class StaffDashboardTests(StatusTestCase):

    def sign_in(self, access_level, username='staffer'):
        user_id = self.create_user(username, access_level=access_level)
        self.sign_in_as(user_id)
        return user_id

    def test_requires_a_moderator(self):
        response = self.get('/staff')
        self.assertEqual(response.code, 302)
        self.assertIn('/account/login', response.headers['Location'])

        self.sign_in(page.ACCESS_PLAYER)
        self.assertEqual(self.get('/staff').code, 403)

    def test_dashboard(self):
        self.set_status(ONLINE)
        self.sign_in(page.ACCESS_MODERATOR)
        self.create_user('deckhand')
        self.database.execute("INSERT INTO name_requests (avatar_id, name, status, created_at) "
            "VALUES (1, 'Jack Sparrow', 'PENDING', ?)", (db.now(),))
        response = self.get('/staff')
        self.assertEqual(response.code, 200)
        body = self.body(response)
        self.assertRegex(body, r'staff-stat-value">1</span>\s*<span class="staff-stat-label">name waiting')
        self.assertRegex(body, r'staff-stat-value">2</span>\s*<span class="staff-stat-label">registered accounts')
        self.assertRegex(body, r'staff-stat-value">1</span>\s*<span class="staff-stat-label">sign in in the last')
        self.assertIn('162', body)
        for link in ('/staff/users', '/staff/news', '/staff/names'):
            self.assertIn('href="%s"' % link, body)
        # moderators don't get the admin controls or the notice form:
        self.assertNotIn('/staff/game/message', body)
        self.assertNotIn('Post a notice', body)
        # the news section seeds its launch posts:
        self.assertIn('Welcome Aboard, Pirates!', body)

    def test_admins_get_the_game_controls(self):
        self.sign_in(page.ACCESS_ADMIN)
        body = self.body(self.get('/staff'))
        self.assertIn('action="/staff/game/message"', body)
        self.assertIn('action="/staff/game/kick"', body)
        self.assertIn('Post a notice', body)

    def test_latest_news_when_the_news_table_exists(self):
        for slug, title, published_at in (('old', 'Old <news>', db.now() + 10), ('fresh', 'Fresh news', db.now() + 20)):
            self.database.execute("INSERT INTO news_posts (title, slug, category, status, created_at, updated_at, "
                "published_at) VALUES (?, ?, 'announcement', 'published', ?, ?, ?)",
                (title, slug, db.now(), db.now(), published_at))
        self.sign_in(page.ACCESS_MODERATOR)
        body = self.body(self.get('/staff'))
        self.assertIn('Old &lt;news&gt;', body)
        self.assertLess(body.index('Fresh news'), body.index('Old &lt;news&gt;'))

    def test_audit_log_shows_on_the_dashboard(self):
        self.sign_in(page.ACCESS_MODERATOR)
        self.database.execute("INSERT INTO staff_audit (username, action, target, details, created_at) "
            "VALUES ('someone', 'name.reject', 'avatar 5: <Bad>', 'rude', ?)", (db.now(),))
        body = self.body(self.get('/staff'))
        self.assertIn('name.reject', body)
        self.assertIn('avatar 5: &lt;Bad&gt;', body)


class StaffNoticeTests(StatusTestCase):

    def test_game_masters_post_and_remove_notices(self):
        self.sign_in_as(self.create_user('gm', access_level=page.ACCESS_GAME_MASTER))
        response = self.post('/staff/notices', {'action': 'add', 'title': 'Patch day', 'body': 'Ships!',
            'starts_at': '2030-01-02T03:04', 'ends_at': '2030-01-02T05:00'})
        self.assertEqual(response.code, 302)
        notice = self.database.query_one('SELECT * FROM status_notices')
        self.assertEqual(notice['title'], 'Patch day')
        self.assertEqual(notice['starts_at'], 1893553440)
        self.assertEqual(notice['ends_at'], 1893560400)
        self.assertIn('Patch day', self.body(self.get('/status')))

        self.post('/staff/notices', {'action': 'delete', 'id': str(notice['id'])})
        self.assertIsNone(self.database.query_one('SELECT * FROM status_notices'))
        actions = [row['action'] for row in self.database.query('SELECT action FROM staff_audit ORDER BY id')]
        self.assertEqual(actions, ['notice.add', 'notice.delete'])

    def test_bad_notices_are_refused(self):
        self.sign_in_as(self.create_user('gm', access_level=page.ACCESS_GAME_MASTER))
        self.post('/staff/notices', {'action': 'add', 'title': ''})
        self.post('/staff/notices', {'action': 'add', 'title': 'x', 'starts_at': 'tomorrow'})
        self.post('/staff/notices', {'action': 'add', 'title': 'x', 'starts_at': '2030-01-02T03:04',
            'ends_at': '2030-01-01T03:04'})
        self.assertIsNone(self.database.query_one('SELECT * FROM status_notices'))

    def test_moderators_cant_post_notices(self):
        self.sign_in_as(self.create_user('mod', access_level=page.ACCESS_MODERATOR))
        response = self.post('/staff/notices', {'action': 'add', 'title': 'Patch day'})
        self.assertEqual(response.code, 403)

    def test_xsrf_is_required(self):
        self.sign_in_as(self.create_user('gm', access_level=page.ACCESS_GAME_MASTER))
        response = self.request('/staff/notices', method='POST', body='action=add&title=x')
        self.assertEqual(response.code, 403)
        self.assertIsNone(self.database.query_one('SELECT * FROM status_notices'))


class StaffGameActionTests(StatusTestCase):

    def setUp(self):
        super().setUp()
        self.cluster = self.set_status(ONLINE)

    def sign_in_admin(self):
        self.sign_in_as(self.create_user('admin', access_level=page.ACCESS_ADMIN))

    def audit_rows(self):
        return self.database.query('SELECT * FROM staff_audit ORDER BY id')

    def test_system_message(self):
        self.sign_in_admin()
        response = self.post('/staff/game/message', {'message': 'Servers restart in 5 minutes!', 'confirm': 'yes'})
        self.assertEqual(response.code, 302)
        self.assertEqual(self.cluster.calls, [('admin.broadcastSystemMessage', 'Servers restart in 5 minutes!')])
        rows = self.audit_rows()
        self.assertEqual(rows[0]['action'], 'game.system_message')
        self.assertEqual(rows[0]['username'], 'admin')
        self.assertEqual(rows[0]['details'], 'Servers restart in 5 minutes! (submitted)')

    def test_system_message_needs_confirmation(self):
        self.sign_in_admin()
        self.post('/staff/game/message', {'message': 'Hello'})
        self.assertEqual(self.cluster.calls, [])
        self.assertEqual(self.audit_rows(), [])

    def test_kicks(self):
        self.sign_in_admin()
        self.post('/staff/game/kick', {'target_type': 'avatar', 'target': '100000001', 'confirm': 'yes'})
        self.post('/staff/game/kick', {'target_type': 'channel', 'target': '4000', 'message': 'Bye', 'confirm': 'yes'})
        self.post('/staff/game/kick', {'target_type': 'everyone', 'confirm': 'yes'})
        self.post('/staff/game/kick', {'target_type': 'avatar', 'target': 'abc', 'confirm': 'yes'})
        self.post('/staff/game/kick', {'target_type': 'avatar', 'target': '5'})
        self.assertEqual(self.cluster.calls, [
            ('admin.kickChannel', 100000001 + (1 << 32), 151, 'You have been logged out by an administrator.'),
            ('admin.kickChannel', 4000, 151, 'Bye'),
            ('admin.kickChannel', 10, 151, 'You have been logged out by an administrator.'),
        ])
        self.assertEqual([row['target'] for row in self.audit_rows()], ['avatar 100000001', 'channel 4000', 'everyone'])

    def test_failures_are_reported_and_audited(self):
        self.cluster.fail = True
        self.sign_in_admin()
        self.post('/staff/game/message', {'message': 'Hello', 'confirm': 'yes'})
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn('unconfirmed', rows[0]['details'])
        self.assertIn('Could not confirm', self.body(self.get('/staff')))

    def test_only_admins(self):
        self.sign_in_as(self.create_user('gm', access_level=page.ACCESS_LEAD_GAME_MASTER))
        self.assertEqual(self.post('/staff/game/message', {'message': 'Hi', 'confirm': 'yes'}).code, 403)
        self.assertEqual(self.post('/staff/game/kick', {'target_type': 'everyone', 'confirm': 'yes'}).code, 403)
        self.assertEqual(self.cluster.calls, [])
