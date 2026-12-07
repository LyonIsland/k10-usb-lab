import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import console_server
import lab_experiments
import ota_client


class FragmentedSerial:
    def __init__(self):
        self.buffer = b''
        self.closed = False

    @property
    def in_waiting(self):
        return min(7, len(self.buffer))

    def write(self, data):
        request = json.loads(data)
        old = {'id': 'stale-request', 'ok': True, 'result': {'wrong': True}}
        current = {'id': request['id'], 'ok': True, 'result': {'lab_version': 1}}
        self.buffer = ('boot log\n@K10 ' + json.dumps(old) + '\n@K10 {"truncated":@K10 ' + json.dumps(current) + '\n').encode()

    def read(self, count):
        result, self.buffer = self.buffer[:count], self.buffer[count:]
        return result

    def close(self):
        self.closed = True


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patch = patch('console_server.k10.LOCAL', Path(self.temp.name))
        self.patch.start()
        self.console = console_server.Console('mock', paused=True)

    def tearDown(self):
        self.console.close_port()
        self.console.logfile.close()
        self.console.samples.close()
        self.patch.stop()
        self.temp.cleanup()

    def test_fragmented_rpc_ignores_stale_reply(self):
        serial = FragmentedSerial()
        with patch('console_server.k10.open_port', return_value=serial):
            data, latency, count = self.console.rpc('lab_status')
        self.assertEqual(data, {'lab_version': 1})
        self.assertGreater(count, 0)
        self.assertGreaterEqual(latency, 0)
        self.assertIsNone(self.console.state()['latest'])
        self.assertIsNone(self.console.state()['age_seconds'])

    def test_pause_releases_port_and_serializes_actions(self):
        serial = FragmentedSerial()
        self.console.serial = serial
        self.console.submit('pause')
        with self.assertRaises(RuntimeError):
            self.console.submit('restart')
        self.console.execute(self.console.commands.get_nowait())
        self.assertTrue(serial.closed)
        self.assertTrue(self.console.paused)
        self.assertIsNone(self.console.busy)

    def test_two_sessions_in_same_second_keep_separate_evidence(self):
        other = console_server.Console('mock', paused=True)
        try:
            self.assertNotEqual(other.folder, self.console.folder)
        finally:
            other.logfile.close()
            other.samples.close()

    def test_http_control_and_file_boundaries(self):
        hosts = set()
        server = ThreadingHTTPServer(('127.0.0.1', 0), console_server.handler(self.console, hosts))
        host = '127.0.0.1:%d' % server.server_port
        hosts.add(host)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        def call(method, path, headers=None):
            conn.request(method, path, body='{"action":"resume"}' if method == 'POST' else None, headers=headers or {})
            response = conn.getresponse()
            response.read()
            return response.status
        try:
            self.assertEqual(call('GET', '/api/state'), 200)
            self.assertEqual(call('GET', '/.local/setup-report.json'), 404)
            self.assertEqual(call('GET', '/', {'Host': 'attacker.example'}), 403)
            self.assertEqual(call('POST', '/api/action'), 403)
            headers = {'Origin': 'http://' + host, 'X-K10-Token': self.console.token}
            self.assertEqual(call('POST', '/api/action', headers), 202)
            self.assertEqual(call('POST', '/api/action', headers), 409)
        finally:
            conn.close()
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_missing_trial_data_is_not_board_failure_evidence(self):
        result = lab_experiments.finish({'id': 'missing', 'events': []}, Path(self.temp.name))
        self.assertEqual(result['outcome'], 'harness_error')
        self.assertFalse(result['passed'])

    def test_ota_job_releases_usb_and_uses_wifi_client(self):
        package = ota_client.build_package(ota_client.ROOT / 'apps/blue', 'test-blue')
        self.console.serial = serial = FragmentedSerial()
        self.console.latest = {'network': {'lan': '192.168.0.106'}}
        with patch('console_server.ota_client.Client') as client:
            def uploaded(value, progress):
                self.assertTrue(serial.closed)
                self.assertEqual(value, package)
                return {'after': {'running_version': 'test-blue', 'healthy': True}, 'resident_unchanged': True}
            client.return_value.deploy.side_effect = uploaded
            self.console.submit('ota_update', package)
            self.console.execute(self.console.commands.get_nowait())
            client.assert_called_once_with('192.168.0.106')
        self.assertTrue(self.console.jobs[-1]['ok'])
        self.assertIsNone(self.console.busy)

    def test_invalid_ota_package_never_enters_queue(self):
        with self.assertRaises(ValueError):
            self.console.submit('ota_update', {'manifest': {}, 'contents': {}})
        self.assertTrue(self.console.commands.empty())
        self.assertIsNone(self.console.busy)
