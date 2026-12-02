"""
The website's connection to the game's UberDOG RPC server
(see pirates/web/PiratesRPCServiceUD.py in the game).

The UberDOG serves XML-RPC at game.rpc_url (rpc-hostname, rpc-port and the
/PRPC2 path in the game's config), only to the addresses listed with
rpc-whitelist-ip. Its methods are named <service>.<method>, such as
cluster.ping or districtTracker.getShards, and each one answers with a JSON
string that carries a code (200 on success), a message and the method's own
results.

gameStats.getStats adds anonymous live statistics (see GameStatsUD.py in the
game). A game without it, or one that fails to answer it, still reports its
districts, just without the statistics.

Every call runs on a thread pool with a short timeout, so a game server that is
down or stuck never holds up the website. A background poll keeps a cached
status of the game that pages read with get_cached_status.
"""

import asyncio
import concurrent.futures
import copy
import functools
import json
import logging
import re
import time
import urllib.parse
import xml.sax.saxutils
import xmlrpc.client

import tornado.ioloop

from pirates import admin_rpc

logger = logging.getLogger()

# The game's RPC result codes (see pirates/web/RPCGlobals.py):
RESPONSE_SUCCESS = 200

# OTP_CHANNEL_ALL_CLIENTS, every client is subscribed to it (see otp/distributed/OtpDoGlobals.py):
CHANNEL_ALL_CLIENTS = 10

# The kick reason that tells the client it was logged out by an administrator
# (see the ~kick magic word in pirates/ai/PiratesMagicWordManagerAI.py):
KICK_REASON_ADMIN = 151

DEFAULT_TIMEOUT = 3.0
DEFAULT_INTERVAL = 30


def avatar_channel(avatar_id):
    """The channel an avatar's client is subscribed to (DistributedObject.GetPuppetConnectionChannel)."""
    return int(avatar_id) + (1 << 32)


class GameClusterError(Exception):
    """The game server could not be reached, or it refused the call."""


class _TimeoutTransport(xmlrpc.client.Transport):

    def __init__(self, timeout, **kwargs):
        super().__init__(**kwargs)
        self.timeout = timeout

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = self.timeout
        return connection


class _SafeTimeoutTransport(xmlrpc.client.SafeTransport):

    def __init__(self, timeout, **kwargs):
        super().__init__(**kwargs)
        self.timeout = timeout

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = self.timeout
        return connection


class _Marshaller(xmlrpc.client.Marshaller):
    """
    Sends integers too big for XML-RPC's <int> as <i8>, which the game's
    xmlrpc.server reads, since the game's channels are 64 bit.
    """

    dispatch = dict(xmlrpc.client.Marshaller.dispatch)

    def dump_long(self, value, write):
        tag = 'int' if xmlrpc.client.MININT <= value <= xmlrpc.client.MAXINT else 'i8'
        write('<value><%s>%d</%s></value>\n' % (tag, int(value), tag))

    dispatch[int] = dump_long


def build_request(method, params):
    """An XML-RPC methodCall body, like xmlrpc.client.dumps."""
    return ("<?xml version='1.0'?>\n<methodCall>\n<methodName>%s</methodName>\n%s</methodCall>\n" % (
        xml.sax.saxutils.escape(method), _Marshaller('utf-8', allow_none=True).dumps(tuple(params)))).encode('utf-8')


def district_status(population, limits):
    """
    How busy a district is, from its population and its shard-pop-limit-low
    and shard-pop-limit-high (see DistributedPopulationTrackerAI.getPopLimits).
    """

    try:
        low, high = int(limits[0]), int(limits[1])
    except (TypeError, ValueError, IndexError):
        low, high = 0, 0

    if high and population >= high:
        return 'full'

    if low and population >= low:
        return 'busy'

    return 'open'


def parse_districts(districts):
    """
    Turns districtTracker.getShards' districts, a dictionary of the status each
    district last reported keyed by its channel (see DistrictTrackerAI), into
    the website's list of districts.
    """

    results = []
    for channel, info in sorted((districts or {}).items()):
        if not isinstance(info, dict):
            continue

        try:
            population = max(int(info.get('population', 0)), 0)
        except (TypeError, ValueError):
            population = 0

        name = str(info.get('districtName') or 'District %s' % info.get('shardId', channel))
        results.append({
            'name': name,
            'population': population,
            'status': district_status(population, info.get('populationLimits')),
        })

    results.sort(key=lambda district: district['name'].lower())
    return results


