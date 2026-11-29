import json
import socket
import threading
import time
import unittest
from unittest.mock import patch
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

from tornado.testing import AsyncTestCase, gen_test

from pirates import game_cluster, pages
from tests.helpers import WebsiteTestCase

# WebsiteTestCase makes its database before the application loads the pages,
# load them first so their tables are registered:
pages.load_all()


def result(code=200, message='Success', **kwargs):
    """What the game's RPCServiceUD._formatResults returns."""
    results = {'code': code, 'message': message}
    results.update(kwargs)
    return json.dumps(results)


class FakeRPCHandler(SimpleXMLRPCRequestHandler):
    # like the game's PiratesRPCHandler:
    rpc_paths = ('/', '/PRPC2')


class FakeGameServer(object):
    """An XML-RPC server that answers like the game's UberDOG (see PiratesRPCServiceUD)."""

    def __init__(self):
        self.calls = []
        self.shards = {
            # districtTracker.getShards' districts, keyed by channel like DistrictTrackerUD keeps them:
            '401000000': {'shardId': 401000000, 'districtName': 'Abassa', 'population': 12,
                          'populationLimits': [100, 300], 'holidays': []},
            '402000000': {'shardId': 402000000, 'districtName': 'Cortola', 'population': 150,
                          'populationLimits': [100, 300], 'holidays': []},
        }
        self.server = SimpleXMLRPCServer(('127.0.0.1', 0), requestHandler=FakeRPCHandler, logRequests=False,
            allow_none=True)
        self.server.register_function(self.ping, 'cluster.ping')
        self.server.register_function(self.system_message, 'cluster.systemMessage')
        self.server.register_function(self.kick_channel, 'cluster.kickChannel')
        self.server.register_function(self.get_shards, 'districtTracker.getShards')
        self.server.register_function(lambda: result(code=503, message='Invalid setting name'), 'settingsMgr.setSetting')
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return 'http://127.0.0.1:%d/PRPC2' % self.server.server_address[1]

    def ping(self, response):
        self.calls.append(('cluster.ping', response))
        return result(response=response)

    def system_message(self, message):
        self.calls.append(('cluster.systemMessage', message))
        return result()

    def kick_channel(self, channel, reason=1, message=''):
        self.calls.append(('cluster.kickChannel', channel, reason, message))
        return result()

    def get_shards(self):
        self.calls.append(('districtTracker.getShards',))
        return result(districts=self.shards)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def unused_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class DistrictParsingTests(unittest.TestCase):

    def test_district_status_follows_the_population_limits(self):
        self.assertEqual(game_cluster.district_status(10, [100, 300]), 'open')
        self.assertEqual(game_cluster.district_status(100, [100, 300]), 'busy')
        self.assertEqual(game_cluster.district_status(300, [100, 300]), 'full')
        self.assertEqual(game_cluster.district_status(5000, None), 'open')

    def test_parse_districts(self):
        districts = game_cluster.parse_districts({
            '2': {'districtName': 'Zebra', 'population': 3, 'populationLimits': [1, 5]},
            '1': {'districtName': 'Abassa', 'population': -4},
            '3': {'shardId': 77, 'population': 'lots'},
            '4': 'garbage',
        })
        self.assertEqual(districts, [
            {'name': 'Abassa', 'population': 0, 'status': 'open'},
            {'name': 'District 77', 'population': 0, 'status': 'open'},
            {'name': 'Zebra', 'population': 3, 'status': 'busy'},
        ])
        self.assertEqual(game_cluster.parse_districts(None), [])

    def test_big_channels_are_sent_as_i8(self):
        body = game_cluster.build_request('cluster.kickChannel', (game_cluster.avatar_channel(5), 151, 'bye')).decode()
        self.assertIn('<i8>%d</i8>' % ((1 << 32) + 5), body)
        self.assertIn('<int>151</int>', body)
        self.assertIn('<methodName>cluster.kickChannel</methodName>', body)


