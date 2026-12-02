"""
The iOS app, installed straight from the website (Ad Hoc: only devices registered with the
developer account can install it).

    GET /ios                 the install page.
    GET /ios/manifest.plist  the itms-services manifest iOS reads to install or update the app.
    GET /api/ios/info        what the app checks on start: the newest version, the oldest one
                             still allowed to sign in and the link that installs the update.
    GET /ios/enroll.mobileconfig
                             a signed in player's "Profile Service" profile: installing it makes
                             the iPhone post its UDID to
    POST /ios/enroll         which registers the device with the developer account (one per
                             account) and asks GitHub Actions to re-sign the app for it.

Configured by the "ios" section: minimum_version, bundle_id, title, and either release_info_url
(the ios.json GitHub Actions publishes with every build: {"version", "ipaUrl"}, re-read every few
minutes so new builds go out on their own) or a fixed version and ipa_url. With neither the app
isn't offered.

Device registration is on when the "ios.registration" section has the App Store Connect API key
(issuer_id, key_id, private_key: the .p8 contents) and a github_token that can start the
github_repository's resign_workflow. Apple allows 100 iPhones a membership year and a removed one
keeps its slot until the membership renews, so max_devices caps what the website hands out.
ios.json's profileUpdated (unix time the provisioning profile was last made) says which
registered devices the published build can be installed on.
"""

import json
import logging
import plistlib
import re
import time
import urllib.parse
import uuid

import tornado.ioloop
import tornado.web
from tornado import httpclient

from pirates import appstoreconnect, db, page
from pirates.pages import accounts
from pirates.pages.launcher import LauncherHandlerBase

DEFAULT_BUNDLE_ID = 'org.piratesonlineclassic.iosdev'
DEFAULT_TITLE = 'Pirates Online Classic'
RELEASE_CACHE_SECONDS = 300
DEFAULT_MAX_DEVICES = 100
DEVICES_PER_ACCOUNT = 1
ENROLL_TOKEN_DAYS = 1
ENROLL_MESSAGES = {
    'registered': ('success', 'Your iPhone was sent for registration. The status below shows when the build is ready for it.'),
    'expired': ('warning', 'That registration link expired. Sign in and start again.'),
    'invalid': ('warning', 'Only iPhones and iPads can be registered. Open this page on the device itself.'),
    'taken': ('warning', 'That iPhone is already registered to another account.'),
    'limit': ('warning', 'Each account can register one iPhone, and yours already has one.'),
    'full': ('warning', 'Every device slot for this year is taken. Use the sideloading option below instead.'),
}
UDID_PATTERN = re.compile(r'^(?:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9A-Fa-f]{40})$')
logger = logging.getLogger(__name__)

db.register_schema('ios_devices', [
    """
    CREATE TABLE ios_devices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        udid TEXT NOT NULL UNIQUE,
        product TEXT NOT NULL DEFAULT '',
        os_version TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        apple_id TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        registered_at INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX ios_devices_user ON ios_devices(user_id);
    """,
])

# url -> (fetched at, {"version", "ipaUrl"} or None), shared by every request:
_release_cache = {}


async def fetch_release_info(url):
    response = await httpclient.AsyncHTTPClient().fetch(url, request_timeout=10, follow_redirects=True)
    return json.loads(response.body.decode('utf-8'))


async def latest_release(url):
    cached = _release_cache.get(url)
    if cached and time.monotonic() - cached[0] < RELEASE_CACHE_SECONDS:
        return cached[1]

    try:
        info = await fetch_release_info(url)
        release = {'version': str(info['version']), 'ipaUrl': str(info['ipaUrl']),
                   'profileUpdated': int(info.get('profileUpdated') or 0)}
    except Exception:
        logger.exception('Could not read the iOS release info at %s', url)
        # keep offering the last build we knew about rather than nothing:
        release = cached[1] if cached else None

    _release_cache[url] = (time.monotonic(), release)
    return release


