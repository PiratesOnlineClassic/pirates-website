import json
import os

import tornado.web
from tornado.testing import ExpectLog

from pirates import page

from tests.helpers import WebsiteTestCase

STATIC = os.path.join(os.path.dirname(__file__), '..', 'static')


class InfoPageTests(WebsiteTestCase):

    def test_info_pages_render_as_drafts(self):
        for path, heading in (('/rules', 'Rules of the Seas'), ('/terms', 'Terms of Service'),
                              ('/privacy', 'Privacy Policy')):
            response = self.get(path)
            self.assertEqual(response.code, 200, path)
            body = self.body(response)
            self.assertIn(heading, body)
            self.assertIn('Draft for review', body)
            self.assertIn('not legal advice', body)

    def test_privacy_policy_covers_the_basics(self):
        body = self.body(self.get('/privacy'))
        for text in ('/account/delete', 'IP address', '13 years old', 'Cookies'):
            self.assertIn(text, body)

    def test_every_public_page_renders_signed_in_and_out(self):
        paths = ('/', '/download', '/help', '/team', '/rules', '/terms', '/privacy')
        for path in paths:
            self.assertEqual(self.get(path).code, 200, path)

        self.sign_in_as(self.create_user('elizabeth'))
        for path in paths:
            response = self.get(path)
            self.assertEqual(response.code, 200, path)
            self.assertIn('elizabeth', self.body(response), path)

    def test_header_has_a_menu_toggle_and_footer_links(self):
        body = self.body(self.get('/help'))
        self.assertIn('aria-controls="site-nav-menu"', body)
        self.assertIn('id="site-nav-menu"', body)
        for path in ('/rules', '/terms', '/privacy'):
            self.assertIn('href="%s"' % path, body)
        self.assertIn('aria-current="page"', body)


class DiscordLinksTests(WebsiteTestCase):
    config_overrides = {'site': {'discord_url': 'https://example.test/invite'}}

    def test_footer_uses_the_configured_invite(self):
        body = self.body(self.get('/help'))
        self.assertIn('<a class="footer-discord" href="https://example.test/invite"', body)
        self.assertIn('<li><a href="https://example.test/invite" rel="noopener">Discord</a></li>', body)

    def test_home_and_launcher_use_the_configured_invite(self):
        body = self.body(self.get('/'))
        self.assertIn('<a class="home-discord-link" href="https://example.test/invite"', body)
        response = self.get('/api/launcher/info')
        self.assertEqual(json.loads(response.body)['links']['community'], 'https://example.test/invite')


class FooterDiscordOverrideTests(WebsiteTestCase):
    config_overrides = {'site': {'discord_url': 'https://example.test/invite',
                                 'footer_discord_url': 'https://example.test/footer'}}

    def test_footer_override_is_preserved(self):
        body = self.body(self.get('/help'))
        self.assertIn('<a class="footer-discord" href="https://example.test/footer"', body)
        self.assertIn('<li><a href="https://example.test/footer" rel="noopener">Discord</a></li>', body)


class DownloadPageTests(WebsiteTestCase):

    def test_missing_downloads_are_coming_soon(self):
        body = self.body(self.get('/download'))
        self.assertEqual(body.count('Coming soon'), 3)
        for name in ('Windows', 'macOS', 'Linux'):
            self.assertIn(name, body)
        self.assertIn('System requirements', body)
        self.assertIn('automatically downloads changed files', body)


class ConfiguredDownloadPageTests(WebsiteTestCase):
    config_overrides = {'site': {'downloads': {
        'windows': {'url': 'https://example.com/poc-win.zip', 'version': '1.0.2', 'size': '1.4 GB'},
        'mac': {'url': 'https://example.com/poc-mac.zip'},
    }}}

    def test_configured_downloads_link_out(self):
        body = self.body(self.get('/download'))
        self.assertIn('href="https://example.com/poc-win.zip"', body)
        self.assertIn('1.0.2', body)
        self.assertIn('1.4 GB', body)
        self.assertIn('href="https://example.com/poc-mac.zip"', body)
        self.assertEqual(body.count('Coming soon'), 1)


