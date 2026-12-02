"""
The staff dashboard: the numbers that matter at a glance, the game's status,
the maintenance notices shown on /status, the admin's game controls and the
audit log every staff action is written to.
"""

import calendar
import datetime

import tornado.web

from pirates import admin_rpc, db, game_cluster, page
from pirates.pages import status as status_pages

db.register_schema('staff', [
    """
    CREATE TABLE staff_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        username TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL,
        target TEXT NOT NULL DEFAULT '',
        details TEXT NOT NULL DEFAULT '',
        ip TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL
    );
    CREATE INDEX staff_audit_created ON staff_audit(created_at);
    """,
])

AUDIT_PAGE_SIZE = 25
SYSTEM_MESSAGE_MAX_LENGTH = admin_rpc.MESSAGE_MAX_LENGTH
NOTICE_TITLE_MAX_LENGTH = 120
NOTICE_BODY_MAX_LENGTH = 2000
MAX_HOLIDAY_HOURS = 365 * 24

# IDs match pirates.ai.HolidayGlobals in the game. Descriptions distinguish
# implemented effects from legacy event announcements.
HOLIDAYS = {
    1: ('Double Reputation - all', 'Doubles combat reputation for all pirates.', 'Historical 2008 dates; manual only.'),
    2: ('Blackjack Friday', 'Announces the Blackjack Friday event; its legacy gameplay may vary.',
        'Fridays, 15:00 to 21:00.'),
    3: ('Free Hat Week', 'Makes Free Hat Week items and holiday objects available.',
        'Historical 2008 dates; manual only.'),
    4: ('Valentine Flirt', 'Adds the flirt emote to the SpeedChat menu.', 'Yearly, February 14 to 18.'),
    5: ("St. Patrick's Day", 'Enables holiday tattoos and green hair.', 'Yearly, March 14 to 18.'),
    6: ('Double Reputation - paid', 'Doubles combat reputation for paid accounts.',
        'Historical 2008 dates; manual only.'),
    7: ("Mother's Day", "Makes Mother's Day tattoos available.", 'Yearly, May 10 to 12.'),
    9: ("Father's Day", "Announces the legacy Father's Day quest; quest availability may vary.",
        'Yearly, June 13 to 16.'),
    10: ('Fourth of July', 'Enables the Fourth of July fireworks show.',
         'Yearly, July 3 at 18:00 to July 7.'),
    11: ('Half-Off Customization', 'Halves customization prices for paid accounts.',
         'Historical 2008 dates; manual only.'),
    12: ('All Access Weekend', 'Enables all-access treatment in supported shops.',
         'Historical 2008 dates; manual only.'),
    13: ('Halloween', 'Changes the world to the Halloween time-of-day cycle.',
         'Yearly, October 31 at 03:00 to November 3.'),
    14: ('Double Gold - all', 'Doubles gold credited to pirates for all accounts.',
         'Historical 2008 dates; manual only.'),
    15: ('Double Gold - paid', 'Doubles gold credited to paid accounts; it can stack with Double Gold - all.',
         'Historical 2008 dates; manual only.'),
    16: ("Jolly Roger's Curse", 'Enables the Jolly Curse moon cycle and its warnings.',
         'Historical 2008 dates; manual only.'),
    17: ("Founders' Feast", "Enables Founders' Feast holiday objects, including festivities in Tortuga.",
         'Historical 2008 dates; manual only.'),
    18: ('Thanksgiving Free Item', 'Makes the Thanksgiving holiday clothing available.',
         'Historical 2008 dates; manual only.'),
    19: ('Cursed Night', 'Enables the Jolly Curse time-of-day cycle.',
         'Historical 2008 dates; manual only.'),
    20: ('Jolly Curse (Automatic)', 'Enables the Jolly Curse moon cycle and its warnings; not a Christmas event.',
         'Historical December 2008 dates; manual only.'),
}

# The tables the news section might keep its posts in, newest first by the
# first of these columns it has:
NEWS_TABLES = ('news_posts', 'news', 'posts')
NEWS_ORDER_COLUMNS = ('published_at', 'created_at', 'id')


