"""
Typed pirate names: the account server API the game's UberDOG asks about them,
and the staff queue they're approved or rejected in.

With accountdb-type remote the game's ClientServicesManagerUD (its
RemoteAccountDB and executeHttpRequest) sends signed GET requests to
account-server-endpoint, which is this site's game.account_server_path:

    names/append            X-CSM-ID, X-CSM-Name  a pirate's owner typed in a name, answer 'Success'
    names/status/?Id=<avId>                       answer the name's state: PENDING, APPROVED or REJECTED
    names/remove            X-CSM-ID              the game is done with the request (the name was
                                                  acknowledged, replaced or the pirate deleted)
    names/blacklist.json                          {first letter: [banned words]}, for judgeName

Every request carries X-CSM-Timestamp and X-CSM-Signature, an HMAC-SHA256 of
the timestamp keyed with account-server-secret (game.account_server_secret).
"""

import json
import re
import urllib.parse

import tornado.web

from pirates import db, page, security
from pirates.pages import staff
from pirates.pages import status as status_pages

db.register_schema('names', [
    """
    CREATE TABLE name_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        avatar_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'PENDING',
        reason TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        reviewed_at INTEGER,
        reviewer_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        removed_at INTEGER
    );
    CREATE INDEX name_requests_avatar ON name_requests(avatar_id, id);
    CREATE INDEX name_requests_queue ON name_requests(status, removed_at, created_at);
    CREATE TABLE name_blacklist (
        word TEXT PRIMARY KEY,
        added_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        added_at INTEGER NOT NULL
    );
    """,
])

# The wish name states the game understands (see ClientServicesManagerUD):
STATUS_PENDING = 'PENDING'
STATUS_APPROVED = 'APPROVED'
STATUS_REJECTED = 'REJECTED'
STATUSES = (STATUS_PENDING, STATUS_APPROVED, STATUS_REJECTED)

# What the game compares addNameRequest's answer against:
CSM_SUCCESS = 'Success'

DEFAULT_ACCOUNT_SERVER_PATH = '/api/csm/'
NAME_MAX_LENGTH = 64
REASON_MAX_LENGTH = 200
HISTORY_PAGE_SIZE = 50
QUEUE_LIMIT = 200
BLACKLIST_WORD = re.compile(r"^[a-z0-9'\-]{2,32}$")


def account_server_path(config):
    path = config.get_value('game.account_server_path', default=DEFAULT_ACCOUNT_SERVER_PATH) or '/'
    return '/' + path.strip('/') + '/' if path.strip('/') else '/'


def blacklist_words(database):
    return [row['word'] for row in database.query('SELECT word FROM name_blacklist ORDER BY word')]


def blacklist_json(database):
    """The blacklist the way the game's judgeName reads it: each word filed under its first letter."""
    blacklist = {}
    for word in blacklist_words(database):
        blacklist.setdefault(word[0], []).append(word)

    return blacklist


def blacklist_matches(name, words):
    lowered = name.lower()
    return [word for word in words if word in lowered]


# --- The account server API ---

