import base64
import hashlib
import hmac
import http.client
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import ota_client
import validate_wifi_transport

SOURCE = Path(__file__).resolve().parents[1] / 'device/ota_runtime.py'
GOOD = b"def start(board):\n board.started = True\ndef status():\n return {'test': True}\n"


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.temp.name)
        sys.path.insert(0, self.temp.name)
        self.now = 0
        self.patches = [patch.dict(sys.modules, {'machine': SimpleNamespace(reset_cause=lambda: 0, WDT_RESET=3, reset=lambda: None)}),
                        patch('sys.dont_write_bytecode', True),
                        patch('os.statvfs', lambda p: (4096, 4096, 256, 200, 200), create=True),
                        patch('os.sync', lambda: None, create=True), patch('os.rename', os.replace),
                        patch('time.ticks_ms', lambda: self.now, create=True), patch('time.ticks_us', lambda: self.now * 1000, create=True),
                        patch('time.ticks_diff', lambda a, b: a - b, create=True), patch('time.ticks_add', lambda a, b: a + b, create=True)]
        for p in self.patches:
            p.start()
        spec = importlib.util.spec_from_file_location('ota_device_under_test', SOURCE)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        Path('dev.key').write_text('ab' * 32)
        for name in self.mod.CORE:
            Path(name).write_text('# resident\n')
        self.responses = []
        web = SimpleNamespace(route=lambda c: None, clients=[], json_response=lambda c, status, value: self.responses.append((status, value)))
        self.board = SimpleNamespace(_camera_web=web)
        self.runtime = self.mod.Runtime(self.board)

    def tearDown(self):
        for name in list(sys.modules):
            if name == 'user_apps' or name.startswith('user_apps.'):
                del sys.modules[name]
        sys.path.remove(self.temp.name)
        os.chdir(self.cwd)
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def manifest(self, version='v1', code=GOOD, name='app.py'):
        return {'format': 1, 'version': version, 'entry': 'app.py',
                'files': [{'name': name, 'size': len(code), 'sha256': hashlib.sha256(code).hexdigest()}]}

    def upload(self, version='v1', code=GOOD):
        manifest = self.manifest(version, code)
        upload = self.runtime.begin(manifest)
        for offset in range(0, len(code), 512):
            self.runtime.chunk({'upload_id': upload['upload_id'], 'name': 'app.py', 'offset': offset,
                                'data': base64.b64encode(code[offset:offset+512]).decode()})
        self.runtime.commit({'upload_id': upload['upload_id']})

    def activate(self, version='v1'):
        self.upload(version)
        self.runtime = self.mod.Runtime(self.board)
        self.now += 4000
        for _ in range(11):
            self.runtime.tick()
        self.runtime.dispatch(b'/dev/ota/confirm', {'version': version})

    def test_rejects_resident_files_and_path_traversal(self):
        for name in ('main.py', '../main.py', '/app.py', 'x/app.py', 'ota_runtime.py', '__init__.py', 'a\\app.py'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.runtime.begin(self.manifest(name=name))
        self.assertEqual(Path('main.py').read_text(), '# resident\n')

    def test_hmac_compatibility_and_replay_rejection(self):
        nonce, path, body = b'1234', b'/dev/ota/begin', b'{}'
        message = nonce + b'\n' + path + b'\n' + hashlib.sha256(body).hexdigest().encode()
        expected = hmac.new(bytes.fromhex('ab'*32), message, hashlib.sha256).hexdigest().encode()
        self.assertEqual(self.mod.mac(bytes.fromhex('ab'*32), message), expected)
        self.runtime.nonces[nonce] = self.now
        headers = {b'x-dev-nonce': nonce, b'x-dev-signature': expected}
        self.assertTrue(self.runtime.authenticate(path, headers, body))
        self.assertFalse(self.runtime.authenticate(path, headers, body))

    def test_corrupt_upload_does_not_activate(self):
        upload = self.runtime.begin(self.manifest())
        self.runtime.chunk({'upload_id': upload['upload_id'], 'name': 'app.py', 'offset': 0,
                            'data': base64.b64encode(b'x' * len(GOOD)).decode()})
        with self.assertRaises(ValueError):
            self.runtime.commit({'upload_id': upload['upload_id']})
        self.assertIsNone(self.runtime.state['active'])

    def test_development_restart_waits_for_reply_and_calls_mode_hook(self):
        calls = []
        self.board.restart_development = lambda: calls.append('development')
        self.runtime.dispatch(b'/dev/ota/restart', {})
        self.now += 1200
        self.runtime.web.clients.append({'parts': [b'in flight']})
        self.runtime.tick()
        self.assertEqual(calls, [])
        self.runtime.web.clients.clear()
        self.runtime.tick()
        self.assertEqual(calls, ['development'])

    def test_application_can_use_a_bounded_longer_tick_budget(self):
        self.upload('camera', GOOD + b'tick_budget_ms = 1200\n')
        runtime = self.mod.Runtime(self.board)
        self.assertEqual(runtime.tick_budget_ms, 1200)
        self.assertEqual(runtime.status()['tick_budget_ms'], 1200)

    def test_unbounded_tick_budget_rolls_back(self):
        self.upload('slow', GOOD + b'tick_budget_ms = 30000\n')
        runtime = self.mod.Runtime(self.board)
        self.assertIsNone(runtime.state['active'])
        self.assertIn('200 to 1500', runtime.state['last_error'])

    def test_duplicate_chunk_is_idempotent_and_conflicts_fail(self):
        upload = self.runtime.begin(self.manifest())
        payload = {'upload_id': upload['upload_id'], 'name': 'app.py', 'offset': 0, 'data': base64.b64encode(GOOD).decode()}
        self.assertEqual(self.runtime.chunk(payload), self.runtime.chunk(payload))
        payload['data'] = base64.b64encode(b'x' * len(GOOD)).decode()
        with self.assertRaises(ValueError):
            self.runtime.chunk(payload)

    def test_begin_resumes_partial_upload_without_erasing_bytes(self):
        manifest = self.manifest()
        first = self.runtime.begin(manifest)
        self.runtime.chunk({'upload_id': first['upload_id'], 'name': 'app.py', 'offset': 0,
                            'data': base64.b64encode(GOOD[:20]).decode()})
        resumed = self.runtime.begin(manifest)
        self.assertEqual(resumed['upload_id'], first['upload_id'])
        self.assertEqual(resumed['offsets']['app.py'], 20)
        self.assertEqual(Path('user_apps/a/app.py').read_bytes(), GOOD[:20])
        with self.assertRaises(ValueError):
            self.runtime.begin(self.manifest('different-version'))

    def test_trial_confirmation_timeout_restores_previous(self):
        self.activate('v1')
        self.upload('v2')
        self.runtime = self.mod.Runtime(self.board)
        self.now += 60001
        self.runtime.tick()
        self.assertEqual(self.runtime.state['active'], 'a')
        self.assertIn('not confirmed', self.runtime.state['last_error'])
        self.assertIsNotNone(self.runtime.reset_at)

    def test_watchdog_reset_restores_previous(self):
        self.activate('v1')
        self.upload('v2')
        self.runtime = self.mod.Runtime(self.board)
        self.now += 4000
        for _ in range(11):
            self.runtime.tick()
        self.runtime.dispatch(b'/dev/ota/confirm', {'version': 'v2'})
        with patch.object(self.mod.machine, 'reset_cause', return_value=3):
            self.runtime = self.mod.Runtime(self.board)
        self.assertEqual(self.runtime.running_version, 'v1')
        self.assertIn('watchdog', self.runtime.state['last_error'])

    def test_failed_initialization_keeps_existing_http_route(self):
        original = self.board._camera_web.route
        Path('dev.key').write_text('invalid')
        with self.assertRaises(ValueError):
            self.mod.Runtime(self.board)
        self.assertEqual(self.board._camera_web.route, original)

    def test_unconfirmed_boot_recovers_previous_slot(self):
        self.activate('v1')
        self.upload('v2')
        self.runtime = self.mod.Runtime(self.board)
        self.assertTrue(self.runtime.state['pending'])
        self.runtime = self.mod.Runtime(self.board)
        self.assertEqual(self.runtime.running_version, 'v1')
        self.assertFalse(self.runtime.state['pending'])

    def test_physical_a_keeps_confirmed_slot_without_running_it(self):
        self.activate('v1')
        self.board.started = False
        runtime = self.mod.Runtime(self.board, launch_app=False)
        self.assertIsNone(runtime.running_version)
        self.assertEqual(runtime.status()['active_version'], 'v1')
        self.assertFalse(self.board.started)
        self.assertEqual(self.board._camera_web.route, runtime.route)

    def test_b_runs_confirmed_slot_without_key_or_ota_route(self):
        self.activate('v1')
        self.upload('trial')
        persisted = Path(self.mod.STATE).read_bytes()
        Path(self.mod.KEY).unlink()
        self.board.started = False
        original_route = lambda _request: None
        self.board._camera_web.route = original_route
        runtime = self.mod.Runtime(self.board, development=False)
        self.assertEqual(runtime.running_version, 'v1')
        self.assertTrue(self.board.started)
        self.assertFalse(runtime.state['pending'])
        self.assertIs(self.board._camera_web.route, original_route)
        self.assertEqual(Path(self.mod.STATE).read_bytes(), persisted)
        runtime.fallback('App failed in Run')
        self.assertIsNone(runtime.running_version)
        self.assertEqual(Path(self.mod.STATE).read_bytes(), persisted)

    def test_b_without_confirmed_version_does_not_run_trial(self):
        self.upload('trial')
        runtime = self.mod.Runtime(self.board, development=False)
        self.assertIsNone(runtime.running_version)
        self.assertFalse(runtime.needs_wifi())

    def test_bad_start_rolls_back_without_modifying_resident(self):
        self.activate('v1')
        before = dict(self.runtime.core_hashes)
        self.upload('bad', b"def start(board):\n raise RuntimeError('intentional test failure')\n")
        self.runtime = self.mod.Runtime(self.board)
        self.assertEqual(self.runtime.state['active'], 'a')
        self.assertIn('intentional test failure', self.runtime.state['last_error'])
        self.assertEqual(self.runtime.core_hashes, before)

    def test_upload_interruption_preserves_active_application(self):
        self.activate('v1')
        self.runtime.begin(self.manifest('v2'))
        self.runtime = self.mod.Runtime(self.board)
        self.assertEqual(self.runtime.running_version, 'v1')

    def test_confirmation_requires_executed_healthy_application(self):
        self.upload()
        self.runtime = self.mod.Runtime(self.board)
        with self.assertRaises(ValueError):
            self.runtime.dispatch(b'/dev/ota/confirm', {'version': 'v1'})
        self.now += 4000
        for _ in range(11):
            self.runtime.tick()
        self.runtime.dispatch(b'/dev/ota/confirm', {'version': 'v1'})
        self.assertFalse(self.runtime.state['pending'])

    def test_http_requires_authorization(self):
        client = {'parsed': (b'POST', b'/dev/ota/abort', {}, b'{}')}
        self.runtime.route(client)
        self.assertEqual(self.responses[-1][0], '403 Forbidden')

    def test_core_status_reads_actual_files_instead_of_cached_hashes(self):
        before = self.runtime.status()['core_sha256']
        Path('main.py').write_text('# changed by test\n')
        after = self.runtime.status()
        self.assertNotEqual(after['core_sha256'], before)
        self.assertFalse(after['core_integrity'])

    def test_invalid_syntax_never_changes_active_slot(self):
        bad = b'def start(:\n'
        upload = self.runtime.begin(self.manifest('syntax-error', bad))
        self.runtime.chunk({'upload_id': upload['upload_id'], 'name': 'app.py', 'offset': 0, 'data': base64.b64encode(bad).decode()})
        with self.assertRaises(SyntaxError):
            self.runtime.commit({'upload_id': upload['upload_id']})
        self.assertIsNone(self.runtime.state['active'])

    def test_expired_or_modified_request_rejected(self):
        nonce, path, body = b'1234', b'/dev/ota/abort', b'{}'
        signature = self.mod.mac(self.runtime.key, nonce+b'\n'+path+b'\n'+self.mod.digest(body).encode())
        headers = {b'x-dev-nonce': nonce, b'x-dev-signature': signature}
        self.runtime.nonces[nonce] = self.now
        self.assertFalse(self.runtime.authenticate(path, headers, b'{"tampered":true}'))
        self.now = 31000
        self.assertFalse(self.runtime.authenticate(path, headers, body))

    def test_host_upload_through_real_loopback_http_and_rollback(self):
        # Device hardware and clocks are simulated; HTTP and the host uploader are real.
        model = self
        lock = threading.RLock()
        stop = threading.Event()
        faults = {}
        injected = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def handle_request(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                headers = {k.lower().encode(): v.encode() for k, v in self.headers.items()}
                with lock:
                    fault = faults.pop(self.path, None)
                    if fault:
                        injected.append((self.path, fault))
                    if fault == 'before':
                        self.close_connection = True
                        return
                    model.runtime.route({'parsed': (self.command.encode(), self.path.encode(), headers, body)})
                    status, value = model.responses[-1]
                    if fault == 'after':
                        self.close_connection = True
                        return
                data = json.dumps(value).encode()
                self.send_response(int(status.split()[0]))
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data[:4] if fault == 'truncated' else data)
            do_GET = handle_request
            do_POST = handle_request
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        network = threading.Thread(target=server.serve_forever, daemon=True)
        def tick():
            while not stop.wait(.02):
                with lock:
                    self.now += 100
                    if self.runtime.reset_at is not None and self.now >= self.runtime.reset_at:
                        for name in list(sys.modules):
                            if name == 'user_apps' or name.startswith('user_apps.'):
                                del sys.modules[name]
                        self.runtime = self.mod.Runtime(self.board)
                    else:
                        self.runtime.tick()
        clock = threading.Thread(target=tick, daemon=True)
        network.start()
        clock.start()
        connection = http.client.HTTPConnection
        sandbox = Path(self.temp.name)
        (sandbox / 'device').mkdir()
        (sandbox / 'device/ota_runtime.py').write_bytes(SOURCE.read_bytes())
        app = sandbox / 'example'
        app.mkdir()
        (app / 'app.py').write_bytes(GOOD)
        try:
            with patch('ota_client.ROOT', sandbox), patch('ota_client.http.client.HTTPConnection',
                    side_effect=lambda host, port, timeout: connection('127.0.0.1', server.server_port, timeout=timeout)):
                client = ota_client.Client('192.168.0.106', sandbox / 'dev.key')
                package = ota_client.build_package(app, 'http-v1')
                partial = client.post('begin', package['manifest'])
                client.post('chunk', {'upload_id': partial['upload_id'], 'name': 'app.py',
                                     'offset': 0, 'data': base64.b64encode(GOOD[:20]).decode()})
                faults.update({'/dev/ota/begin': 'before', '/dev/ota/chunk': 'after',
                               '/dev/ota/commit': 'after', '/dev/ota/confirm': 'truncated'})
                first = client.deploy(package, progress=lambda _: None)
                self.assertTrue(first['resident_unchanged'])
                self.assertEqual(len(injected), 4)
                self.assertTrue(any(e.get('link_error') == 'IncompleteRead' for e in first['events']))
                self.assertEqual(sum(e['path'] == '/dev/ota/commit' for e in first['events']), 1)
                (app / 'app.py').write_bytes(GOOD.replace(b'True}', b'"new behavior"}'))
                faults['/dev/ota/commit'] = 'before'
                second = client.deploy(ota_client.build_package(app, 'http-v2'), progress=lambda _: None)
                self.assertEqual(second['after']['application']['test'], 'new behavior')
                self.assertIn(('/dev/ota/commit', 'before'), injected)
                restored = client.rollback()
                self.assertEqual(restored['after']['running_version'], 'http-v1')
                self.assertTrue(restored['resident_unchanged'])
                with patch('validate_wifi_transport.ROOT', sandbox), patch('validate_wifi_transport.Client',
                        side_effect=lambda host: ota_client.Client(host, sandbox / 'dev.key')):
                    evidence = validate_wifi_transport.run('192.168.0.106')
                report = json.loads((evidence / 'summary.json').read_text())
                self.assertTrue(report['passed'])
                self.assertEqual(report['cases']['rollback']['version'], 'http-v1')
                self.assertIn('Unknown upload', report['cases']['partial_reboot']['stale_session_rejected'])
        finally:
            stop.set()
            clock.join(2)
            server.shutdown()
            server.server_close()
            network.join(2)


class PackageTests(unittest.TestCase):
    def test_build_and_detect_modified_package(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'app.py').write_bytes(GOOD)
            package = ota_client.build_package(directory, 'test-v1')
            ota_client.validate_package(package)
            package['contents']['app.py'] = base64.b64encode(b'bad').decode()
            with self.assertRaises(ValueError):
                ota_client.validate_package(package)

    def test_file_and_total_package_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            block = b'#' + b' ' * 32766 + b'\n'
            (root / 'app.py').write_bytes(block)
            (root / 'payload.py').write_bytes(block)
            package = ota_client.build_package(root, 'package-ceiling')
            self.assertEqual(sum(item['size'] for item in package['manifest']['files']), 65536)
            (root / 'extra.py').write_text('#\n')
            with self.assertRaisesRegex(ValueError, '64 KiB'):
                ota_client.build_package(root, 'over-total')
            (root / 'extra.py').unlink()
            (root / 'app.py').write_bytes(block + b'\n')
            with self.assertRaisesRegex(ValueError, '32 KiB'):
                ota_client.build_package(root, 'over-file')