class IosConfigMixin:

    @property
    def ios_config(self):
        return self.config.get_value('ios', default={}) or {}

    async def prepare(self):
        ios = self.ios_config
        self.ios_release = None
        if ios.get('release_info_url'):
            self.ios_release = await latest_release(ios['release_info_url'])
        elif ios.get('ipa_url') and ios.get('version'):
            self.ios_release = {'version': ios['version'], 'ipaUrl': ios['ipa_url'],
                                'profileUpdated': int(ios.get('profile_updated') or 0)}

    @property
    def ios_available(self):
        return self.ios_release is not None

    def install_url(self):
        manifest = self.site_url('/ios/manifest.plist')
        return 'itms-services://?action=download-manifest&url=' + urllib.parse.quote(manifest, safe='')

    @property
    def registration_config(self):
        registration = self.ios_config.get('registration') or {}
        required = ('issuer_id', 'key_id', 'private_key', 'github_token', 'github_repository')
        return registration if all(registration.get(name) for name in required) else None

    def max_devices(self):
        return int((self.ios_config.get('registration') or {}).get('max_devices') or DEFAULT_MAX_DEVICES)

    def devices_used(self):
        # failed registrations never reached Apple, so they don't hold a slot:
        return self.db.query_one("SELECT COUNT(*) AS n FROM ios_devices WHERE status != 'failed'")['n']

    def device_for(self, user_id):
        return self.db.query_one('SELECT * FROM ios_devices WHERE user_id = ? ORDER BY id DESC LIMIT 1',
            (user_id,))

    def device_state(self, device):
        """What the install page tells the player about their iPhone."""

        if device is None:
            return None

        if device['status'] == 'registered':
            profile_updated = self.ios_release['profileUpdated'] if self.ios_release else 0
            return 'ready' if profile_updated >= device['registered_at'] else 'signing'

        return device['status']


@page.website_page('/ios')
class IosPageHandler(IosConfigMixin, accounts.AccountHandlerBase):
    NavSection = 'download'

    def get(self):
        device = self.device_for(self.current_user['id']) if self.current_user else None
        self.render_page('ios.html', release=self.ios_release, available=self.ios_available,
            install_url=self.install_url() if self.ios_available else None,
            registration=self.registration_config is not None, device=device,
            device_state=self.device_state(device), slots_left=max(0, self.max_devices() - self.devices_used()),
            enroll_message=ENROLL_MESSAGES.get(self.get_argument('enroll', '')))


@page.website_page('/ios/enroll.mobileconfig')
class IosEnrollProfileHandler(IosConfigMixin, accounts.AccountHandlerBase):

    @accounts.require_sign_in
    def get(self):
        if self.registration_config is None:
            raise tornado.web.HTTPError(404)

        user_id = self.current_user['id']
        # Settings posts the UDID without the browser's cookies, so the URL carries who it's for:
        token = self.create_signed_value('ios_enroll', str(user_id)).decode('ascii')
        profile = {
            'PayloadContent': {
                'URL': self.site_url('/ios/enroll?token=' + urllib.parse.quote(token, safe='')),
                'DeviceAttributes': ['UDID', 'PRODUCT', 'VERSION'],
                'Challenge': token,
            },
            'PayloadOrganization': self.config.get_value('site.name', default=DEFAULT_TITLE),
            'PayloadDisplayName': '%s iPhone registration' % self.config.get_value('site.name', default=DEFAULT_TITLE),
            'PayloadDescription': 'Shares this iPhone\'s device ID with the website so the test build '
                                  'can be installed on it. Nothing stays installed afterwards.',
            'PayloadIdentifier': 'org.piratesonlineclassic.enroll',
            'PayloadUUID': str(uuid.uuid4()).upper(),
            'PayloadType': 'Profile Service',
            'PayloadVersion': 1,
        }
        self.set_header('Content-Type', 'application/x-apple-aspen-config')
        self.set_header('Content-Disposition', 'attachment; filename="PiratesOnlineClassic.mobileconfig"')
        self.finish(plistlib.dumps(profile))


def parse_device_attributes(body):
    """
    The UDID, product and iOS version from the CMS signed plist an iPhone posts to a Profile
    Service URL. The plist is stored inside the signature as is, so it's read straight out.
    """

    start = body.find(b'<?xml')
    end = body.find(b'</plist>')
    if start < 0 or end < start:
        return None

    try:
        attributes = plistlib.loads(body[start:end + len(b'</plist>')])
    except Exception:
        return None

    udid = str(attributes.get('UDID', ''))
    if not UDID_PATTERN.match(udid):
        return None

    return {'udid': udid.upper(), 'product': str(attributes.get('PRODUCT', ''))[:40],
            'os_version': str(attributes.get('VERSION', ''))[:20],
            'challenge': str(attributes.get('CHALLENGE', ''))}


