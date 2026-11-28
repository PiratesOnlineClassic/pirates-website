"""
Sends the website's account email using SMTP or Resend:

    mail.enabled        false logs each email instead of sending it
    mail.provider       smtp (default) or resend
    mail.resend_api_key Resend API key (or set RESEND_API_KEY)
    mail.host/port      the SMTP server
    mail.username       optional, signs in to the SMTP server with mail.password
    mail.use_tls        upgrade the connection with STARTTLS
    mail.use_ssl        connect with implicit TLS (usually port 465) instead
    mail.from_address   the From header, e.g. "Pirates Online Classic <noreply@...>"
"""

import email.message
import email.utils
import logging
import os
import smtplib
import ssl

import requests
import tornado.ioloop

logger = logging.getLogger()

SMTP_TIMEOUT = 20
RESEND_URL = 'https://api.resend.com/emails'


def is_enabled(config):
    return bool(config.get_value('mail.enabled', default=False))


def build_message(config, to_address, subject, body, html=None):
    message = email.message.EmailMessage()
    message['From'] = config.get_value('mail.from_address', default='noreply@localhost')
    message['To'] = to_address
    message['Subject'] = subject
    message['Date'] = email.utils.formatdate(localtime=True)
    message['Message-ID'] = email.utils.make_msgid()
    message.set_content(body)
    if html is not None:
        message.add_alternative(html, subtype='html')
    return message


def _deliver(config, message):
    """Delivers a message off the IOLoop."""
    provider = config.get_value('mail.provider', default='smtp')
    if provider == 'resend':
        api_key = os.environ.get('RESEND_API_KEY') or config.get_value('mail.resend_api_key', default='')
        if not api_key or not isinstance(api_key, str) or not api_key.strip():
            raise ValueError('Resend API key is not configured')
        plain = message.get_body(preferencelist=('plain',))
        html = message.get_body(preferencelist=('html',))
        payload = {
            'from': str(message['From']),
            'to': [str(message['To'])],
            'subject': str(message['Subject']),
            'text': plain.get_content(),
        }
        if html is not None:
            payload['html'] = html.get_content()
        response = requests.post(RESEND_URL, headers={'Authorization': 'Bearer ' + api_key},
                                 json=payload, timeout=SMTP_TIMEOUT, allow_redirects=False)
        if not 200 <= response.status_code < 300:
            raise ValueError('Resend rejected the email (HTTP %s)' % response.status_code)
        try:
            result = response.json()
        except requests.exceptions.JSONDecodeError as error:
            raise ValueError('Resend returned an invalid response') from error
        if not isinstance(result, dict) or not isinstance(result.get('id'), str) or not result['id']:
            raise ValueError('Resend did not return an email ID')
        return
    if provider != 'smtp':
        raise ValueError('Unknown mail provider: %s' % provider)

    host = config.get_value('mail.host', default='127.0.0.1')
    port = int(config.get_value('mail.port', default=25))
    context = ssl.create_default_context()
    if config.get_value('mail.use_ssl', default=False):
        connection = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT, context=context)
    else:
        connection = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)

    with connection:
        if config.get_value('mail.use_tls', default=False):
            connection.starttls(context=context)

        username = config.get_value('mail.username', default='')
        if username:
            connection.login(username, config.get_value('mail.password', default=''))

        connection.send_message(message)


async def send_mail(config, to_address, subject, body, html=None):
    """
    Returns True when the provider accepts the email. When mail is disabled,
    the plain-text message is logged for local testing.
    """

    message = build_message(config, to_address, subject, body, html)
    if not is_enabled(config):
        logger.info('Mail is disabled, not sending "%s" to %s:\n%s', subject, to_address, body)
        return False

    try:
        await tornado.ioloop.IOLoop.current().run_in_executor(None, _deliver, config, message)
    except (smtplib.SMTPException, OSError, requests.RequestException, ValueError):
        logger.exception('Could not send "%s" to %s!', subject, to_address)
        return False

    return True
