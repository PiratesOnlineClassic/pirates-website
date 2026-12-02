"""
The pieces of the App Store Connect and GitHub APIs the iOS device registration needs:
registering a tester's iPhone with the developer account and asking GitHub Actions to
re-sign the app with a provisioning profile that includes it.
"""

import base64
import json
import time

from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS
from tornado import httpclient

API_URL = 'https://api.appstoreconnect.apple.com/v1'
GITHUB_API_URL = 'https://api.github.com'
TOKEN_LIFETIME = 15 * 60  # Apple refuses tokens that live longer than 20 minutes


class AppStoreConnectError(Exception):
    pass


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def make_token(issuer_id, key_id, private_key, now=None):
    """An ES256 JWT for the App Store Connect API, signed with the API key's .p8 private key."""

    now = int(time.time() if now is None else now)
    header = {'alg': 'ES256', 'kid': key_id, 'typ': 'JWT'}
    payload = {'iss': issuer_id, 'iat': now, 'exp': now + TOKEN_LIFETIME, 'aud': 'appstoreconnect-v1'}
    signing_input = '%s.%s' % (_b64url(json.dumps(header, separators=(',', ':')).encode()),
                               _b64url(json.dumps(payload, separators=(',', ':')).encode()))
    key = ECC.import_key(private_key)
    # JWS wants the raw r || s signature, which is what fips-186-3 gives with the default encoding:
    signature = DSS.new(key, 'fips-186-3').sign(SHA256.new(signing_input.encode('ascii')))
    return signing_input + '.' + _b64url(signature)


async def _request(url, method='GET', body=None, headers=None):
    request = httpclient.HTTPRequest(url, method=method, headers=headers,
        body=json.dumps(body) if body is not None else None, request_timeout=30)
    response = await httpclient.AsyncHTTPClient().fetch(request, raise_error=False)
    text = response.body.decode('utf-8', 'replace') if response.body else ''
    return response.code, (json.loads(text) if text.strip().startswith('{') else {})


def _errors(data):
    return '; '.join(error.get('detail') or error.get('title') or error.get('code', '')
                     for error in data.get('errors', [])) or 'unknown error'


async def register_device(config, udid, name):
    """
    Registers a device with the developer account, returns its App Store Connect id.
    A device that's already registered is looked up and re-enabled instead.
    """

    headers = {'Authorization': 'Bearer ' + make_token(config['issuer_id'], config['key_id'], config['private_key']),
               'Content-Type': 'application/json'}
    code, data = await _request(API_URL + '/devices', 'POST', {'data': {
        'type': 'devices', 'attributes': {'name': name[:50], 'platform': 'IOS', 'udid': udid}}}, headers)
    if code == 201:
        return data['data']['id']

    if code == 409:
        # already on the account (perhaps added by hand, or disabled), find it:
        code, found = await _request(API_URL + '/devices?filter[udid]=' + udid + '&limit=1', headers=headers)
        if code == 200 and found.get('data'):
            device = found['data'][0]
            if device['attributes'].get('status') != 'ENABLED':
                code, data = await _request(API_URL + '/devices/' + device['id'], 'PATCH', {'data': {
                    'type': 'devices', 'id': device['id'], 'attributes': {'status': 'ENABLED'}}}, headers)
                if code != 200:
                    raise AppStoreConnectError(_errors(data))

            return device['id']

    raise AppStoreConnectError('%d: %s' % (code, _errors(data)))


async def request_resign(config):
    """Starts the GitHub Actions workflow that rebuilds the Ad Hoc profile and re-signs the app."""

    url = '%s/repos/%s/actions/workflows/%s/dispatches' % (
        GITHUB_API_URL, config['github_repository'], config.get('resign_workflow') or 'resign-ios.yml')
    code, data = await _request(url, 'POST', {'ref': config.get('resign_ref') or 'ios'}, {
        'Authorization': 'Bearer ' + config['github_token'],
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'pirates-website',
        'Content-Type': 'application/json',
    })
    if code != 204:
        raise AppStoreConnectError('GitHub %d: %s' % (code, data.get('message', '')))