@page.website_page(r'(/(?:[^/]+/)*)names/(append|status|remove|blacklist\.json)/?')
class AccountServerNamesHandler(page.WebsiteHandlerBase):
    """
    The names part of the account server API for the game's UberDOG. The game
    reads the answers as plain text (stripped), so they're written exactly so.
    The route accepts any prefix and checks it against game.account_server_path
    here, so the path can be configured.
    """

    def check_xsrf_cookie(self):
        # the UberDOG signs its requests instead, see prepare:
        pass

    def get_current_user(self):
        # the UberDOG has no session, don't look one up for it:
        if getattr(self, 'is_account_server_request', False):
            return None

        return super().get_current_user()

    def prepare(self):
        prefix = self.path_args[0] if self.path_args else ''
        if prefix != account_server_path(self.config):
            raise tornado.web.HTTPError(404)

        self.is_account_server_request = True

        secret = self.config.get_value('game.account_server_secret', default='')
        if not secret:
            self.logger.warning('Refused an account server request, game.account_server_secret is not set!')
            raise tornado.web.HTTPError(403)

        if not security.verify_csm_request(secret, self.request.headers.get('X-CSM-Timestamp'),
                self.request.headers.get('X-CSM-Signature')):
            self.logger.warning('Refused an account server request from %s with a bad signature.' %
                self.request.remote_ip)
            raise tornado.web.HTTPError(403)

        self.set_header('Content-Type', 'text/plain; charset=UTF-8')
        self.set_header('Cache-Control', 'no-store')

    def write_error(self, status_code, **kwargs):
        if not getattr(self, 'is_account_server_request', False):
            # not under game.account_server_path, so just a missing page:
            return super().write_error(status_code, **kwargs)

        self.set_header('Content-Type', 'text/plain; charset=UTF-8')
        self.finish({403: 'Forbidden', 404: 'Unknown'}.get(status_code, 'Error'))

    def get(self, prefix, endpoint):
        if endpoint == 'blacklist.json':
            self.set_header('Content-Type', 'application/json; charset=UTF-8')
            self.finish(json.dumps(blacklist_json(self.db), sort_keys=True))
            return

        getattr(self, 'handle_' + endpoint)()

    def avatar_id(self, value):
        try:
            avatar_id = int((value or '').strip())
        except ValueError:
            raise tornado.web.HTTPError(400)

        if avatar_id <= 0:
            raise tornado.web.HTTPError(400)

        return avatar_id

    def handle_append(self):
        avatar_id = self.avatar_id(self.request.headers.get('X-CSM-ID'))
        name = ' '.join(self.request.headers.get('X-CSM-Name', '').split())
        if not name or len(name) > NAME_MAX_LENGTH:
            raise tornado.web.HTTPError(400)

        now = db.now()
        with self.db.transaction():
            # a new name replaces any the pirate was waiting on:
            self.db.execute('UPDATE name_requests SET removed_at = ? WHERE avatar_id = ? AND removed_at IS NULL',
                (now, avatar_id))
            self.db.execute('INSERT INTO name_requests (avatar_id, name, status, created_at) VALUES (?, ?, ?, ?)',
                (avatar_id, name, STATUS_PENDING, now))

        self.finish(CSM_SUCCESS)

    def handle_status(self):
        avatar_id = self.avatar_id(self.get_query_argument('Id', None) or self.get_query_argument('id', None))
        row = self.db.query_one('SELECT status FROM name_requests WHERE avatar_id = ? ORDER BY id DESC LIMIT 1',
            (avatar_id,))
        if row is None:
            # the game leaves a name it gets no answer for pending:
            raise tornado.web.HTTPError(404)

        self.finish(row['status'])

    def handle_remove(self):
        avatar_id = self.avatar_id(self.request.headers.get('X-CSM-ID'))
        self.db.execute('UPDATE name_requests SET removed_at = ? WHERE avatar_id = ? AND removed_at IS NULL',
            (db.now(), avatar_id))
        self.finish(CSM_SUCCESS)


# --- The staff queue ---

class NamesStaffHandlerBase(staff.StaffHandlerBase):

    def render_names(self, template, **kwargs):
        self.render_page(template, format_timestamp=status_pages.format_timestamp,
            format_age=status_pages.format_age, now=db.now(), urlencode=urllib.parse.urlencode, **kwargs)


