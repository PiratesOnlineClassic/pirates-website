import json
import os
import socket
import subprocess
import sys
import unittest
from unittest import mock

import tornado.ioloop

from pirates import db, page
from pirates.pages import client_crashes
from tests.helpers import WebsiteTestCase


class ClientCrashReportTests(WebsiteTestCase):
    def payload(self, traceback='Traceback:\nRuntimeError: boom'):
        return {'traceback': traceback, 'platform': 'darwin',
                'python_version': '3.12.0', 'client_version': '1.2.3.4'}

    def submit(self, payload):
        return self.post_json('/api/client/crashes', json.dumps(payload))

    def test_submission_and_administrator_review(self):
        trace = 'Traceback:\nRuntimeError: <script>alert("bad")</script>'
        response = self.submit(self.payload(trace))
        self.assertEqual(response.code, 201)
        self.assertTrue(json.loads(response.body)['success'])
        report = self.database.query_one('SELECT * FROM client_crash_reports')
        self.assertEqual(report['traceback'], trace)
        self.assertEqual(report['platform'], 'darwin')
        self.assertEqual(report['client_version'], '1.2.3.4')

        self.assertEqual(self.get('/staff/crashes').code, 302)
        for level in (page.ACCESS_PLAYER, page.ACCESS_MODERATOR):
            self.sign_in_as(self.create_user('crash_user_%d' % level, access_level=level))
            self.assertEqual(self.get('/staff/crashes').code, 403)
            self.assertEqual(self.post('/staff/crashes/%d/review' % report['id']).code, 403)

        admin_id = self.create_user('crash_admin', access_level=page.ACCESS_ADMIN)
        self.sign_in_as(admin_id)
        response = self.get('/staff/crashes')
        self.assertEqual(response.code, 200)
        self.assertIn('no-store', response.headers['Cache-Control'])
        body = self.body(response)
        self.assertIn('&lt;script&gt;', body)
        self.assertNotIn('<script>alert("bad")</script>', body)
        self.assertIn('1.2.3.4', body)
        self.assertIn('href="/staff/crashes"', self.body(self.get('/staff/admin')))

        path = '/staff/crashes/%d/review' % report['id']
        self.assertEqual(self.request(path, method='POST', body='').code, 403)
        self.assertEqual(self.post(path).code, 302)
        report = self.database.query_one('SELECT * FROM client_crash_reports')
        self.assertIsNotNone(report['reviewed_at'])
        self.assertEqual(report['reviewed_by'], admin_id)
        audit = self.database.query_one("SELECT * FROM staff_audit WHERE action = 'crash.review'")
        self.assertIsNotNone(audit)
        self.assertNotIn(trace, audit['details'])
        self.assertNotIn('&lt;script&gt;', self.body(self.get('/staff/crashes')))
        self.assertIn('&lt;script&gt;', self.body(self.get('/staff/crashes?status=reviewed')))

    def test_rejects_malformed_oversized_and_unexpected_data(self):
        endpoint = '/api/client/crashes'
        self.assertEqual(self.request(endpoint, method='POST', body='{}',
            headers={'Content-Type': 'text/plain'}).code, 415)
        self.assertEqual(self.post_json(endpoint, '{').code, 400)
        invalid = [
            {},
            self.payload(''),
            self.payload('x' * 32001),
            dict(self.payload(), platform=['darwin']),
            dict(self.payload(), client_version='x' * 65),
            dict(self.payload(), token='not accepted'),
            self.payload('\ud800'),
        ]
        for payload in invalid:
            with self.subTest(payload=str(payload)[:80]):
                self.assertEqual(self.submit(payload).code, 400)
        self.assertEqual(self.post_json(endpoint, 'x' * (200 * 1024 + 1)).code, 413)
        self.assertEqual(self.database.query('SELECT * FROM client_crash_reports'), [])

    def test_chunked_uploads_are_bounded_before_the_body_is_buffered(self):
        def send_chunk_header():
            with socket.create_connection(('127.0.0.1', self.get_http_port()), timeout=5) as connection:
                connection.sendall(
                    b'POST /api/client/crashes HTTP/1.1\r\n'
                    b'Host: localhost\r\nContent-Type: application/json\r\n'
                    b'Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n' +
                    ('%x\r\n' % (200 * 1024 + 1)).encode('ascii'))
                return connection.recv(4096)

        async def send():
            return await tornado.ioloop.IOLoop.current().run_in_executor(None, send_chunk_header)

        response = self.io_loop.run_sync(send, timeout=10)
        self.assertTrue(response.startswith(b'HTTP/1.1 400 '), response)
        self.assertEqual(self.database.query('SELECT id FROM client_crash_reports'), [])

    def test_tracebacks_at_the_limit_support_utf8_and_json_escaping(self):
        for trace in ('\x00' * 32000, '\U0001f3f4' * 32000):
            with self.subTest(character=repr(trace[0])):
                body = json.dumps(self.payload(trace), ensure_ascii=False).encode('utf-8')
                self.assertEqual(self.post_json('/api/client/crashes', body).code, 201)
        reports = self.database.query('SELECT traceback FROM client_crash_reports ORDER BY id')
        self.assertEqual([len(row['traceback']) for row in reports], [32000, 32000])

    def test_rate_limit_applies_to_submissions_without_a_login(self):
        with mock.patch.object(client_crashes, 'REPORTS_PER_HOUR', 2):
            self.assertEqual(self.submit(self.payload('first')).code, 201)
            self.assertEqual(self.submit(self.payload('second')).code, 201)
            self.assertEqual(self.submit(self.payload('third')).code, 429)
        self.assertEqual(len(self.database.query('SELECT id FROM client_crash_reports')), 2)

    def test_expired_reports_and_oldest_reports_above_the_cap_are_removed(self):
        now = db.now()
        for timestamp, trace in ((now - 90 * 86400, 'expired'), (now - 90 * 86400 + 1, 'recent')):
            self.database.execute(
                'INSERT INTO client_crash_reports '
                '(created_at, traceback, platform, python_version, client_version) VALUES (?, ?, ?, ?, ?)',
                (timestamp, trace, 'linux', '3.12', '1'))
        with mock.patch.object(db, 'now', return_value=now):
            client_crashes.prune_expired_reports(self._app)
        self.assertEqual([row['traceback'] for row in self.database.query(
            'SELECT traceback FROM client_crash_reports')], ['recent'])
        self.database.execute('DELETE FROM client_crash_reports')
        with mock.patch.object(client_crashes, 'MAX_REPORTS', 2):
            for trace in ('first', 'second', 'third'):
                self.assertEqual(self.submit(self.payload(trace)).code, 201)
        reports = self.database.query('SELECT traceback FROM client_crash_reports ORDER BY id')
        self.assertEqual([row['traceback'] for row in reports], ['second', 'third'])

    def test_administrators_can_page_through_all_pending_reports(self):
        for number in range(26):
            self.database.execute(
                'INSERT INTO client_crash_reports '
                '(created_at, traceback, platform, python_version, client_version) VALUES (?, ?, ?, ?, ?)',
                (db.now(), 'failure %d' % number, 'linux', '3.12', '1'))
        self.sign_in_as(self.create_user('crash_admin', access_level=page.ACCESS_ADMIN))
        first = self.body(self.get('/staff/crashes'))
        self.assertIn('id="crash-26"', first)
        self.assertNotIn('id="crash-1"', first)
        self.assertIn('page=2', first)
        second = self.body(self.get('/staff/crashes?page=2'))
        self.assertIn('id="crash-1"', second)
        self.assertNotIn('id="crash-26"', second)

    @unittest.skipUnless(os.environ.get('POC_CRASH_CLIENT_REPO'), 'client repository not specified')
    def test_real_client_crash_reaches_the_website(self):
        repo = os.environ['POC_CRASH_CLIENT_REPO']
        script = """
import os
from pirates.piratesbase import ClientCrashReporter
ClientCrashReporter.install('1.2.3.4')
raise RuntimeError('integration crash ' + os.environ['POC_TOKEN'])
"""
        env = dict(os.environ, PYTHONPATH=repo,
            POC_CRASH_REPORT_URL=self.get_url('/api/client/crashes'), POC_TOKEN='integration-secret')

        async def run_client():
            return await tornado.ioloop.IOLoop.current().run_in_executor(None, lambda: subprocess.run(
                [sys.executable, '-c', script], cwd=repo, env=env, capture_output=True, text=True, timeout=10))

        result = self.io_loop.run_sync(run_client, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        report = self.database.query_one('SELECT * FROM client_crash_reports')
        self.assertIsNotNone(report)
        self.assertIn('integration crash', report['traceback'])
        self.assertNotIn('integration-secret', report['traceback'])
        self.assertEqual(report['client_version'], '1.2.3.4')