@page.website_page('/ios/enroll')
class IosEnrollHandler(IosConfigMixin, accounts.AccountHandlerBase):

    def check_xsrf_cookie(self):
        # iOS itself posts here, from Settings; the signed token in the URL stands in for the cookie.
        pass

    def done(self, result):
        # a redirect is what makes iOS leave Settings and open the page in Safari:
        self.redirect(self.site_url('/ios?enroll=' + result), status=301)

    def post(self):
        registration = self.registration_config
        if registration is None:
            raise tornado.web.HTTPError(404)

        user_id = tornado.web.decode_signed_value(self.application.settings['cookie_secret'], 'ios_enroll',
            self.get_argument('token', ''), max_age_days=ENROLL_TOKEN_DAYS)
        user = self.db.query_one('SELECT * FROM users WHERE id = ?', (int(user_id),)) if user_id else None
        if user is None or user['banned']:
            self.done('expired')
            return

        attributes = parse_device_attributes(self.request.body)
        if attributes is None or product_family(attributes['product']) is None:
            self.done('invalid')
            return

        udid = attributes['udid']
        existing = self.db.query_one('SELECT * FROM ios_devices WHERE udid = ?', (udid,))
        if existing is not None and existing['user_id'] != user['id']:
            self.done('taken')
            return

        own = self.db.query_one("SELECT * FROM ios_devices WHERE user_id = ? AND status != 'failed' AND udid != ?",
            (user['id'], udid))
        if own is not None:
            self.done('limit')
            return

        if existing is not None and existing['status'] != 'failed':
            self.done('registered')
            return

        if self.devices_used() >= self.max_devices():
            self.done('full')
            return

        if existing is None:
            device_id = self.db.insert('INSERT INTO ios_devices (user_id, udid, product, os_version, status, '
                "created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                (user['id'], udid, attributes['product'], attributes['os_version'], db.now()))
        else:
            device_id = existing['id']
            self.db.execute("UPDATE ios_devices SET status = 'pending', error = '', product = ?, os_version = ? "
                'WHERE id = ?', (attributes['product'], attributes['os_version'], device_id))

        name = '%s (%s)' % (user['username'], attributes['product'])
        tornado.ioloop.IOLoop.current().spawn_callback(register, self.db, registration, device_id, udid, name)
        self.done('registered')


def product_family(product):
    for family in ('iPhone', 'iPad', 'iPod'):
        if product.startswith(family):
            return family

    return None


async def register(database, registration, device_id, udid, name):
    """Adds the device to the developer account, then has the app re-signed to include it."""

    try:
        apple_id = await appstoreconnect.register_device(registration, udid, name)
    except Exception as error:
        logger.exception('Could not register iOS device %s', udid)
        database.execute("UPDATE ios_devices SET status = 'failed', error = ? WHERE id = ?",
            (str(error)[:500], device_id))
        return

    database.execute("UPDATE ios_devices SET status = 'registered', apple_id = ?, registered_at = ? "
        'WHERE id = ?', (apple_id, db.now(), device_id))
    try:
        await appstoreconnect.request_resign(registration)
    except Exception:
        # the device is on the account; the next registration or build picks it up
        logger.exception('Could not start the iOS re-sign workflow')


@page.website_page('/ios/manifest.plist')
class IosManifestHandler(IosConfigMixin, accounts.AccountHandlerBase):

    def get(self):
        if not self.ios_available:
            self.send_error(404)
            return

        ios = self.ios_config
        manifest = {'items': [{
            'assets': [{'kind': 'software-package', 'url': self.ios_release['ipaUrl']}],
            'metadata': {
                'bundle-identifier': ios.get('bundle_id') or DEFAULT_BUNDLE_ID,
                'bundle-version': self.ios_release['version'],
                'kind': 'software',
                'title': ios.get('title') or DEFAULT_TITLE,
            },
        }]}
        self.set_header('Content-Type', 'application/xml')
        self.set_header('Cache-Control', 'no-cache')
        self.finish(plistlib.dumps(manifest))


@page.website_page('/api/ios/info')
class IosInfoHandler(IosConfigMixin, LauncherHandlerBase):

    def get(self):
        ios = self.ios_config
        available = self.ios_available
        self.set_header('Cache-Control', 'no-cache')
        self.write_json({
            'version': self.ios_release['version'] if available else '',
            'minimumVersion': ios.get('minimum_version', ''),
            'installUrl': self.install_url() if available else '',
            'ipaUrl': self.ios_release['ipaUrl'] if available else '',
            'pageUrl': self.site_url('/ios'),
        })
