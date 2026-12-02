"""
The public server status page and its JSON twin, plus the planned maintenance
notices staff post from the dashboard.
"""

import datetime
import json

from pirates import db, game_cluster, page

# Start polling the game as soon as the website is up:
page.on_application_start(game_cluster.attach)

db.register_schema('status', [
    """
    CREATE TABLE status_notices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '',
        starts_at INTEGER NOT NULL,
        ends_at INTEGER,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at INTEGER NOT NULL
    );
    CREATE INDEX status_notices_ends ON status_notices(ends_at);
    """,
])

STATUS_LABELS = {'open': 'Open', 'busy': 'Busy', 'full': 'Full'}


def format_timestamp(timestamp, with_time=True):
    """A unix time as the website shows it, always in UTC."""
    if timestamp is None:
        return ''

    moment = datetime.datetime.fromtimestamp(int(timestamp), datetime.timezone.utc)
    if not with_time:
        return moment.strftime('%d %b %Y').lstrip('0')

    return moment.strftime('%d %b %Y, %H:%M UTC').lstrip('0')


def iso_timestamp(timestamp):
    if timestamp is None:
        return None

    return datetime.datetime.fromtimestamp(int(timestamp), datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def format_age(timestamp, now=None):
    """How long ago a unix time was, such as '12 seconds ago'."""
    seconds = max(int((now if now is not None else db.now()) - timestamp), 0)
    if seconds < 5:
        return 'just now'

    for unit, size in (('day', 86400), ('hour', 3600), ('minute', 60), ('second', 1)):
        if seconds >= size:
            count = seconds // size
            return '%d %s%s ago' % (count, unit, '' if count == 1 else 's')


def get_notices(database, now=None):
    """The maintenance notices that haven't ended yet, soonest first."""
    now = now if now is not None else db.now()
    return database.query(
        'SELECT * FROM status_notices WHERE ends_at IS NULL OR ends_at > ? ORDER BY starts_at, id', (now,))


def notice_json(notice, now=None):
    now = now if now is not None else db.now()
    return {
        'title': notice['title'],
        'body': notice['body'],
        'starts_at': notice['starts_at'],
        'ends_at': notice['ends_at'],
        'active': notice['starts_at'] <= now,
    }


def format_number(value):
    return '{:,}'.format(value)


def stat_tiles(stats, population):
    """
    The headline numbers for the status page as (value, label, detail) tuples,
    leaving out whatever the game didn't send.
    """

    if not stats:
        return []

    ships = stats.get('ships') or {}
    tiles = []

    def add(value, label, detail=''):
        if value is not None:
            tiles.append((value if isinstance(value, str) else format_number(value), label, detail))

    def details(*parts):
        return ', '.join('%s %s' % (format_number(count), text) for count, text in parts if count is not None)

    add(population, 'Pirates online')
    add(stats.get('peak_population'), 'Peak since restart')
    add(ships.get('player'), 'Player ships out', details((ships.get('player_at_sea'), 'at sea'),
        (ships.get('player_docked'), 'docked')))
    add(ships.get('npc'), 'Enemy ships', details((ships.get('flagships'), 'flagships')))
    add(stats.get('enemies'), 'Enemies roaming', details((stats.get('enemies_in_combat'), 'in a fight')))
    add(stats.get('players_in_combat'), 'Pirates in battle')
    add(stats.get('guilds'), 'Guilds')
    if stats.get('uptime') is not None:
        add(game_cluster.format_duration(stats['uptime']), 'Uptime')

    return tiles


def status_json(application, database):
    """The /api/status document: the cached game status and the maintenance notices."""
    status = game_cluster.get_cached_status(application)
    if status is None:
        # The game hasn't been polled yet:
        status = {'online': None, 'population': 0, 'districts': [], 'updated_at': None}
    status.pop('holiday_districts', None)
    status.setdefault('stats', None)

    now = db.now()
    status['notices'] = [notice_json(notice, now) for notice in get_notices(database, now)]
    return status


@page.website_page('/status')
class StatusPageHandler(page.WebsiteHandlerBase):
    NavSection = 'status'

    def get(self):
        now = db.now()
        status = game_cluster.get_cached_status(self.application)
        self.render_page('status/status.html', status=status, notices=get_notices(self.db, now), now=now,
            status_labels=STATUS_LABELS, format_timestamp=format_timestamp, iso_timestamp=iso_timestamp,
            format_age=format_age, format_number=format_number, stat_tiles=stat_tiles)


@page.website_page('/api/status')
class StatusApiHandler(page.WebsiteHandlerBase):
    """The server status as JSON, for launchers, bots and fan sites."""

    def set_default_headers(self):
        self.set_header('Access-Control-Allow-Origin', '*')
        self.set_header('Access-Control-Allow-Methods', 'GET, HEAD, OPTIONS')
        self.set_header('Access-Control-Max-Age', '86400')

    def options(self):
        self.set_status(204)
        self.finish()

    def get(self):
        interval = int(self.config.get_value('game.status_interval', default=game_cluster.DEFAULT_INTERVAL))
        self.set_header('Content-Type', 'application/json; charset=UTF-8')
        self.set_header('Cache-Control', 'public, max-age=%d' % max(min(interval, 60), 5))
        self.write(json.dumps(status_json(self.application, self.db)))

    def write_error(self, status_code, **kwargs):
        self.set_header('Content-Type', 'application/json; charset=UTF-8')
        self.finish(json.dumps({'error': self._reason}))
