import hashlib
import hmac
import json
import time
import urllib.request

from pirates import db, page, pages, security
from tests.helpers import TEST_CONFIG, WebsiteTestCase

SECRET = TEST_CONFIG['game']['account_server_secret']
XSRF_TOKEN = '5eedc0ffee5eedc0ffee5eedc0ffee00'

# WebsiteTestCase makes its database before the application loads the pages,
# load them first so their tables are registered:
pages.load_all()


class NamesTestCase(WebsiteTestCase):

    def setUp(self):
        super().setUp()
        self.cookies['_xsrf'] = XSRF_TOKEN

    def execute_http_request(self, url, secret=SECRET, timestamp=None, **extras):
        """
        A copy of the game's ClientServicesManagerUD.executeHttpRequest, with
        account-server-endpoint pointed at this site's /api/csm/. It returns the
        stripped answer, or None when the request failed.
        """

        def request_blocking():
            stamp = str(int(timestamp if timestamp is not None else time.time()))
            signature = hmac.new(secret.encode('utf-8'), stamp.encode('utf-8'), hashlib.sha256)
            request = urllib.request.Request(self.get_url('/api/csm/') + url)
            request.add_header('User-Agent', 'POC-CSM')
            request.add_header('X-CSM-Timestamp', stamp)
            request.add_header('X-CSM-Signature', signature.hexdigest())
            for k, v in list(extras.items()):
                request.add_header('X-CSM-' + k, v)
            try:
                response = urllib.request.urlopen(request).read()
            except:
                return None

            if isinstance(response, bytes):
                response = response.decode('utf-8', 'replace')

            return response.strip()

        async def run():
            return await self.io_loop.run_in_executor(None, request_blocking)

        return self.io_loop.run_sync(run, timeout=10)

    def csm_headers(self, secret=SECRET, timestamp=None, **extras):
        stamp = str(int(timestamp if timestamp is not None else time.time()))
        headers = {'User-Agent': 'POC-CSM', 'X-CSM-Timestamp': stamp,
                   'X-CSM-Signature': security.sign_csm_request(secret, stamp)}
        for name, value in extras.items():
            headers['X-CSM-' + name] = value

        return headers

    def add_request(self, avatar_id, name, status='PENDING', created_at=None):
        return self.database.insert('INSERT INTO name_requests (avatar_id, name, status, created_at) VALUES (?, ?, ?, ?)',
            (avatar_id, name, status, created_at if created_at is not None else db.now()))

    def request_row(self, request_id):
        return self.database.query_one('SELECT * FROM name_requests WHERE id = ?', (request_id,))


class AccountServerApiTests(NamesTestCase):

    def test_the_game_s_name_flow(self):
        # submitWishName:
        self.assertEqual(self.execute_http_request('names/append', ID='100000001', Name='Captain Redbeard'), 'Success')
        row = self.database.query_one('SELECT * FROM name_requests WHERE avatar_id = 100000001')
        self.assertEqual(row['name'], 'Captain Redbeard')
        self.assertEqual(row['status'], 'PENDING')

        # GetAvatarsFSM asks while the name is pending:
        self.assertEqual(self.execute_http_request('names/status/?Id=100000001'), 'PENDING')

        # a moderator approves it:
        self.sign_in_as(self.create_user('mod', access_level=page.ACCESS_MODERATOR))
        self.post('/staff/names/review', {'action': 'approve:%d' % row['id']})
        self.assertEqual(self.execute_http_request('names/status/?Id=100000001'), 'APPROVED')

        # AcknowledgeNameFSM:
        self.assertEqual(self.execute_http_request('names/remove', ID='100000001'), 'Success')
        row = self.request_row(row['id'])
        self.assertIsNotNone(row['removed_at'])
        self.assertEqual(row['status'], 'APPROVED')

    def test_a_new_name_replaces_the_rejected_one(self):
        first = self.add_request(7, 'Rude Name', status='REJECTED')
        self.assertEqual(self.execute_http_request('names/append', ID='7', Name='Polite Name'), 'Success')
        self.assertIsNotNone(self.request_row(first)['removed_at'])
        self.assertEqual(self.execute_http_request('names/status/?Id=7'), 'PENDING')
        pending = self.database.query("SELECT * FROM name_requests WHERE avatar_id = 7 AND removed_at IS NULL")
        self.assertEqual([row['name'] for row in pending], ['Polite Name'])

    def test_unknown_avatars_get_no_answer(self):
        # the game leaves the name pending and logs it when it gets None:
        self.assertIsNone(self.execute_http_request('names/status/?Id=999'))
        response = self.fetch('/api/csm/names/status/?Id=999', headers=self.csm_headers())
        self.assertEqual(response.code, 404)
        self.assertEqual(response.body, b'Unknown')

    def test_answers_are_plain_text(self):
        response = self.fetch('/api/csm/names/append', headers=self.csm_headers(ID='5', Name='Jack'))
        self.assertEqual(response.code, 200)
        self.assertEqual(response.body, b'Success')
        self.assertTrue(response.headers['Content-Type'].startswith('text/plain'))

    def test_bad_signatures_are_refused(self):
        self.assertIsNone(self.execute_http_request('names/append', secret='wrong', ID='5', Name='Jack'))
        self.assertIsNone(self.execute_http_request('names/append', timestamp=time.time() - 3600, ID='5', Name='Jack'))
        self.assertEqual(self.fetch('/api/csm/names/append', headers={'X-CSM-ID': '5', 'X-CSM-Name': 'Jack'}).code, 403)
        response = self.fetch('/api/csm/names/status/?Id=5', headers=self.csm_headers(secret='wrong'))
        self.assertEqual(response.code, 403)
        self.assertEqual(response.body, b'Forbidden')
        self.assertIsNone(self.database.query_one('SELECT * FROM name_requests'))

    def test_bad_requests(self):
        self.assertEqual(self.fetch('/api/csm/names/append', headers=self.csm_headers(ID='x', Name='Jack')).code, 400)
        self.assertEqual(self.fetch('/api/csm/names/append', headers=self.csm_headers(ID='5', Name='  ')).code, 400)
        self.assertEqual(self.fetch('/api/csm/names/append', headers=self.csm_headers(Name='Jack')).code, 400)
        self.assertEqual(self.fetch('/api/csm/names/status/', headers=self.csm_headers()).code, 400)

    def test_other_prefixes_are_missing_pages(self):
        response = self.fetch('/elsewhere/names/append', headers=self.csm_headers(ID='5', Name='Jack'))
        self.assertEqual(response.code, 404)
        self.assertIn(b'Page not found', response.body)

    def test_blacklist_json(self):
        for word in ('pirate', 'parrot', 'kraken'):
            self.database.execute('INSERT INTO name_blacklist (word, added_at) VALUES (?, ?)', (word, db.now()))

        blacklist = json.loads(self.execute_http_request('names/blacklist.json'))
        self.assertEqual(blacklist, {'k': ['kraken'], 'p': ['parrot', 'pirate']})
        self.assertEqual(self.fetch('/api/csm/names/blacklist.json').code, 403)

    def test_post_is_not_needed_for_xsrf(self):
        # the game only GETs, a POST isn't an endpoint, but never fails on xsrf:
        response = self.fetch('/api/csm/names/append', method='POST', body='', headers=self.csm_headers(ID='5', Name='J'))
        self.assertEqual(response.code, 405)


