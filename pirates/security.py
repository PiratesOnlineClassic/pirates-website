"""
Passwords, session tokens and the play tokens the game accepts.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from Crypto.Cipher import AES

PASSWORD_ALGORITHM = 'pbkdf2_sha256'
PASSWORD_ITERATIONS = 600000


def hash_password(password, iterations=PASSWORD_ITERATIONS):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('ascii'), iterations)
    return '%s$%d$%s$%s' % (PASSWORD_ALGORITHM, iterations, salt, base64.b64encode(digest).decode('ascii'))


def check_password(password, password_hash):
    try:
        algorithm, iterations, salt, expected = password_hash.split('$', 3)
        iterations = int(iterations)
    except (ValueError, AttributeError):
        return False

    if algorithm != PASSWORD_ALGORITHM:
        return False

    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('ascii'), iterations)
    return hmac.compare_digest(base64.b64encode(digest).decode('ascii'), expected)


def needs_rehash(password_hash):
    try:
        algorithm, iterations, _, _ = password_hash.split('$', 3)
        return algorithm != PASSWORD_ALGORITHM or int(iterations) < PASSWORD_ITERATIONS
    except (ValueError, AttributeError):
        return True


def new_token(nbytes=32):
    """A random url safe token, such as a session, email or password reset token."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token):
    """Tokens are stored hashed, so a leaked database can't be used to sign in."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _account_server_key(secret):
    # matches ClientServicesManagerUD.RemoteAccountDB.lookup's handling of
    # account-server-secret: truncated, or padded with 0x80 then zeros...
    key = secret.encode('utf-8')
    if len(key) > AES.block_size:
        key = key[:AES.block_size]
    elif len(key) < AES.block_size:
        key += b'\x80'
        while len(key) < AES.block_size:
            key += b'\x00'

    return key


def make_play_token(secret, user_id, access_level, paid_access=None, timestamp=None):
    """
    Builds the play token the game's UberDOG accepts with accountdb-type remote
    (see ClientServicesManagerUD.RemoteAccountDB.lookup): base64 of a random IV
    followed by the AES-128-CBC encrypted JSON token, zero padded. The game
    rejects it once it's older than account-token-expiration (30 minutes).
    """

    token = {
        'userid': int(user_id),
        'accesslevel': int(access_level),
        'timestamp': int(timestamp if timestamp is not None else time.time()),
    }
    if paid_access is not None:
        token['access'] = paid_access

    plaintext = json.dumps(token).encode('utf-8')
    plaintext += b'\x00' * (-len(plaintext) % AES.block_size)
    iv = os.urandom(AES.block_size)
    cipher = AES.new(_account_server_key(secret), AES.MODE_CBC, iv)
    return base64.b64encode(iv + cipher.encrypt(plaintext)).decode('ascii')


def read_play_token(secret, play_token):
    """Decrypts a play token the way the game does, for tests and support tools."""
    raw = base64.b64decode(play_token)
    cipher = AES.new(_account_server_key(secret), AES.MODE_CBC, raw[:AES.block_size])
    return json.loads(cipher.decrypt(raw[AES.block_size:]).replace(b'\x00', b'').decode('utf-8'))


def sign_csm_request(secret, timestamp):
    """The X-CSM-Signature the game's UberDOG sends with its account server requests."""
    return hmac.new(secret.encode('utf-8'), str(timestamp).encode('utf-8'), hashlib.sha256).hexdigest()


def verify_csm_request(secret, timestamp, signature, max_age=300):
    """Checks a request from the game's UberDOG (see ClientServicesManagerUD.executeHttpRequest)."""
    try:
        timestamp = int(timestamp)
    except (TypeError, ValueError):
        return False

    if abs(time.time() - timestamp) > max_age:
        return False

    return hmac.compare_digest(sign_csm_request(secret, timestamp), signature or '')