def audit(handler, action, target='', details=''):
    """Writes a staff action to the audit log, as done by the handler's signed in user."""
    user = handler.current_user
    return handler.db.insert(
        'INSERT INTO staff_audit (user_id, username, action, target, details, ip, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        (user['id'] if user else None, user['username'] if user else '', action, str(target)[:256],
         str(details)[:1000], handler.request.remote_ip or '', db.now()))


def latest_news(database, limit=5):
    """The latest news posts, or [] when the news section has no posts table."""
    for table in NEWS_TABLES:
        if database.query_one("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)) is None:
            continue

        # the table name comes from NEWS_TABLES, never from a request:
        columns = set(row['name'] for row in database.query('PRAGMA table_info(%s)' % table))
        if 'title' not in columns:
            continue

        order = next((column for column in NEWS_ORDER_COLUMNS if column in columns), 'rowid')
        timestamp = next((column for column in ('published_at', 'created_at') if column in columns), None)
        rows = database.query('SELECT title%s FROM %s ORDER BY %s DESC LIMIT ?' % (
            ', %s AS posted_at' % timestamp if timestamp else '', table, order), (limit,))
        return [{'title': row['title'], 'posted_at': row['posted_at'] if timestamp else None} for row in rows]

    return []


def parse_utc_datetime(value):
    """Reads a datetime-local field (YYYY-MM-DDTHH:MM) as UTC, returning a unix time or None."""
    value = (value or '').strip()
    if not value:
        return None

    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            return calendar.timegm(datetime.datetime.strptime(value, fmt).timetuple())
        except ValueError:
            continue

    raise ValueError(value)


def admin_statistics(database, now):
    """Aggregate existing website records without collecting additional personal data."""
    week_ago = now - 7 * 86400
    accounts = database.query_one(
        'SELECT COUNT(*) AS total, '
        'COUNT(CASE WHEN email_verified = 1 THEN 1 END) AS verified, '
        'COUNT(CASE WHEN banned = 1 THEN 1 END) AS banned, '
        'COUNT(CASE WHEN created_at >= ? AND created_at <= ? THEN 1 END) AS created_week, '
        'COUNT(CASE WHEN last_login_at >= ? AND last_login_at <= ? THEN 1 END) AS signed_in_week '
        'FROM users', (week_ago, now, week_ago, now))
    sessions = database.query_one('SELECT COUNT(*) AS count FROM sessions WHERE expires_at > ?', (now,))['count']
    names = database.query_one(
        "SELECT COUNT(CASE WHEN status = 'PENDING' AND removed_at IS NULL THEN 1 END) AS pending, "
        "COUNT(CASE WHEN reviewed_at >= ? AND reviewed_at <= ? THEN 1 END) AS reviewed_week "
        'FROM name_requests', (week_ago, now))
    posts = database.query_one(
        "SELECT COUNT(CASE WHEN status != 'draft' AND published_at <= ? THEN 1 END) AS published, "
        "COUNT(CASE WHEN status = 'scheduled' AND published_at > ? THEN 1 END) AS scheduled, "
        "COUNT(CASE WHEN status = 'draft' THEN 1 END) AS draft FROM news_posts", (now, now))

    today = now - now % 86400
    first_day = today - 6 * 86400
    rows = database.query('SELECT CAST(created_at / 86400 AS INTEGER) AS day, COUNT(*) AS count FROM users '
        'WHERE created_at >= ? AND created_at <= ? GROUP BY day', (first_day, now))
    by_day = {row['day']: row['count'] for row in rows}
    registrations = []
    for day in range(first_day, today + 1, 86400):
        registrations.append({
            'date': datetime.datetime.fromtimestamp(day, datetime.timezone.utc).strftime('%d %b'),
            'count': by_day.get(day // 86400, 0),
        })
    return {'accounts': accounts, 'sessions': sessions, 'names': names, 'posts': posts,
        'registrations': registrations}


def holiday_views(status):
    reports = status.get('holiday_districts') if status and status.get('online') else None
    result = []
    for holiday_id, (name, details, schedule) in HOLIDAYS.items():
        active = [district['name'] for district in reports or []
                  if district['holidays'] is not None and holiday_id in district['holidays']]
        inactive = [district['name'] for district in reports or []
                    if district['holidays'] is not None and holiday_id not in district['holidays']]
        unknown = [district['name'] for district in reports or [] if district['holidays'] is None]
        if not reports or (unknown and not active):
            state = 'Unknown'
        elif unknown:
            state = 'Partly active / unknown'
        elif not active:
            state = 'Inactive'
        elif inactive:
            state = 'Partly active'
        else:
            state = 'Active'
        result.append({'id': holiday_id, 'name': name, 'details': details, 'schedule': schedule,
                       'state': state, 'active': active, 'inactive': inactive, 'unknown': unknown})
    return result


class StaffHandlerBase(page.WebsiteHandlerBase):
    NavSection = 'staff'

    def back_to_dashboard(self, anchor=''):
        self.redirect('/staff' + ('#' + anchor if anchor else ''))

    def back_to_game(self):
        destination = '/staff/admin' if self.get_body_argument('return_to', '') == 'admin' else '/staff'
        self.redirect(destination + '#game')


@page.website_page('/staff')
class StaffDashboardHandler(StaffHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    def get(self):
        now = db.now()
        try:
            audit_page = max(int(self.get_argument('audit_page', '1')), 1)
        except ValueError:
            audit_page = 1

        audit_rows = self.db.query('SELECT * FROM staff_audit ORDER BY id DESC LIMIT ? OFFSET ?',
            (AUDIT_PAGE_SIZE + 1, (audit_page - 1) * AUDIT_PAGE_SIZE))

        counts = {
            'pending_names': self.db.query_one("SELECT COUNT(*) AS count FROM name_requests "
                "WHERE status = 'PENDING' AND removed_at IS NULL")['count'],
            'users': self.db.query_one('SELECT COUNT(*) AS count FROM users')['count'],
            'sessions': self.db.query_one('SELECT COUNT(*) AS count FROM sessions WHERE created_at > ? '
                'AND expires_at > ?', (now - 86400, now))['count'],
        }

        status = game_cluster.get_cached_status(self.application)
        self.set_header('Cache-Control', 'private, no-store')
        self.render_page('staff/dashboard.html',
            counts=counts,
            news=latest_news(self.db),
            status=status,
            holidays=holiday_views(status),
            MAX_HOLIDAY_HOURS=MAX_HOLIDAY_HOURS,
            game_enabled=bool(self.game_cluster and self.game_cluster.enabled),
            notices=status_pages.get_notices(self.db, now),
            audit_rows=audit_rows[:AUDIT_PAGE_SIZE],
            audit_page=audit_page,
            audit_more=len(audit_rows) > AUDIT_PAGE_SIZE,
            now=now,
            format_timestamp=status_pages.format_timestamp,
            format_age=status_pages.format_age,
            ACCESS_GAME_MASTER=page.ACCESS_GAME_MASTER,
            SYSTEM_MESSAGE_MAX_LENGTH=SYSTEM_MESSAGE_MAX_LENGTH,
            admin_rpc=admin_rpc,
            admin_dashboard=False)


@page.website_page('/staff/admin')
class AdminDashboardHandler(StaffHandlerBase):
    """Additional aggregate analytics and existing game controls, for administrators only."""

    @page.require_access(page.ACCESS_ADMIN)
    def get(self):
        now = db.now()
        status = game_cluster.get_cached_status(self.application)
        stats = status.get('stats') if status and status.get('online') else None
        self.set_header('Cache-Control', 'private, no-store')
        self.render_page('staff/admin.html',
            analytics=admin_statistics(self.db, now),
            status=status,
            game_enabled=bool(self.game_cluster and self.game_cluster.enabled),
            game_tiles=status_pages.stat_tiles(stats, status['population']) if stats else [],
            stats=stats,
            audit_rows=self.db.query('SELECT username, action, target, details, created_at FROM staff_audit '
                'ORDER BY id DESC LIMIT 20'),
            account_audit=self.db.query('SELECT staff_username, target_username, action, details, created_at '
                'FROM account_audit ORDER BY id DESC LIMIT 10'),
            now=now,
            format_age=status_pages.format_age,
            format_timestamp=status_pages.format_timestamp,
            SYSTEM_MESSAGE_MAX_LENGTH=SYSTEM_MESSAGE_MAX_LENGTH,
            admin_rpc=admin_rpc,
            admin_dashboard=True)


@page.website_page('/staff/notices')
class StaffNoticesHandler(StaffHandlerBase):
    """Adds and removes the planned maintenance notices shown on /status."""

    @page.require_access(page.ACCESS_GAME_MASTER)
    def post(self):
        action = self.get_argument('action', '')
        if action == 'add':
            self.add_notice()
        elif action == 'delete':
            self.delete_notice()
        else:
            raise tornado.web.HTTPError(400)

        self.back_to_dashboard('notices')

    def add_notice(self):
        title = self.get_argument('title', '').strip()
        body = self.get_argument('body', '').strip()
        if not title:
            self.flash('A maintenance notice needs a title.', 'danger')
            return

        if len(title) > NOTICE_TITLE_MAX_LENGTH or len(body) > NOTICE_BODY_MAX_LENGTH:
            self.flash('That maintenance notice is too long.', 'danger')
            return

        try:
            starts_at = parse_utc_datetime(self.get_argument('starts_at', '')) or db.now()
            ends_at = parse_utc_datetime(self.get_argument('ends_at', ''))
        except ValueError:
            self.flash('The start and end times should look like 2026-12-01 18:00.', 'danger')
            return

        if ends_at is not None and ends_at <= starts_at:
            self.flash('A maintenance notice has to end after it starts.', 'danger')
            return

        self.db.insert('INSERT INTO status_notices (title, body, starts_at, ends_at, created_by, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?)', (title, body, starts_at, ends_at, self.current_user['id'], db.now()))
        audit(self, 'notice.add', title, '%s to %s' % (status_pages.format_timestamp(starts_at),
            status_pages.format_timestamp(ends_at) if ends_at else 'until removed'))
        self.flash('The maintenance notice is up on the status page.', 'success')

    def delete_notice(self):
        try:
            notice_id = int(self.get_argument('id', ''))
        except ValueError:
            raise tornado.web.HTTPError(400)

        notice = self.db.query_one('SELECT * FROM status_notices WHERE id = ?', (notice_id,))
        if notice is None:
            self.flash('That maintenance notice was already removed.', 'warning')
            return

        self.db.execute('DELETE FROM status_notices WHERE id = ?', (notice_id,))
        audit(self, 'notice.delete', notice['title'])
        self.flash('The maintenance notice was removed.', 'success')


class GameActionHandlerBase(StaffHandlerBase):

    def raw_message(self):
        # Tornado's get_argument replaces some control bytes before validation.
        values = self.request.body_arguments.get('message', [])
        if len(values) > 1:
            raise tornado.web.HTTPError(400)
        return self.decode_argument(values[0], name='message') if values else ''

    def confirmed(self):
        if self.get_argument('confirm', '') != 'yes':
            self.flash('Tick the confirmation box to do that.', 'danger')
            return False

        return True

    async def run_action(self, action, target, details, method, *params):
        audit_id = audit(self, action, target, '%s (pending)' % details)
        try:
            if not (self.game_cluster and self.game_cluster.enabled):
                raise game_cluster.GameClusterError('game.rpc_url is not set.')
            await self.game_cluster.admin_call(method, *params)
        except game_cluster.GameClusterError as e:
            self.db.execute('UPDATE staff_audit SET details = ? WHERE id = ?',
                (('%s (unconfirmed: %s)' % (details, e))[:1000], audit_id))
            self.flash('Could not confirm the game action: %s. It may have been submitted; check before retrying.' % e,
                'danger')
            return False

        self.db.execute('UPDATE staff_audit SET details = ? WHERE id = ?', (('%s (submitted)' % details)[:1000], audit_id))
        return True


@page.website_page('/staff/game/message')
class StaffSystemMessageHandler(GameActionHandlerBase):
    """Sends a system message to every connected game client."""

    @page.require_access(page.ACCESS_ADMIN)
    async def post(self):
        try:
            message = admin_rpc.validate_message(self.raw_message())
        except ValueError as error:
            self.flash(str(error), 'danger')
        else:
            if self.confirmed() and await self.run_action(
                    'game.system_message', 'all clients', message, 'broadcastSystemMessage', message):
                self.flash('The game accepted the system message for broadcast; client delivery is not acknowledged.',
                    'success')

        self.back_to_game()


@page.website_page('/staff/game/kick')
class StaffKickHandler(GameActionHandlerBase):
    """Disconnects a pirate, a raw channel or everybody."""

    DEFAULT_MESSAGE = 'You have been logged out by an administrator.'

    @page.require_access(page.ACCESS_ADMIN)
    async def post(self):
        target_type = self.get_argument('target_type', 'avatar')
        message = self.raw_message()[:200]
        if not message:
            message = self.DEFAULT_MESSAGE
        try:
            if target_type == 'everyone':
                channel, target = game_cluster.CHANNEL_ALL_CLIENTS, 'everyone'
            elif target_type == 'avatar':
                avatar_id = int(self.get_argument('target', ''))
                if not 0 < avatar_id < 2 ** 32:
                    raise ValueError

                channel, target = game_cluster.avatar_channel(avatar_id), 'avatar %d' % avatar_id
            elif target_type == 'channel':
                channel = int(self.get_argument('target', ''))
                if not 0 < channel < 2 ** 64:
                    raise ValueError

                target = 'channel %d' % channel
            else:
                raise ValueError
        except ValueError:
            self.flash('Enter the avatar id or channel to kick.', 'danger')
            self.back_to_game()
            return

        try:
            message = admin_rpc.validate_message(message, max_length=200)
        except ValueError as error:
            self.flash(str(error), 'danger')
            self.back_to_game()
            return

        if self.confirmed():
            if await self.run_action('game.kick', target, message, 'kickChannel', channel,
                    game_cluster.KICK_REASON_ADMIN, message):
                self.flash('The game accepted the kick for %s.' % target, 'success')

        self.back_to_game()


@page.website_page('/staff/game/holiday')
class StaffHolidayHandler(GameActionHandlerBase):
    """Starts or stops a game holiday across the current districts."""

    def back_to_holidays(self):
        self.redirect('/staff?holiday_feedback=1#holidays')

    @page.require_access(page.ACCESS_ADMIN)
    async def post(self):
        action = self.get_body_argument('action', '')
        holiday_text = self.get_body_argument('holiday_id', '')
        if (action not in ('start', 'stop') or not holiday_text.isascii() or not holiday_text.isdigit()
                or len(holiday_text) > 5 or int(holiday_text) not in HOLIDAYS):
            self.flash('Select a valid holiday and action.', 'danger')
            self.back_to_holidays()
            return

        holiday_id = int(holiday_text)
        name = HOLIDAYS[holiday_id][0]
        if action == 'start':
            hours_text = self.get_body_argument('hours', '')
            if (not hours_text.isascii() or not hours_text.isdigit() or len(hours_text) > 5
                    or not 1 <= int(hours_text) <= MAX_HOLIDAY_HOURS):
                self.flash('Choose a duration between 1 and %d hours.' % MAX_HOLIDAY_HOURS, 'danger')
                self.back_to_holidays()
                return
            hours = int(hours_text)
            details, method, params = '%d hour(s)' % hours, 'startHoliday', (holiday_id, hours * 3600)
        else:
            details, method, params = 'Stop requested', 'stopHoliday', (holiday_id,)

        if self.confirmed() and await self.run_action(
                'game.holiday.' + action, '%s (%d)' % (name, holiday_id), details, method, *params):
            self.flash('The game accepted the holiday request for %s; district changes are not acknowledged. '
                       'Check the reported status before retrying.' % name, 'success')
        self.back_to_holidays()
