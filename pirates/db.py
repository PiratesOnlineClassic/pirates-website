"""
The website's SQLite database.

Each section of the website registers the tables it needs with register_schema,
as an ordered list of migrations. On start up every migration a database hasn't
run yet is applied in order, so a section adds a table or column by appending a
migration, never by editing one that has already shipped.
"""

import logging
import os
import sqlite3
import threading
import time

logger = logging.getLogger()

_schemas = {}


def register_schema(name, migrations):
    """
    Registers the ordered list of SQL migrations for a section of the website,
    each migration is a string of one or more SQL statements.
    """

    if name in _schemas and _schemas[name] != migrations:
        raise ValueError('Schema %s is already registered!' % name)

    _schemas[name] = list(migrations)


def now():
    return int(time.time())


class Database(object):

    def __init__(self, path):
        self.path = path
        if path != ':memory:':
            directory = os.path.dirname(os.path.abspath(path))
            if not os.path.exists(directory):
                os.makedirs(directory)

        self._lock = threading.RLock()
        self._connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute('PRAGMA foreign_keys = ON')
        if path != ':memory:':
            self._connection.execute('PRAGMA journal_mode = WAL')

        self.migrate()

    def migrate(self):
        with self._lock:
            self._connection.execute('CREATE TABLE IF NOT EXISTS schema_versions '
                '(name TEXT PRIMARY KEY, version INTEGER NOT NULL)')
            for name, migrations in sorted(_schemas.items()):
                row = self._connection.execute('SELECT version FROM schema_versions WHERE name = ?',
                    (name,)).fetchone()
                version = row['version'] if row else 0
                for index in range(version, len(migrations)):
                    logger.info('Applying %s migration %d...' % (name, index + 1))
                    self._connection.execute('BEGIN')
                    try:
                        for statement in _split_statements(migrations[index]):
                            self._connection.execute(statement)

                        self._connection.execute('INSERT OR REPLACE INTO schema_versions (name, version) '
                            'VALUES (?, ?)', (name, index + 1))
                        self._connection.execute('COMMIT')
                    except Exception:
                        self._connection.execute('ROLLBACK')
                        raise

    def execute(self, sql, params=()):
        with self._lock:
            return self._connection.execute(sql, params)

    def query(self, sql, params=()):
        with self._lock:
            return self._connection.execute(sql, params).fetchall()

    def query_one(self, sql, params=()):
        with self._lock:
            return self._connection.execute(sql, params).fetchone()

    def insert(self, sql, params=()):
        with self._lock:
            return self._connection.execute(sql, params).lastrowid

    def transaction(self):
        return _Transaction(self)

    def close(self):
        with self._lock:
            self._connection.close()


class _Transaction(object):

    def __init__(self, database):
        self.database = database

    def __enter__(self):
        self.database._lock.acquire()
        self.database._connection.execute('BEGIN')
        return self.database

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            self.database._connection.execute('ROLLBACK' if exc_type else 'COMMIT')
        finally:
            self.database._lock.release()

        return False


def _split_statements(script):
    statements = []
    current = ''
    for line in script.splitlines(True):
        current += line
        if sqlite3.complete_statement(current):
            if current.strip():
                statements.append(current.strip())

            current = ''

    if current.strip():
        statements.append(current.strip())

    return statements


# The accounts and their sessions are shared by every section of the website,
# so they're defined here rather than by the accounts pages. access_level is
# the game's access level (see otp/ai/MagicWordGlobal.py, 100 is a player and
# 600 a system admin), it's sent to the game in the play token.
register_schema('core', [
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        access_level INTEGER NOT NULL DEFAULT 100,
        email_verified INTEGER NOT NULL DEFAULT 0,
        banned INTEGER NOT NULL DEFAULT 0,
        ban_reason TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        last_login_at INTEGER
    );
    CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        ip TEXT NOT NULL DEFAULT '',
        user_agent TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX sessions_user ON sessions(user_id);
    """,
])