class LatestLauncherDownloadTests(WebsiteTestCase):
    with open(os.path.join(os.path.dirname(__file__), '..', 'config', 'config_production.json')) as config_file:
        config_overrides = {'site': {'downloads': json.load(config_file)['site']['downloads']}}

    def test_links_to_latest_launcher_release_for_each_platform(self):
        body = self.body(self.get('/download'))
        base = 'https://github.com/PiratesOnlineClassic/releases/releases/latest/download/'
        assets = {'windows': 'PiratesOnlineClassicLauncher-windows-x86_64.zip',
                  'mac': 'PiratesOnlineClassicLauncher-macos.zip',
                  'linux': 'PiratesOnlineClassicLauncher-linux-x86_64.AppImage'}
        for asset in assets.values():
            self.assertIn('href="' + base + asset + '"', body)
        self.assertNotIn('Coming soon', body)
        config_dir = os.path.join(os.path.dirname(__file__), '..', 'config')
        for name in ('config.json', 'config_development.json', 'config_production.json'):
            with open(os.path.join(config_dir, name)) as config_file:
                downloads = json.load(config_file)['site']['downloads']
            self.assertEqual({key: value['url'] for key, value in downloads.items()},
                             {key: base + asset for key, asset in assets.items()}, name)
            self.assertNotIn('deb_url', downloads['linux'], name)
        for unpublished_asset in ('PiratesOnlineClassicLauncher-windows-x86_64-setup.exe',
                                  'PiratesOnlineClassicLauncher-macos.dmg',
                                  'PiratesOnlineClassicLauncher-linux-x86_64.deb'):
            self.assertNotIn('href="' + base + unpublished_asset + '"', body)
        self.assertIn('extract the entire ZIP', body)
        self.assertIn('extract the ZIP', body)
        self.assertNotIn('run the setup wizard', body)


class HelpPageTests(WebsiteTestCase):

    def test_faq_is_searchable_and_collapsible(self):
        body = self.body(self.get('/help'))
        self.assertIn('data-filter="#faq"', body)
        self.assertGreater(body.count('<details class="faq"'), 20)
        for text in ('Signing in', 'Shift</kbd>+<kbd>F2', 'Discord'):
            self.assertIn(text, body)
        self.assertNotIn('play token', body.lower())


class StyleGuideTests(WebsiteTestCase):

    def test_hidden_from_players(self):
        self.assertEqual(self.get('/styleguide').code, 404)
        self.sign_in_as(self.create_user('player'))
        self.assertEqual(self.get('/styleguide').code, 404)

    def test_shown_to_staff(self):
        self.sign_in_as(self.create_user('moderator', access_level=300))
        response = self.get('/styleguide')
        self.assertEqual(response.code, 200)
        body = self.body(response)
        for name in ('btn-gold', 'panel-dark', 'alert-danger', 'badge-muted', 'pagination', 'form-error'):
            self.assertIn(name, body)


class DebugStyleGuideTests(WebsiteTestCase):
    config_overrides = {'tornado': {'settings': {'debug': True, 'autoreload': False}}}

    def test_shown_in_debug_builds(self):
        self.assertEqual(self.get('/styleguide').code, 200)


class ErrorPageTests(WebsiteTestCase):

    def test_error_pages_are_themed(self):
        response = self.get('/no-such-page')
        self.assertEqual(response.code, 404)
        self.assertIn('Back to port', self.body(response))

    def test_forbidden_and_server_error_pages(self):
        class Forbidden(page.WebsiteHandlerBase):
            def get(self):
                raise tornado.web.HTTPError(403)

        class Broken(page.WebsiteHandlerBase):
            def get(self):
                raise RuntimeError('below decks')

        self._app.add_handlers('.*', [('/__forbidden__', Forbidden), ('/__broken__', Broken)])

        response = self.get('/__forbidden__')
        self.assertEqual(response.code, 403)
        self.assertIn('Off limits', self.body(response))
        self.assertIn('/account/login', self.body(response))

        with ExpectLog('tornado', '.*', required=False):
            response = self.get('/__broken__')
        self.assertEqual(response.code, 500)
        self.assertIn('Something went wrong', self.body(response))


class RootFileTests(WebsiteTestCase):

    def test_robots_txt(self):
        response = self.get('/robots.txt')
        self.assertEqual(response.code, 200)
        body = self.body(response)
        for path in ('/staff', '/account', '/api'):
            self.assertIn('Disallow: %s' % path, body)

    def test_favicon(self):
        response = self.get('/favicon.ico')
        self.assertEqual(response.code, 200)
        self.assertEqual(response.headers['Content-Type'], 'image/x-icon')

    def test_manifest_is_valid(self):
        with open(os.path.join(STATIC, 'manifest.json')) as handle:
            manifest = json.load(handle)

        self.assertEqual(manifest['name'], 'Pirates Online Classic')
        for icon in manifest['icons']:
            self.assertTrue(icon['src'].startswith('/static/'))
            self.assertTrue(os.path.exists(os.path.join(STATIC, icon['src'][len('/static/'):])), icon['src'])
