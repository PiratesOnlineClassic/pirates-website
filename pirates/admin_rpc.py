"""Wire format shared with the game's authenticated administrative RPC."""

import hashlib
import hmac
import json
import unicodedata


PROTOCOL = 'poc-admin-v1'
MESSAGE_MAX_LENGTH = 400
SECRET_MIN_BYTES = 32
SYSTEM_PREFIX = '[System]'


def validate_message(message, max_length=MESSAGE_MAX_LENGTH):
    if not isinstance(message, str):
        raise ValueError('The message must be text.')
    if any(unicodedata.category(char).startswith('C') or unicodedata.category(char) in ('Zl', 'Zp')
            for char in message):
        raise ValueError('The message must be a single line without control characters.')
    message = message.strip()
    if not message or len(message) > max_length:
        raise ValueError('The message must contain 1 to %d characters.' % max_length)
    return message


def format_system_message(message):
    suffix = message[len(SYSTEM_PREFIX):]
    if message[:len(SYSTEM_PREFIX)].lower() == SYSTEM_PREFIX.lower() and (not suffix or suffix[0].isspace()):
        return SYSTEM_PREFIX + suffix
    return SYSTEM_PREFIX + ' ' + message


def valid_secret(secret):
    try:
        return isinstance(secret, str) and SECRET_MIN_BYTES <= len(secret.encode('utf-8')) <= 4096
    except UnicodeError:
        return False


def sign(secret, action, issued_at, challenge, arguments):
    payload = json.dumps([PROTOCOL, action, issued_at, challenge, list(arguments)],
        ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hmac.new(secret.encode('utf-8'), payload, hashlib.sha256).hexdigest()
