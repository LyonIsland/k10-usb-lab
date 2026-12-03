import contextlib
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import select
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import k10


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'x' * k10.FRAME_BYTES
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(os.name == 'posix', 'POSIX pseudo-terminal')
class CameraCheck(unittest.TestCase):
    def sample(self, report, seconds):
        import pty
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        network = threading.Thread(target=server.serve_forever, daemon=True)
        network.start()
        conn = http.client.HTTPConnection
        master, slave = pty.openpty()
        stop = threading.Event()

        def board():
            buf = b''
            while not stop.is_set():
                if select.select([master], [], [], 0.1)[0]:
                    buf += os.read(master, 2048)
                    while b'\n' in buf:
                        line, _, buf = buf.partition(b'\n')
                        req = json.loads(line)
                        message = {'id': req['id'], 'ok': True, 'result': {'camera_boot_report': report}}
                        packet = ('@K10 ' + json.dumps(message) + '\r\n').encode()
                        os.write(master, packet[:12])
                        os.write(master, packet[12:])

        serial_thread = threading.Thread(target=board, daemon=True)
        serial_thread.start()
        try:
            with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()), patch(
                    'k10.http.client.HTTPConnection', side_effect=lambda host, port, timeout: conn(
                        host, server.server_port, timeout=timeout)):
                args = SimpleNamespace(command='check', port=os.ttyname(slave), seconds=seconds, host=None)
                result = k10.collect(args, Path(d))
                self.assertIn('@K10', (Path(d) / 'serial.log').read_text())
                return result
        finally:
            stop.set()
            serial_thread.join(1)
            os.close(master)
            os.close(slave)
            server.shutdown()
            server.server_close()

    def test_current_frames_over_usb_and_http(self):
        result = self.sample(dict(boot='camera_first', fresh_frame=True, lan='127.0.0.1'), 10)
        self.assertTrue(result['pass'])
        self.assertEqual([f['bytes'] for f in result['frames']], [38400] * 3)

    def test_historical_frame_does_not_pass(self):
        result = self.sample(dict(boot='wifi_first', fresh_frame=False, stage='before_wifi_frame_ok', size=38400), 1)
        self.assertFalse(result['pass'])
        self.assertEqual(result['frames'], [])


class Transfer(unittest.TestCase):
    def test_device_side_install_and_rollback(self):
        # Exercise the exact generated on-device hash/rename code with a mock filesystem.
        import sys
        import types
        with tempfile.TemporaryDirectory() as d, patch.dict(sys.modules, {'machine': types.SimpleNamespace(
                unique_id=lambda: bytes.fromhex('1234abcd'))}):
            base = Path(d)
            board = base / 'board'
            board.mkdir()
            old = b'print("old")\n'
            (board / 'main.py').write_bytes(old)
            edited = base / 'main.py'
            edited.write_text('print("new")\n')

            def remote(port, *args, capture=False):
                if args[0] == 'eval':
                    return 'K10ID-1234abcd'
                src, dst = args[2:4]
                if str(src).startswith(':'):
                    dst.write_bytes((board / src[1:]).read_bytes())
                    return
                (board / dst[1:]).write_bytes(src.read_bytes())
                cwd = os.getcwd()
                try:
                    os.chdir(board)
                    # MicroPython replaces an existing destination on rename;
                    # Windows CPython os.rename does not. Emulate the board.
                    with patch('os.rename', os.replace):
                        exec(args[6], {})
                finally:
                    os.chdir(cwd)

            with patch('k10.mp', side_effect=remote), contextlib.redirect_stdout(io.StringIO()):
                for name in ['saved', 'rollback']:
                    (base / name).mkdir()
                k10.replace_file('mock', 'main.py', edited, base/'saved')
                self.assertEqual((board/'main.py').read_bytes(), edited.read_bytes())
                meta = json.loads((base/'saved/snapshot.json').read_text())
                self.assertEqual(meta['sha256']['main.py'], hashlib.sha256(old).hexdigest())
                k10.replace_file('mock', 'main.py', base/'saved/main.py', base/'rollback', meta['device'])
                self.assertEqual((board/'main.py').read_bytes(), old)