class AccountServerPathTests(NamesTestCase):
    config_overrides = {'game': {'account_server_path': 'game/accounts'}}

    def test_a_configured_path(self):
        response = self.fetch('/game/accounts/names/append', headers=self.csm_headers(ID='5', Name='Jack'))
        self.assertEqual(response.code, 200)
        self.assertEqual(self.fetch('/api/csm/names/append', headers=self.csm_headers(ID='5', Name='Jack')).code, 404)


class NoSecretTests(NamesTestCase):
    config_overrides = {'game': {'account_server_secret': ''}}

    def test_everything_is_refused_without_a_secret(self):
        self.assertEqual(self.fetch('/api/csm/names/status/?Id=5', headers=self.csm_headers(secret='')).code, 403)


class NameQueueTests(NamesTestCase):

    def setUp(self):
        super().setUp()
        self.moderator_id = self.create_user('mod', access_level=page.ACCESS_MODERATOR)

    def test_requires_a_moderator(self):
        self.assertEqual(self.get('/staff/names').code, 302)
        self.sign_in_as(self.create_user('deckhand'))
        self.assertEqual(self.get('/staff/names').code, 403)
        self.assertEqual(self.post('/staff/names/review', {'action': 'approve:1'}).code, 403)
        self.assertEqual(self.get('/staff/names/history').code, 403)
        self.assertEqual(self.get('/staff/names/blacklist').code, 403)

    def test_the_queue_is_oldest_first(self):
        self.add_request(2, 'Newer Name', created_at=200)
        self.add_request(1, 'Older <Name>', created_at=100)
        self.add_request(3, 'Done Name', status='APPROVED', created_at=50)
        withdrawn = self.add_request(4, 'Withdrawn Name', created_at=60)
        self.database.execute('UPDATE name_requests SET removed_at = 1 WHERE id = ?', (withdrawn,))
        self.sign_in_as(self.moderator_id)
        body = self.body(self.get('/staff/names'))
        self.assertIn('Older &lt;Name&gt;', body)
        self.assertLess(body.index('Older &lt;Name&gt;'), body.index('Newer Name'))
        self.assertNotIn('Done Name', body)
        self.assertNotIn('Withdrawn Name', body)
        self.assertIn('2 typed names waiting', body)

    def test_reject_with_a_reason_is_audited(self):
        request_id = self.add_request(9, 'Bad Name')
        self.sign_in_as(self.moderator_id)
        response = self.post('/staff/names/review', {'action': 'reject:%d' % request_id,
            'reason-%d' % request_id: 'Breaks the naming rules'})
        self.assertEqual(response.code, 302)
        row = self.request_row(request_id)
        self.assertEqual(row['status'], 'REJECTED')
        self.assertEqual(row['reason'], 'Breaks the naming rules')
        self.assertEqual(row['reviewer_id'], self.moderator_id)
        self.assertIsNotNone(row['reviewed_at'])
        audit = self.database.query_one('SELECT * FROM staff_audit')
        self.assertEqual(audit['action'], 'name.reject')
        self.assertEqual(audit['target'], 'avatar 9: Bad Name')
        self.assertEqual(audit['details'], 'Breaks the naming rules')
        self.assertEqual(audit['username'], 'mod')

    def test_bulk_review(self):
        ids = [self.add_request(avatar_id, 'Name %d' % avatar_id) for avatar_id in (1, 2, 3)]
        self.sign_in_as(self.moderator_id)
        self.post('/staff/names/review', {'action': 'approve', 'ids': [str(ids[0]), str(ids[1])]})
        self.assertEqual([self.request_row(request_id)['status'] for request_id in ids], ['APPROVED', 'APPROVED', 'PENDING'])
        self.assertIn('Approved 2 names', self.body(self.get('/staff/names')))

        # already reviewed ones are skipped:
        self.post('/staff/names/review', {'action': 'reject', 'ids': [str(ids[0]), str(ids[2])], 'reason': 'No'})
        self.assertEqual([self.request_row(request_id)['status'] for request_id in ids], ['APPROVED', 'APPROVED', 'REJECTED'])
        self.assertIn('1 name had already been reviewed', self.body(self.get('/staff/names')))
        self.assertEqual(self.database.query_one('SELECT COUNT(*) AS count FROM staff_audit')['count'], 3)

    def test_bad_review_requests(self):
        self.sign_in_as(self.moderator_id)
        self.assertEqual(self.post('/staff/names/review', {'action': 'delete:1'}).code, 400)
        self.assertEqual(self.post('/staff/names/review', {'action': 'approve:abc'}).code, 400)
        self.assertEqual(self.post('/staff/names/review', {'action': 'approve'}).code, 302)

        # pressing enter in a reason box reviews nothing:
        request_id = self.add_request(1, 'Some Name')
        self.assertEqual(self.post('/staff/names/review', {'action': 'none', 'ids': [str(request_id)]}).code, 302)
        self.assertEqual(self.request_row(request_id)['status'], 'PENDING')
        self.assertEqual(self.request('/staff/names/review', method='POST', body='action=approve%3A1').code, 403)

    def test_history_and_search(self):
        self.add_request(100, 'Jack Sparrow', status='APPROVED')
        self.add_request(200, 'Davy Jones', status='REJECTED')
        self.add_request(300, '100% Pirate')
        self.sign_in_as(self.moderator_id)
        body = self.body(self.get('/staff/names/history'))
        for name in ('Jack Sparrow', 'Davy Jones', '100% Pirate'):
            self.assertIn(name, body)

        body = self.body(self.get('/staff/names/history?q=sparrow'))
        self.assertIn('Jack Sparrow', body)
        self.assertNotIn('Davy Jones', body)

        body = self.body(self.get('/staff/names/history?q=200'))
        self.assertIn('Davy Jones', body)
        self.assertNotIn('Jack Sparrow', body)

        body = self.body(self.get('/staff/names/history?q=%25'))
        self.assertIn('100% Pirate', body)
        self.assertNotIn('Jack Sparrow', body)

        body = self.body(self.get('/staff/names/history?status=rejected'))
        self.assertIn('Davy Jones', body)
        self.assertNotIn('Jack Sparrow', body)

    def test_history_pages(self):
        for avatar_id in range(1, 56):
            self.add_request(avatar_id, 'Pirate %03d' % avatar_id)
        self.sign_in_as(self.moderator_id)
        body = self.body(self.get('/staff/names/history'))
        self.assertIn('Pirate 055', body)
        self.assertNotIn('Pirate 005', body)
        self.assertIn('page=2', body)
        body = self.body(self.get('/staff/names/history?page=2'))
        self.assertIn('Pirate 005', body)
        self.assertNotIn('Pirate 055', body)

    def test_blacklist(self):
        self.sign_in_as(self.moderator_id)
        self.post('/staff/names/blacklist', {'action': 'add', 'words': 'Scallywag, bilge\nRAT'})
        self.assertEqual([row['word'] for row in self.database.query('SELECT word FROM name_blacklist ORDER BY word')],
            ['bilge', 'rat', 'scallywag'])
        self.post('/staff/names/blacklist', {'action': 'add', 'words': '<script>'})
        self.assertEqual(self.database.query_one('SELECT COUNT(*) AS count FROM name_blacklist')['count'], 3)

        self.add_request(1, 'Captain Bilgewater')
        body = self.body(self.get('/staff/names'))
        self.assertIn('Blacklisted word', body)

        self.post('/staff/names/blacklist', {'action': 'remove', 'word': 'rat'})
        self.assertIn('bilge', self.body(self.get('/staff/names/blacklist')))
        actions = [row['action'] for row in self.database.query('SELECT action FROM staff_audit ORDER BY id')]
        self.assertEqual(actions, ['blacklist.add', 'blacklist.remove'])
