import asyncio
import os
from pathlib import Path
import unittest
from unittest import mock

import requests
import tornado.template

from pirates import config, mail


class ResendTests(unittest.TestCase):
    def setUp(self):
        self.config = config.ConfigFile({'mail': {
            'enabled': True, 'provider': 'resend', 'resend_api_key': 'test-key',
            'from_address': 'Pirates Online Classic <noreply@example.com>',
        }})
        self.message = mail.build_message(self.config, 'captain@example.com', 'Ahoy', 'Plain text', '<b>HTML</b>')

    @mock.patch.dict(os.environ, {}, clear=True)
    @mock.patch('pirates.mail.requests.post')
    def test_sends_plain_and_html_through_resend(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'id': 'message-id'}
        mail._deliver(self.config, self.message)
        post.assert_called_once_with(
            'https://api.resend.com/emails',
            headers={'Authorization': 'Bearer test-key'},
            json={'from': 'Pirates Online Classic <noreply@example.com>', 'to': ['captain@example.com'],
                  'subject': 'Ahoy', 'text': 'Plain text\n', 'html': '<b>HTML</b>\n'},
            timeout=20, allow_redirects=False)

    @mock.patch.dict(os.environ, {'RESEND_API_KEY': 'environment-key'}, clear=True)
    @mock.patch('pirates.mail.requests.post')
    def test_environment_key_takes_precedence(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'id': 'message-id'}
        mail._deliver(self.config, self.message)
        self.assertEqual(post.call_args.kwargs['headers']['Authorization'], 'Bearer environment-key')

    @mock.patch.dict(os.environ, {}, clear=True)
    @mock.patch('pirates.mail.requests.post')
    def test_missing_key_fails_without_request(self, post):
        self.config._dictionary['mail']['resend_api_key'] = ''
        with self.assertRaisesRegex(ValueError, 'not configured'):
            mail._deliver(self.config, self.message)
        post.assert_not_called()

    @mock.patch.dict(os.environ, {}, clear=True)
    @mock.patch('pirates.mail.requests.post')
    def test_rejection_and_invalid_response_are_reported(self, post):
        for status, response in ((401, {}), (302, {}), (200, {})):
            post.return_value.status_code = status
            post.return_value.json.return_value = response
            with self.subTest(status=status), self.assertRaises(ValueError):
                mail._deliver(self.config, self.message)

    @mock.patch('pirates.mail.smtplib.SMTP')
    def test_smtp_still_sends_multipart_email(self, smtp):
        self.config._dictionary['mail']['provider'] = 'smtp'
        mail._deliver(self.config, self.message)
        smtp.return_value.send_message.assert_called_once_with(self.message)

    @mock.patch.dict(os.environ, {}, clear=True)
    @mock.patch('pirates.mail.requests.post', side_effect=requests.ConnectionError('unavailable'))
    def test_delivery_failure_is_logged_and_returns_false(self, post):
        with self.assertLogs(level='ERROR') as logs:
            result = asyncio.run(mail.send_mail(self.config, 'captain@example.com', 'Ahoy', 'body'))
        self.assertFalse(result)
        self.assertTrue(any('Could not send' in line for line in logs.output))
        self.assertFalse(any('test-key' in line for line in logs.output))

    def test_templates_escape_untrusted_values_and_keep_links(self):
        loader = tornado.template.Loader(str(Path(__file__).resolve().parents[1] / 'templates'))
        common = dict(site_name='Pirates & Crew', username='<script>alert(1)</script>',
                      home_url='https://example.com/', help_url='https://example.com/help',
                      recovery_url='https://example.com/account/forgot', link='https://example.com/token',
                      new_email='<b>@example.com')
        for name in ('verify', 'reset', 'password_changed', 'email_changed'):
            with self.subTest(name=name):
                html = loader.load('account/email/%s.html' % name).generate(**common).decode()
                self.assertIn('&lt;script&gt;', html)
                self.assertNotIn('<script>', html)
                self.assertIn('Pirates &amp; Crew', html)
                if name in ('verify', 'reset'):
                    self.assertIn('href="https://example.com/token"', html)
                if name == 'email_changed':
                    self.assertIn('&lt;b&gt;@example.com', html)