def parse_holiday_districts(districts):
    """Keep each district's reported holiday IDs; missing or invalid reports are unknown."""
    results = []
    for channel, info in sorted(districts.items()):
        if not isinstance(info, dict):
            results.append({'name': 'District %s' % channel, 'holidays': None})
            continue
        name = str(info.get('districtName') or 'District %s' % info.get('shardId', channel))
        holidays = info.get('holidays')
        if (not isinstance(holidays, list)
                or any(not isinstance(holiday, int) or isinstance(holiday, bool) or holiday <= 0
                       for holiday in holidays)):
            holidays = None
        results.append({'name': name, 'holidays': holidays})
    results.sort(key=lambda district: district['name'].lower())
    return results


MAX_AREAS = 40
MAX_EVENTS = 20


def _count(value):
    """A non-negative integer, or None when the game didn't send one."""
    if isinstance(value, bool) or value is None:
        return None

    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return None


def _text(value, limit=80):
    if not isinstance(value, str) or not value.strip():
        return None

    return value.strip()[:limit]


def parse_stats(stats):
    """
    Turns gameStats.getStats' stats into the website's statistics, keeping only
    the numbers and names it expects. Anything missing or malformed is None (or
    an empty list), so an older or partly broken game still shows what it can.
    """

    if not isinstance(stats, dict):
        return None

    def created(key):
        value = stats.get(key)
        if not isinstance(value, dict):
            return None
        return {'accounts': _count(value.get('accounts')), 'pirates': _count(value.get('pirates'))}

    areas = []
    for area in stats.get('areas') if isinstance(stats.get('areas'), list) else []:
        if isinstance(area, dict) and _text(area.get('name')) and _count(area.get('population')):
            areas.append({'name': _text(area['name']), 'population': _count(area['population'])})
    areas.sort(key=lambda area: (-area['population'], area['name'].lower()))

    events = stats.get('events') if isinstance(stats.get('events'), list) else []
    return {
        'server_version': _text(stats.get('serverVersion')),
        'revision': _text(stats.get('revision'), 40),
        'started_at': _count(stats.get('startedAt')),
        'uptime': _count(stats.get('uptime')),
        'peak_population': _count(stats.get('peakPopulation')),
        'peak_at': _count(stats.get('peakTime')),
        'areas': areas[:MAX_AREAS],
        'events': sorted({_text(event) for event in events if _text(event)})[:MAX_EVENTS],
        'ships': {
            'player': _count(stats.get('playerShips')),
            'player_at_sea': _count(stats.get('playerShipsAtSea')),
            'player_docked': _count(stats.get('playerShipsDocked')),
            'npc': _count(stats.get('npcShips')),
            'flagships': _count(stats.get('flagships')),
        },
        'enemies': _count(stats.get('enemies')),
        'enemies_in_combat': _count(stats.get('enemiesInCombat')),
        'players_in_combat': _count(stats.get('playersInCombat')),
        'guilds': _count(stats.get('guilds')),
        'accounts': _count(stats.get('accounts')),
        'created_today': created('createdToday'),
        'created_since_start': created('createdSinceStart'),
    }


def format_duration(seconds):
    """An uptime such as '3d 4h' or '12m'."""
    seconds = _count(seconds)
    if seconds is None:
        return ''

    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    if days:
        return '%dd %dh' % (days, hours)
    if hours:
        return '%dh %dm' % (hours, minutes)
    return '%dm' % minutes


