"""
Sends the website's email (verification links, password resets and account
notices) over SMTP, configured by the mail section of the config:

    mail.enabled        false logs each email instead of sending it
    mail.host/port      the SMTP server
    mail.username       optional, signs in to the SMTP server with mail.password
    mail.use_tls        upgrade the connection with STARTTLS
    mail.use_ssl        connect with implicit TLS (usually port 465) instead
    mail.from_address   the From header, e.g. "Pirates Online Classic <noreply@...>"
"""

import email.message
import email.utils
import logging
import smtplib
import ssl

import tornado.ioloop

logger = logging.getLogger()

SMTP_TIMEOUT = 20


def is_enabled(config):
    return bool(config.get_value('mail.enabled', default=False))


def build_message(config, to_address, subject, body):
    message = email.message.EmailMessage()
    message['From'] = config.get_value('mail.from_address', default='noreply@localhost')
    message['To'] = to_address
    message['Subject'] = subject
    message['Date'] = email.utils.formatdate(localtime=True)
    message['Message-ID'] = email.utils.make_msgid()
    message.set_content(body)
    return message


def _deliver(config, message):
    """Sends a message over SMTP, blocking until it's done (call it off the IOLoop)."""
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


async def send_mail(config, to_address, subject, body):
    """
    Sends an email, returning True if it was handed to the SMTP server. When mail
    is disabled the email is logged instead, so links can be followed locally.
    """

    message = build_message(config, to_address, subject, body)
    if not is_enabled(config):
        logger.info('Mail is disabled, not sending "%s" to %s:\n%s', subject, to_address, body)
        return False

    try:
        await tornado.ioloop.IOLoop.current().run_in_executor(None, _deliver, config, message)
    except (smtplib.SMTPException, OSError):
        logger.exception('Could not send "%s" to %s!', subject, to_address)
        return False

    return True
