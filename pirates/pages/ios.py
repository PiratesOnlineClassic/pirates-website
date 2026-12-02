"""
The iOS app, installed straight from the website (Ad Hoc: only devices registered with the
developer account can install it).

    GET /ios                 the install page.
    GET /ios/manifest.plist  the itms-services manifest iOS reads to install or update the app.
    GET /api/ios/info        what the app checks on start: the newest version, the oldest one
                             still allowed to sign in and the link that installs the update.

Configured by the "ios" section: minimum_version, bundle_id, title, and either release_info_url
(the ios.json GitHub Actions publishes with every build: {"version", "ipaUrl"}, re-read every few
minutes so new builds go out on their own) or a fixed version and ipa_url. With neither the app
isn't offered.
"""

import json
import logging
import plistlib
import time
import urllib.parse

from tornado import httpclient

from pirates import page
from pirates.pages import accounts
from pirates.pages.launcher import LauncherHandlerBase

DEFAULT_BUNDLE_ID = 'org.piratesonlineclassic.iosdev'
DEFAULT_TITLE = 'Pirates Online Classic'
RELEASE_CACHE_SECONDS = 300
logger = logging.getLogger(__name__)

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
        release = {'version': str(info['version']), 'ipaUrl': str(info['ipaUrl'])}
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
            self.ios_release = {'version': ios['version'], 'ipaUrl': ios['ipa_url']}

    @property
    def ios_available(self):
        return self.ios_release is not None

    def install_url(self):
        manifest = self.site_url('/ios/manifest.plist')
        return 'itms-services://?action=download-manifest&url=' + urllib.parse.quote(manifest, safe='')


@page.website_page('/ios')
class IosPageHandler(IosConfigMixin, accounts.AccountHandlerBase):
    NavSection = 'download'

    def get(self):
        self.render_page('ios.html', release=self.ios_release, available=self.ios_available,
            install_url=self.install_url() if self.ios_available else None)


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