class GameCluster(object):

    def __init__(self, rpc_url, timeout=DEFAULT_TIMEOUT, interval=DEFAULT_INTERVAL, broadcast_secret='',
            kick_secret='', admin_rpc_mode='legacy', holiday_secret=''):
        self.rpc_url = rpc_url or ''
        self.timeout = float(timeout)
        self.interval = float(interval)
        self.broadcast_secret = broadcast_secret
        self.kick_secret = kick_secret
        self.admin_rpc_mode = admin_rpc_mode
        self.holiday_secret = holiday_secret
        self.status = None
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='game-rpc')
        self._poller = None
        self._pending = None

    @classmethod
    def from_config(cls, config):
        return cls(config.get_value('game.rpc_url', default=''),
            timeout=config.get_value('game.rpc_timeout', default=DEFAULT_TIMEOUT),
            interval=config.get_value('game.status_interval', default=DEFAULT_INTERVAL),
            broadcast_secret=config.get_value('game.broadcast_secret', default=''),
            kick_secret=config.get_value('game.kick_secret', default=''),
            admin_rpc_mode=config.get_value('game.admin_rpc_mode', default='legacy'),
            holiday_secret=config.get_value('game.holiday_secret', default=''))

    @property
    def enabled(self):
        return bool(self.rpc_url)

    def _request(self, method, params):
        parts = urllib.parse.urlsplit(self.rpc_url)
        transport_class = _SafeTimeoutTransport if parts.scheme == 'https' else _TimeoutTransport
        response = transport_class(self.timeout).request(parts.netloc, parts.path or '/RPC2',
            build_request(method, params))
        return response[0] if len(response) == 1 else response

    def call_blocking(self, method, *params):
        """
        Calls an RPC method and returns its decoded results, raising
        GameClusterError when the game can't be reached or refuses the call.
        This blocks, the website calls it through call() instead.
        """

        if not self.enabled:
            raise GameClusterError('No game.rpc_url is configured.')

        try:
            response = self._request(method, params)
        except (OSError, xmlrpc.client.Error, ValueError) as e:
            raise GameClusterError('%s failed: %s' % (method, e))
        except Exception as e:
            # http.client raises a few errors of its own when the game hangs up...
            raise GameClusterError('%s failed: %r' % (method, e))

        try:
            results = json.loads(response) if isinstance(response, str) else response
        except ValueError:
            raise GameClusterError('%s returned something that is not JSON.' % method)

        if not isinstance(results, dict):
            raise GameClusterError('%s returned something unexpected.' % method)

        if results.get('code') != RESPONSE_SUCCESS:
            raise GameClusterError('%s failed: %s' % (method, results.get('message', 'unknown error')))

        return results

    async def call(self, method, *params):
        """Calls an RPC method off the IOLoop, see call_blocking."""
        try:
            return await tornado.ioloop.IOLoop.current().run_in_executor(
                self._executor, functools.partial(self.call_blocking, method, *params))
        except RuntimeError:
            # the executor has been shut down:
            raise GameClusterError('%s failed: the website is shutting down.' % method)

    def admin_call_blocking(self, action, *arguments):
        """Use the selected administrative RPC mode without falling back from signing."""
        if action not in ('broadcastSystemMessage', 'kickChannel', 'startHoliday', 'stopHoliday'):
            raise GameClusterError('Unknown administrative game action.')
        if self.admin_rpc_mode == 'legacy':
            if self.broadcast_secret or self.kick_secret or self.holiday_secret:
                raise GameClusterError('Signing credentials are set; set game.admin_rpc_mode to signed '
                    'instead of using unsigned RPC.')
            if action == 'broadcastSystemMessage':
                if len(arguments) != 1 or not isinstance(arguments[0], str):
                    raise GameClusterError('Invalid system message.')
                return self.call_blocking('cluster.systemMessage', admin_rpc.format_system_message(arguments[0]))
            if action == 'kickChannel':
                return self.call_blocking('cluster.kickChannel', *arguments)
            if action == 'startHoliday':
                return self.call_blocking('newsManager.startHoliday', *arguments, False)
            return self.call_blocking('newsManager.stopHoliday', *arguments)
        if self.admin_rpc_mode != 'signed':
            raise GameClusterError('game.admin_rpc_mode must be legacy or signed.')

        if action == 'broadcastSystemMessage':
            secret_name = 'broadcast_secret'
        elif action == 'kickChannel':
            secret_name = 'kick_secret'
        else:
            secret_name = 'holiday_secret'
        secret = getattr(self, secret_name)
        if not admin_rpc.valid_secret(secret):
            raise GameClusterError('game.%s is missing or too short.' % secret_name)
        if action == 'kickChannel' and secret == self.broadcast_secret:
            raise GameClusterError('game.kick_secret must differ from game.broadcast_secret.')
        if secret_name == 'holiday_secret' and secret in (self.broadcast_secret, self.kick_secret):
            raise GameClusterError('game.holiday_secret must differ from the broadcast and kick secrets.')
        challenge = self.call_blocking('admin.getChallenge')
        nonce, issued_at = challenge.get('challenge'), challenge.get('issued_at')
        if (not isinstance(nonce, str) or re.fullmatch(r'[0-9a-f]{64}', nonce) is None
                or not isinstance(issued_at, str) or not issued_at.isascii()
                or not issued_at.isdigit() or len(issued_at) > 16):
            raise GameClusterError('The game returned an invalid administrative challenge.')
        signature = admin_rpc.sign(secret, action, issued_at, nonce, arguments)
        return self.call_blocking('admin.' + action, *arguments, issued_at, nonce, signature)

    async def admin_call(self, action, *arguments):
        try:
            return await tornado.ioloop.IOLoop.current().run_in_executor(
                self._executor, functools.partial(self.admin_call_blocking, action, *arguments))
        except RuntimeError:
            raise GameClusterError('%s failed: the website is shutting down.' % action)

    # The cached status:

    async def refresh(self):
        """Polls the game for its status, or waits for the poll that is already underway."""
        if self._pending is None or self._pending.done():
            self._pending = asyncio.ensure_future(self._poll())

        return await self._pending

    async def _poll(self):
        status = {'online': False, 'population': 0, 'districts': [], 'stats': None,
                  'holiday_districts': None, 'updated_at': int(time.time())}
        try:
            ping = await self.call('cluster.ping', 'pong')
            if ping.get('response') != 'pong':
                raise GameClusterError('The game server returned an invalid ping response.')
            shards = await self.call('districtTracker.getShards')
            if not isinstance(shards.get('districts'), dict):
                raise GameClusterError('The game server returned invalid district status.')
            status['districts'] = parse_districts(shards.get('districts'))
            status['holiday_districts'] = parse_holiday_districts(shards['districts'])
            status['online'] = bool(status['districts'])
        except GameClusterError as e:
            if self.status is None or self.status['online']:
                logger.warning('The game server is offline: %s' % e)
        else:
            if status['online']:
                status['stats'] = await self._poll_stats()

        status['population'] = sum(district['population'] for district in status['districts'])
        status['updated_at'] = int(time.time())
        self.status = status
        return status

    async def _poll_stats(self):
        try:
            return parse_stats((await self.call('gameStats.getStats')).get('stats'))
        except GameClusterError as e:
            if self.status is None or self.status.get('stats') is not None:
                logger.warning('The game server sent no statistics: %s' % e)
            return None

    def start(self):
        """Starts polling the game's status in the background."""
        if self._poller is not None or not self.enabled:
            return

        io_loop = tornado.ioloop.IOLoop.current()
        io_loop.spawn_callback(self.refresh)
        self._poller = tornado.ioloop.PeriodicCallback(self.refresh, self.interval * 1000, jitter=0.1)
        self._poller.start()

    def stop(self):
        if self._poller is not None:
            self._poller.stop()
            self._poller = None

        self._executor.shutdown(wait=False)


def attach(application):
    """Gives an application its game cluster and starts polling, unless it already has one."""
    if getattr(application, 'game_cluster', None) is None:
        application.game_cluster = GameCluster.from_config(application.config)

    application.game_cluster.start()
    return application.game_cluster


def get_cached_status(application):
    """
    The game's status as of the last poll:
        {'online': bool, 'population': int,
         'districts': [{'name': str, 'population': int, 'status': 'open'|'busy'|'full'}, ...],
         'holiday_districts': [{'name': str, 'holidays': [int, ...] or None}, ...] or None,
         'stats': parse_stats' statistics, or None when the game sent none,
         'updated_at': int (unix time)}
    or None before the first poll has finished (or when no game.rpc_url is set).
    """

    cluster = getattr(application, 'game_cluster', None)
    if cluster is None or cluster.status is None:
        return None
    if time.time() - cluster.status['updated_at'] > cluster.interval * 2 + cluster.timeout * 2:
        return None

    return copy.deepcopy(cluster.status)