@page.website_page('/staff/names')
class NameQueueHandler(NamesStaffHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    def get(self):
        total = self.db.query_one('SELECT COUNT(*) AS count FROM name_requests WHERE status = ? AND removed_at IS NULL',
            (STATUS_PENDING,))['count']
        requests = self.db.query('SELECT * FROM name_requests WHERE status = ? AND removed_at IS NULL '
            'ORDER BY created_at, id LIMIT ?', (STATUS_PENDING, QUEUE_LIMIT))
        words = blacklist_words(self.db)
        self.render_names('staff/names.html', requests=requests, total=total,
            matches=dict((request['id'], blacklist_matches(request['name'], words)) for request in requests))


@page.website_page('/staff/names/review')
class NameReviewHandler(NamesStaffHandlerBase):
    """Approves or rejects one name (action=approve:<id>) or every ticked one (action=approve, ids=...)."""

    @page.require_access(page.ACCESS_MODERATOR)
    def post(self):
        action = self.get_argument('action', '')
        if action == 'none':
            self.flash('Use the Approve or Reject buttons to review a name.', 'info')
            self.redirect('/staff/names')
            return

        decision, _, single_id = action.partition(':')
        if decision not in ('approve', 'reject'):
            raise tornado.web.HTTPError(400)

        try:
            if single_id:
                request_ids = [int(single_id)]
                reason = self.get_argument('reason-%d' % request_ids[0], '') or self.get_argument('reason', '')
            else:
                request_ids = [int(value) for value in self.get_arguments('ids')]
                reason = self.get_argument('reason', '')
        except ValueError:
            raise tornado.web.HTTPError(400)

        if not request_ids:
            self.flash('Tick the names to %s first.' % decision, 'warning')
            self.redirect('/staff/names')
            return

        status = STATUS_APPROVED if decision == 'approve' else STATUS_REJECTED
        reason = ' '.join(reason.split())[:REASON_MAX_LENGTH] if status == STATUS_REJECTED else ''
        reviewed, skipped = [], 0
        now = db.now()
        with self.db.transaction():
            for request_id in request_ids:
                row = self.db.query_one('SELECT * FROM name_requests WHERE id = ? AND status = ? AND removed_at IS NULL',
                    (request_id, STATUS_PENDING))
                if row is None:
                    skipped += 1
                    continue

                self.db.execute('UPDATE name_requests SET status = ?, reason = ?, reviewed_at = ?, reviewer_id = ? '
                    'WHERE id = ?', (status, reason, now, self.current_user['id'], request_id))
                staff.audit(self, 'name.%s' % decision, 'avatar %d: %s' % (row['avatar_id'], row['name']), reason)
                reviewed.append(row['name'])

        if reviewed:
            if len(reviewed) == 1:
                self.flash('%s "%s".' % ('Approved' if status == STATUS_APPROVED else 'Rejected', reviewed[0]),
                    'success')
            else:
                self.flash('%s %d names.' % ('Approved' if status == STATUS_APPROVED else 'Rejected', len(reviewed)),
                    'success')

        if skipped:
            self.flash('%d name%s had already been reviewed or withdrawn.' % (skipped, '' if skipped == 1 else 's'),
                'warning')

        self.redirect('/staff/names')


@page.website_page('/staff/names/history')
class NameHistoryHandler(NamesStaffHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    def get(self):
        query = self.get_argument('q', '').strip()[:NAME_MAX_LENGTH]
        status = self.get_argument('status', '').upper()
        try:
            page_number = max(int(self.get_argument('page', '1')), 1)
        except ValueError:
            page_number = 1

        conditions, params = [], []
        if query:
            pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            if query.isdigit():
                conditions.append("(name_requests.avatar_id = ? OR name_requests.name LIKE ? ESCAPE '\\')")
                params.extend([int(query), pattern])
            else:
                conditions.append("name_requests.name LIKE ? ESCAPE '\\'")
                params.append(pattern)

        if status in STATUSES:
            conditions.append('name_requests.status = ?')
            params.append(status)
        else:
            status = ''

        rows = self.db.query(
            'SELECT name_requests.*, users.username AS reviewer FROM name_requests '
            'LEFT JOIN users ON users.id = name_requests.reviewer_id' +
            (' WHERE ' + ' AND '.join(conditions) if conditions else '') +
            ' ORDER BY name_requests.id DESC LIMIT ? OFFSET ?',
            params + [HISTORY_PAGE_SIZE + 1, (page_number - 1) * HISTORY_PAGE_SIZE])

        self.render_names('staff/names_history.html', rows=rows[:HISTORY_PAGE_SIZE], query=query, status=status,
            statuses=STATUSES, page_number=page_number, has_more=len(rows) > HISTORY_PAGE_SIZE)


@page.website_page('/staff/names/blacklist')
class NameBlacklistHandler(NamesStaffHandlerBase):
    """The words the game's judgeName refuses in a typed name, when it loads names/blacklist.json."""

    @page.require_access(page.ACCESS_MODERATOR)
    def get(self):
        self.render_names('staff/names_blacklist.html', words=blacklist_words(self.db))

    @page.require_access(page.ACCESS_MODERATOR)
    def post(self):
        action = self.get_argument('action', '')
        if action == 'add':
            words = set(word.strip().lower() for word in re.split(r'[\s,]+', self.get_argument('words', '')))
            words.discard('')
            invalid = sorted(word for word in words if not BLACKLIST_WORD.match(word))
            if invalid or not words:
                self.flash('Blacklisted words are 2 to 32 letters, digits, apostrophes or hyphens.', 'danger')
            else:
                added = []
                for word in sorted(words):
                    cursor = self.db.execute('INSERT OR IGNORE INTO name_blacklist (word, added_by, added_at) '
                        'VALUES (?, ?, ?)', (word, self.current_user['id'], db.now()))
                    if cursor.rowcount:
                        added.append(word)

                if added:
                    staff.audit(self, 'blacklist.add', ', '.join(added))
                    self.flash('Added %s to the blacklist.' % ', '.join(added), 'success')
                else:
                    self.flash('Those words were already on the blacklist.', 'info')
        elif action == 'remove':
            word = self.get_argument('word', '')
            if self.db.execute('DELETE FROM name_blacklist WHERE word = ?', (word,)).rowcount:
                staff.audit(self, 'blacklist.remove', word)
                self.flash('Removed %s from the blacklist.' % word, 'success')
        else:
            raise tornado.web.HTTPError(400)

        self.redirect('/staff/names/blacklist')