class GameClusterTests(AsyncTestCase):

    def setUp(self):
        super().setUp()
        self.game = FakeGameServer()
        self.cluster = game_cluster.GameCluster(self.game.url, timeout=2)

    def tearDown(self):
        self.cluster.stop()
        self.game.close()
        super().tearDown()

    @gen_test
    def test_call_decodes_the_json_results(self):
        results = yield self.cluster.call('cluster.ping', 'hello')
        self.assertEqual(results['response'], 'hello')
        self.assertEqual(results['code'], 200)

    @gen_test
    def test_big_channels_reach_the_game(self):
        yield self.cluster.call('cluster.kickChannel', game_cluster.avatar_channel(100000001), 151, 'Bye!')
        self.assertEqual(self.game.calls[-1], ('cluster.kickChannel', 100000001 + (1 << 32), 151, 'Bye!'))

    @gen_test
    def test_game_errors_raise(self):
        with self.assertRaises(game_cluster.GameClusterError) as context:
            yield self.cluster.call('settingsMgr.setSetting')
        self.assertIn('Invalid setting name', str(context.exception))

        with self.assertRaises(game_cluster.GameClusterError):
            yield self.cluster.call('cluster.noSuchMethod')

    @gen_test
    def test_refresh_caches_the_status(self):
        self.assertIsNone(self.cluster.status)
        status = yield self.cluster.refresh()
        self.assertTrue(status['online'])
        self.assertEqual(status['population'], 162)
        self.assertEqual(status['districts'], [
            {'name': 'Abassa', 'population': 12, 'status': 'open'},
            {'name': 'Cortola', 'population': 150, 'status': 'busy'},
        ])
        self.assertLessEqual(abs(status['updated_at'] - time.time()), 2)

    @gen_test
    def test_a_dead_game_server_is_offline(self):
        cluster = game_cluster.GameCluster('http://127.0.0.1:%d/PRPC2' % unused_port(), timeout=1)
        try:
            status = yield cluster.refresh()
        finally:
            cluster.stop()

        self.assertFalse(status['online'])
        self.assertEqual(status['population'], 0)
        self.assertEqual(status['districts'], [])

    @gen_test
    def test_uberdog_without_live_districts_is_offline(self):
        self.game.shards = {}
        status = yield self.cluster.refresh()
        self.assertFalse(status['online'])
        self.assertEqual(status['population'], 0)

    @gen_test
    def test_district_query_failure_does_not_report_online(self):
        self.game.server.register_function(lambda: result(code=503), 'districtTracker.getShards')
        status = yield self.cluster.refresh()
        self.assertFalse(status['online'])
        self.assertEqual(status['districts'], [])

    @gen_test
    def test_status_updates_population_and_district_disconnects(self):
        yield self.cluster.refresh()
        self.game.shards['401000000']['population'] = 20
        del self.game.shards['402000000']
        status = yield self.cluster.refresh()
        self.assertEqual(status['population'], 20)
        self.assertEqual(len(status['districts']), 1)

    @gen_test(timeout=10)
    def test_a_stuck_game_server_times_out_without_blocking_the_loop(self):
        # accepts connections but never answers, like a wedged UberDOG:
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(5)
        cluster = game_cluster.GameCluster('http://127.0.0.1:%d/PRPC2' % listener.getsockname()[1], timeout=0.5)
        try:
            ticks = []

            def tick():
                ticks.append(time.time())

            from tornado.ioloop import PeriodicCallback
            ticker = PeriodicCallback(tick, 50)
            ticker.start()
            started = time.time()
            status = yield cluster.refresh()
            ticker.stop()
        finally:
            cluster.stop()
            listener.close()

        self.assertFalse(status['online'])
        self.assertLess(time.time() - started, 3)
        # the IOLoop kept running while the call waited:
        self.assertGreaterEqual(len(ticks), 3)

    @gen_test
    def test_no_rpc_url_is_disabled(self):
        cluster = game_cluster.GameCluster('')
        self.assertFalse(cluster.enabled)
        with self.assertRaises(game_cluster.GameClusterError):
            yield cluster.call('cluster.ping', 'x')
        cluster.start()
        self.assertIsNone(cluster._poller)
        cluster.stop()


class ApplicationGameClusterTests(WebsiteTestCase):

    def setUp(self):
        self.game = FakeGameServer()
        self.config_overrides = {'game': {'rpc_url': self.game.url, 'rpc_timeout': 2}}
        super().setUp()

    def tearDown(self):
        if self._app.game_cluster is not None:
            self._app.game_cluster.stop()
        super().tearDown()
        self.game.close()

    def test_the_first_request_starts_polling(self):
        self.assertIsNone(self._app.game_cluster)
        self.assertIsNone(game_cluster.get_cached_status(self._app))
        self.get('/')
        self.assertIsNotNone(self._app.game_cluster)
        self.assertIsNotNone(self._app.game_cluster._poller)

        self.io_loop.run_sync(self._app.game_cluster.refresh)
        status = game_cluster.get_cached_status(self._app)
        self.assertTrue(status['online'])
        self.assertEqual(status['population'], 162)
        self.assertIn(('cluster.ping', 'pong'), self.game.calls)

        # pages get a copy they can't spoil the cache with:
        status['districts'][0]['name'] = 'Changed'
        self.assertEqual(game_cluster.get_cached_status(self._app)['districts'][0]['name'], 'Abassa')

    def test_hooks_only_run_once(self):
        self.get('/')
        cluster = self._app.game_cluster
        self.get('/status')
        self.assertIs(self._app.game_cluster, cluster)

    def test_stale_cached_status_is_unavailable(self):
        self.get('/')
        self.io_loop.run_sync(self._app.game_cluster.refresh)
        now = self._app.game_cluster.status['updated_at']
        with patch('pirates.game_cluster.time.time', return_value=now + 100):
            self.assertIsNone(game_cluster.get_cached_status(self._app))
