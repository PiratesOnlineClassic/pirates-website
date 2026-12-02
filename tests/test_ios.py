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


def signed_attributes(udid='00008101-000D54240189001E', product='iPhone13,4', version='22A3354'):
    """What iOS posts to a Profile Service URL: the device's plist wrapped in a CMS signature."""
    plist = plistlib.dumps({'UDID': udid, 'PRODUCT': product, 'VERSION': version})
    return b'0\x80\x06\x09*\x86H\x86\xf7\r\x01\x07\x02\xa0\x80' + plist + b'\x00\x00\xa0\x82signature'


class DeviceRegistrationTests(WebsiteTestCase):
    REGISTRATION = {'issuer_id': 'issuer', 'key_id': 'KEY123', 'private_key': 'p8', 'github_token': 'gh',
                    'github_repository': 'PiratesOnlineClassic/pirates-online-classic', 'max_devices': 3}
    config_overrides = {'site': {'url': 'https://pirates.example.test'},
                        'ios': {'version': '1.0.3', 'ipa_url': IPA, 'profile_updated': 0,
                                'registration': REGISTRATION}}

    def setUp(self):
        super().setUp()
        self.registered, self.resigns = [], []

        async def register_device(config, udid, name):
            self.registered.append((udid, name))
            return 'APPLE%d' % len(self.registered)

        async def request_resign(config):
            self.resigns.append(config['github_repository'])

        for name, fake in (('register_device', register_device), ('request_resign', request_resign)):
            patcher = patch.object(ios.appstoreconnect, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def enroll_url(self, user_id):
        self.sign_in_as(user_id)
        response = self.get('/ios/enroll.mobileconfig')
        self.assertEqual(response.headers['Content-Type'], 'application/x-apple-aspen-config')
        profile = plistlib.loads(response.body)
        self.assertEqual(profile['PayloadType'], 'Profile Service')
        self.assertIn('UDID', profile['PayloadContent']['DeviceAttributes'])
        url = profile['PayloadContent']['URL']
        self.assertTrue(url.startswith('https://pirates.example.test/ios/enroll?token='))
        return url[len('https://pirates.example.test'):]

    def enroll(self, path, body=None):
        # posted by Settings, without the browser's cookies or an xsrf token:
        self.cookies.clear()
        response = self.request(path, method='POST', body=body or signed_attributes(),
            headers={'Content-Type': 'application/pkcs7-signature'})
        self.io_loop.run_sync(lambda: __import__('asyncio').sleep(0.01))
        self.assertEqual(response.code, 301)
        return urllib.parse.parse_qs(urllib.parse.urlsplit(response.headers['Location']).query)['enroll'][0]

    def device(self, user_id):
        return self.database.query_one('SELECT * FROM ios_devices WHERE user_id = ?', (user_id,))

    def test_signed_in_player_registers_their_iphone_and_the_app_is_resigned(self):
        captain = self.create_user()
        self.assertEqual(self.enroll(self.enroll_url(captain)), 'registered')
        self.assertEqual(self.registered, [('00008101-000D54240189001E', 'captain (iPhone13,4)')])
        self.assertEqual(self.resigns, ['PiratesOnlineClassic/pirates-online-classic'])
        device = self.device(captain)
        self.assertEqual((device['status'], device['apple_id']), ('registered', 'APPLE1'))

        self.sign_in_as(captain)
        self.assertIn('being re-signed', self.body(self.get('/ios')))
        self.database.execute('UPDATE ios_devices SET registered_at = 0')  # the published profile now covers it
        self.assertIn('signed for it', self.body(self.get('/ios')))

    def test_one_iphone_per_account_and_per_player(self):
        captain, mate = self.create_user(), self.create_user('mate')
        path = self.enroll_url(captain)
        self.assertEqual(self.enroll(path), 'registered')
        self.assertEqual(self.enroll(path), 'registered')  # registering again is harmless
        self.assertEqual(self.enroll(path, signed_attributes('00008101-000000000000000A')), 'limit')
        self.assertEqual(self.enroll(self.enroll_url(mate)), 'taken')
        self.assertEqual(len(self.registered), 1)

    def test_slots_run_out_at_the_cap(self):
        for index in range(3):
            user = self.create_user('player%d' % index)
            self.assertEqual(self.enroll(self.enroll_url(user), signed_attributes('%040X' % index)), 'registered')

        late = self.create_user('late')
        self.assertEqual(self.enroll(self.enroll_url(late), signed_attributes('%040X' % 9)), 'full')
        self.sign_in_as(late)
        self.assertNotIn('href="/ios/enroll.mobileconfig"', self.body(self.get('/ios')))

    def test_bad_tokens_and_payloads_are_refused(self):
        captain = self.create_user()
        path = self.enroll_url(captain)
        self.assertEqual(self.enroll('/ios/enroll?token=forged'), 'expired')
        self.assertEqual(self.enroll(path, b'not a plist'), 'invalid')
        self.assertEqual(self.enroll(path, signed_attributes('../../etc')), 'invalid')
        self.assertEqual(self.enroll(path, signed_attributes(product='MacBookPro18,1')), 'invalid')
        self.database.execute('UPDATE users SET banned = 1')
        self.assertEqual(self.enroll(path), 'expired')
        self.assertEqual(self.registered, [])

    def test_failed_registration_frees_the_slot_and_can_be_retried(self):
        async def broken(config, udid, name):
            raise ios.appstoreconnect.AppStoreConnectError('409: device limit reached')

        captain = self.create_user()
        path = self.enroll_url(captain)
        with patch.object(ios.appstoreconnect, 'register_device', broken):
            self.enroll(path)
        self.assertEqual(self.device(captain)['status'], 'failed')
        self.assertEqual(self.resigns, [])
        self.assertEqual(self.enroll(path), 'registered')
        self.assertEqual(self.device(captain)['status'], 'registered')

    def test_signing_in_is_required_for_the_profile(self):
        self.assertEqual(self.get('/ios/enroll.mobileconfig').code, 302)
        self.assertIn('href="/account/login?next=%2Fios"', self.body(self.get('/ios')))


class AppStoreConnectTokenTests(WebsiteTestCase):

    def test_token_is_an_es256_jwt_apple_accepts(self):
        import base64
        from Crypto.Hash import SHA256
        from Crypto.PublicKey import ECC
        from Crypto.Signature import DSS
        from pirates import appstoreconnect

        key = ECC.generate(curve='P-256')
        token = appstoreconnect.make_token('issuer', 'KEY123', key.export_key(format='PEM'), now=1000)
        parts = token.split('.')
        decode = lambda part: base64.urlsafe_b64decode(part + '=' * (-len(part) % 4))
        self.assertEqual(json.loads(decode(parts[0])), {'alg': 'ES256', 'kid': 'KEY123', 'typ': 'JWT'})
        self.assertEqual(json.loads(decode(parts[1])),
                         {'iss': 'issuer', 'iat': 1000, 'exp': 1900, 'aud': 'appstoreconnect-v1'})
        signature = decode(parts[2])
        self.assertEqual(len(signature), 64)
        DSS.new(key.public_key(), 'fips-186-3').verify(SHA256.new((parts[0] + '.' + parts[1]).encode()), signature)
