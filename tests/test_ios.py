import json
import plistlib
import urllib.parse
from unittest.mock import patch

from pirates.pages import ios
from tests.helpers import WebsiteTestCase

IPA = 'https://github.com/PiratesOnlineClassic/pirates-online-classic/releases/download/ios-1.0.3/PiratesOnlineClassic.ipa'


class UnconfiguredIosTests(WebsiteTestCase):

    def test_nothing_to_install_until_configured(self):
        self.assertIn('Coming soon', self.body(self.get('/ios')))
        self.assertEqual(self.get('/ios/manifest.plist').code, 404)
        info = json.loads(self.body(self.get('/api/ios/info')))
        self.assertEqual((info['version'], info['installUrl']), ('', ''))
        self.assertNotIn('href="/ios"', self.body(self.get('/download')))


class ConfiguredIosTests(WebsiteTestCase):
    config_overrides = {'site': {'url': 'https://pirates.example.test'},
                        'ios': {'version': '1.0.3', 'minimum_version': '1.0.1', 'ipa_url': IPA}}

    def test_manifest_points_ios_at_the_ipa(self):
        manifest = plistlib.loads(self.get('/ios/manifest.plist').body)
        item = manifest['items'][0]
        self.assertEqual(item['assets'], [{'kind': 'software-package', 'url': IPA}])
        self.assertEqual(item['metadata']['bundle-version'], '1.0.3')
        self.assertEqual(item['metadata']['bundle-identifier'], 'org.piratesonlineclassic.iosdev')

    def test_app_update_feed_and_install_page_share_the_install_link(self):
        info = json.loads(self.body(self.get('/api/ios/info')))
        self.assertEqual((info['version'], info['minimumVersion']), ('1.0.3', '1.0.1'))
        self.assertEqual(info['ipaUrl'], IPA)
        scheme, query = info['installUrl'].split('?', 1)
        self.assertEqual(scheme, 'itms-services://')
        self.assertEqual(urllib.parse.parse_qs(query)['url'], ['https://pirates.example.test/ios/manifest.plist'])
        body = self.body(self.get('/ios'))
        self.assertIn(info['installUrl'].replace('&', '&amp;'), body)
        self.assertIn(IPA, body)
        self.assertIn('Download IPA for sideloading', body)
        self.assertIn('AltStore', body)
        self.assertIn('Sideloadly', body)
        self.assertIn('not made, endorsed or supported by Disney', body)
        self.assertIn('href="/ios"', self.body(self.get('/download')))


class PublishedIosReleaseTests(WebsiteTestCase):
    INFO_URL = 'https://github.com/PiratesOnlineClassic/pirates-online-classic/releases/download/ios-latest/ios.json'
    config_overrides = {'ios': {'release_info_url': INFO_URL}}

    def setUp(self):
        super().setUp()
        ios._release_cache.clear()
        self.addCleanup(ios._release_cache.clear)

    def info(self):
        return json.loads(self.body(self.get('/api/ios/info')))

    def test_new_builds_go_out_without_touching_the_config(self):
        calls = []

        async def fetch(url):
            calls.append(url)
            return {'version': '1.0.7', 'ipaUrl': IPA}

        with patch.object(ios, 'fetch_release_info', fetch):
            self.assertEqual(self.info()['version'], '1.0.7')
            manifest = plistlib.loads(self.get('/ios/manifest.plist').body)
        self.assertEqual(manifest['items'][0]['assets'][0]['url'], IPA)
        self.assertEqual(calls, [self.INFO_URL])  # cached between requests

    def test_last_known_build_survives_a_github_outage(self):
        async def fetch(url):
            return {'version': '1.0.7', 'ipaUrl': IPA}

        async def outage(url):
            raise OSError('unreachable')

        with patch.object(ios, 'fetch_release_info', fetch):
            self.info()
        ios._release_cache[self.INFO_URL] = (0, ios._release_cache[self.INFO_URL][1])
        with patch.object(ios, 'fetch_release_info', outage):
            self.assertEqual(self.info()['version'], '1.0.7')

        ios._release_cache.clear()
        with patch.object(ios, 'fetch_release_info', outage):
            self.assertEqual(self.info()['installUrl'], '')
