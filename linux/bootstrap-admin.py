#!/usr/bin/env python3
"""One-time administrator bootstrap for the website updater."""

import os
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pirates import config


def main():
    settings = config.ConfigFile.load_from_json_file('config/config_production.json')
    if os.path.exists('config/local.json'):
        settings = settings.merged(config.ConfigFile.load_from_json_file('config/local.json'))

    email = settings.get_value('deployment.bootstrap_admin_email')
    if email is None:
        return
    if not isinstance(email, str) or not email.strip():
        raise ValueError('deployment.bootstrap_admin_email must be a non-empty email address')
    email = email.strip()

    path = Path(settings.get_value('database.path', default='data/website.db')).resolve()
    if not path.is_file():
        print('Admin bootstrap pending: website database does not exist yet.', file=sys.stderr)
        return

    with sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=30) as database:
        database.row_factory = sqlite3.Row
        database.execute('BEGIN IMMEDIATE')
        tables = {row['name'] for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
            "('users', 'account_audit', 'deployment_admin_bootstrap')")}
        if 'deployment_admin_bootstrap' in tables and database.execute(
                'SELECT 1 FROM deployment_admin_bootstrap WHERE id = 1').fetchone():
            return
        if not {'users', 'account_audit'} <= tables:
            print('Admin bootstrap pending: website database migrations are not ready.', file=sys.stderr)
            return

        user = database.execute('SELECT id, username, access_level, email_verified, banned '
                                'FROM users WHERE email = ? COLLATE NOCASE', (email,)).fetchone()
        if user is None or not user['email_verified'] or user['banned']:
            print('Admin bootstrap pending: configured account is missing, unverified, or banned.',
                  file=sys.stderr)
            return

        database.execute('CREATE TABLE IF NOT EXISTS deployment_admin_bootstrap '
                         '(id INTEGER PRIMARY KEY CHECK (id = 1), user_id INTEGER NOT NULL, '
                         'created_at INTEGER NOT NULL)')
        timestamp = int(time.time())
        if user['access_level'] < 600:
            database.execute('UPDATE users SET access_level = 600 WHERE id = ?', (user['id'],))
            database.execute(
                'INSERT INTO account_audit (staff_user_id, staff_username, target_user_id, target_username, '
                'action, details, ip, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (0, 'deployment updater', user['id'], user['username'], 'access',
                 '%d -> 600 (one-time bootstrap)' % user['access_level'], '', timestamp))
        database.execute('INSERT INTO deployment_admin_bootstrap (id, user_id, created_at) VALUES (1, ?, ?)',
                         (user['id'], timestamp))
    print('Admin bootstrap completed for account %d.' % user['id'])


if __name__ == '__main__':
    main()
