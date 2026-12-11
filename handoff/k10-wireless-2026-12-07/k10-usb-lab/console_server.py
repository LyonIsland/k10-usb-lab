"""Local/LAN K10 console. One worker owns the USB port and all board jobs."""
import argparse
from collections import deque
from datetime import datetime, timezone
import http.client
import ipaddress
import json
from pathlib import Path
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import k10
import ota_client


def local_addresses():
    addresses = {'127.0.0.1', 'localhost'}
    try:
        addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('192.0.2.1', 80))
            addresses.add(sock.getsockname()[0])
    except OSError:
        pass
    return addresses


class Console:
    def __init__(self, port, paused=False):
        self.port = port
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.commands = queue.Queue(maxsize=1)
        self.paused = paused
        self.busy = None
        self.error = None
        self.latest = None
        self.last_seen = 0
        self.history = deque(maxlen=900)
        self.logs = deque(maxlen=140)
        self.jobs = deque(maxlen=30)
        self.token = secrets.token_urlsafe(24)
        self.serial = None
        self.pending = bytearray()
        self.frame = {'state': 'not_checked'}
        self.ota_package = None
        self.ota_cached = None
        self.ota_checked = 0
        self.folder = k10.LOCAL / ('console-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(4))
        self.folder.mkdir(parents=True)
        self.logfile = (self.folder / 'serial.log').open('a', encoding='utf8', buffering=1)
        self.samples = (self.folder / 'metrics.jsonl').open('a', encoding='utf8', buffering=1)
        self.worker = threading.Thread(target=self.run, daemon=True)

    def log(self, message):
        row = {'time': time.time(), 'text': str(message)[:6000]}
        with self.lock:
            self.logs.append(row)
        self.logfile.write(json.dumps(row, ensure_ascii=False) + '\n')

    def close_port(self):
        if self.serial:
            self.serial.close()
            self.serial = None
        self.pending.clear()

    def rpc(self, method, timeout=20, params=None):
        if self.serial is None:
            self.serial = k10.open_port(self.port)
        request_id = secrets.token_hex(6)
        packet = json.dumps({'id': request_id, 'method': method, 'params': params or {}}).encode() + b'\n'
        start = time.monotonic()
        self.serial.write(packet)
        received = 0
        while time.monotonic() - start < timeout:
            chunk = self.serial.read(max(1, min(self.serial.in_waiting, 8192)))
            received += len(chunk)
            self.pending.extend(chunk)
            while b'\n' in self.pending:
                line, _, self.pending = self.pending.partition(b'\n')
                line = line.decode('utf8', 'replace').rstrip('\r')
                if '@K10 ' in line:
                    try:
                        # A USB reset can leave an incomplete previous packet.
                        msg = json.loads(line.rsplit('@K10 ', 1)[1])
                    except ValueError:
                        self.log(line)
                        continue
                    if msg.get('id') == request_id:
                        if not msg.get('ok'):
                            raise RuntimeError(msg.get('error', 'RPC failed'))
                        return msg['result'], round((time.monotonic() - start) * 1000, 2), received
                self.log(line)
            if len(self.pending) > 65536:
                self.log(self.pending.decode('utf8', 'replace'))
                self.pending.clear()
        raise TimeoutError('USB telemetry timed out; last values are stale')

    def ota_host(self):
        if self.latest and self.latest.get('network', {}).get('lan'):
            return self.latest['network']['lan']
        config = k10.LOCAL / 'ota-device.json'
        if config.exists():
            return json.loads(config.read_text(encoding='utf8'))['host']
        raise RuntimeError('No board Wi-Fi address recorded yet')

    def ota_state(self):
        # Wi-Fi status remains available when USB sampling is paused.
        if time.monotonic() - self.ota_checked > 3:
            self.ota_checked = time.monotonic()
            try:
                self.ota_cached = {'available': True, 'host': self.ota_host(),
                                   'device': ota_client.Client(self.ota_host()).status()}
            except Exception as exc:
                self.ota_cached = {'available': False, 'error': str(exc)}
        result = dict(self.ota_cached or {'available': False})
        pending = k10.LOCAL / 'ota-pending.json'
        if pending.exists():
            try:
                result['automation'] = json.loads(pending.read_text(encoding='utf8'))
            except (OSError, ValueError):
                pass
        return result

    def submit(self, action, package=None):
        allowed = {'pause', 'resume', 'gc', 'sensors', 'benchmark', 'restart', 'snapshot', 'experiments',
                   'ota_update', 'ota_rollback', 'display_1s', 'display_2s', 'display_off'}
        if action not in allowed:
            raise ValueError('Unsupported action')
        with self.lock:
            if self.busy:
                raise RuntimeError('Another board operation is running')
            if action == 'ota_update':
                ota_client.validate_package(package)
                self.ota_package = package
            self.busy = action
            self.commands.put_nowait(action)

    def execute(self, action):
        row = {'action': action, 'started': time.time()}
        try:
            if action in ('ota_update', 'ota_rollback'):
                self.close_port()
                client = ota_client.Client(self.ota_host())
                if action == 'ota_update':
                    result = client.deploy(self.ota_package, progress=self.log)
                else:
                    result = client.rollback()
                row['result'] = {'transport': 'Wi-Fi HTTP', 'version': result['after']['running_version'],
                                 'healthy': result['after']['healthy'], 'resident_unchanged': result['resident_unchanged']}
                self.ota_package = None
                self.ota_checked = 0
            elif action in ('pause', 'resume'):
                self.close_port()
                self.paused = action == 'pause'
                row['result'] = {'paused': self.paused}
            elif action in ('gc', 'sensors', 'benchmark'):
                method = {'gc': 'lab_gc', 'sensors': 'sensors', 'benchmark': 'lab_benchmark'}[action]
                row['result'], row['latency_ms'], _ = self.rpc(method)
            elif action in ('display_1s', 'display_2s', 'display_off'):
                row['result'], row['latency_ms'], _ = self.rpc('lab_display', params={
                    'enabled': action != 'display_off', 'interval_ms': 1000 if action == 'display_1s' else 2000})
            elif action == 'restart':
                row['result'], row['latency_ms'], _ = self.rpc('lab_restart')
                self.close_port()
            else:
                self.close_port()
                if action == 'experiments':
                    args = ['lab_experiments.py', '--port', self.port, '--repeat', '2']
                    timeout = 1000
                else:
                    args = ['k10.py', action, '--port', self.port]
                    timeout = 125
                with (self.folder / ('job-%d.log' % time.time_ns())).open('w', encoding='utf8') as log:
                    completed = subprocess.run([sys.executable, '-X', 'utf8', *args], cwd=k10.ROOT,
                                               stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
                if completed.returncode:
                    raise RuntimeError('Job exited %s; see local job log' % completed.returncode)
                if action == 'snapshot':
                    # Also retain the telemetry helper; k10.py snapshots its six application files.
                    k10.mp(self.port, 'fs', 'cp', ':lab_support.py', self.folder / ('support-%d.py' % time.time()))
                    k10.mp(self.port, 'reset')
                row['result'] = {'completed': True}
            row['ok'] = True
        except Exception as exc:
            row.update(ok=False, error=str(exc))
            self.close_port()
            self.log('Operation failed: ' + str(exc))
        finally:
            row['finished'] = time.time()
            with self.lock:
                self.jobs.append(row)
                self.busy = None
            with (self.folder / 'jobs.jsonl').open('a', encoding='utf8') as out:
                out.write(json.dumps(row, ensure_ascii=False) + '\n')

    def run(self):
        next_sample, next_frame = 0, 0
        while not self.stop.is_set():
            try:
                action = self.commands.get_nowait()
            except queue.Empty:
                action = None
            if action:
                self.execute(action)
                next_sample = 0
            if not self.paused and time.monotonic() >= next_sample:
                try:
                    data, latency, received = self.rpc('lab_status')
                    if not data.get('lab_version'):
                        raise RuntimeError('Install lab telemetry first')
                    sensor_data, sensor_latency, _ = self.rpc('sensors')
                    sample = {'time': time.time(), 'latency_ms': latency, 'rx_bytes': received, **data}
                    sample.update(sensors=sensor_data, sensor_latency_ms=sensor_latency)
                    with self.lock:
                        self.latest = sample
                        self.last_seen = sample['time']
                        self.error = None
                        self.history.append(sample)
                    self.samples.write(json.dumps(sample, ensure_ascii=False) + '\n')
                    if time.monotonic() >= next_frame:
                        next_frame = time.monotonic() + 10
                        address = data.get('network', {}).get('lan')
                        if data.get('camera', {}).get('fresh') and address:
                            try:
                                if not ipaddress.IPv4Address(address).is_private:
                                    raise ValueError('Board address is not local')
                                started = time.monotonic()
                                frame = k10.frame_check(address, timeout=2)
                                self.frame = {'state': 'ok', 'time': time.time(), 'latency_ms': round((time.monotonic()-started)*1000, 2), **frame}
                            except Exception as exc:
                                self.frame = {'state': 'error', 'time': time.time(), 'error': str(exc)}
                        else:
                            self.frame = {'state': 'no_fresh_frame', 'time': time.time()}
                except Exception as exc:
                    self.error = str(exc)
                    self.log(self.error)
                    self.close_port()
                next_sample = time.monotonic() + 2
            self.stop.wait(0.1)
        self.close_port()

    def state(self):
        with self.lock:
            return {'port': self.port, 'paused': self.paused, 'busy': self.busy, 'error': self.error,
                    'age_seconds': time.time() - self.last_seen if self.last_seen else None,
                    'latest': self.latest, 'history': list(self.history), 'logs': list(self.logs),
                    'jobs': list(self.jobs), 'frame': self.frame, 'token': self.token}


def experiment_results():
    results = []
    for path in sorted(k10.LOCAL.glob('experiments-*/summary.json')):
        try:
            rows = json.loads(path.read_text(encoding='utf8'))
            for row in rows:
                row['evidence'] = str(path.parent.relative_to(k10.ROOT))
                if not row.get('events'):
                    row['outcome'] = 'harness_error'
            results.extend(rows)
        except (OSError, ValueError):
            continue
    return results


def handler(console, allowed_hosts, demo=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def host_ok(self):
            return self.headers.get('Host', '') in allowed_hosts

        def reply(self, status, body, content_type='application/json; charset=utf-8'):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode('utf8')
            elif isinstance(body, str):
                body = body.encode('utf8')
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            if not self.host_ok():
                return self.reply(403, {'error': 'Unrecognized host'})
            path = urlsplit(self.path).path
            if demo is not None:
                if path == '/api/demo/usb/stream':
                    return self.relay_usb()
                if path == '/api/demo/video':
                    return self.relay_video(urlsplit(self.path).query == 'quality=detail')
                if path == '/api/demo/mjpeg':
                    return self.relay_video(jpeg=True)
                status, body, mime = demo.get(path)
                return self.reply(status, body, mime)
            if path == '/api/state':
                return self.reply(200, console.state())
            if path == '/api/experiments':
                return self.reply(200, experiment_results())
            if path == '/api/feature-memory':
                try:
                    report = json.loads((k10.LOCAL / 'feature-memory-latest.json').read_text(encoding='utf8'))
                except (OSError, ValueError):
                    report = None
                return self.reply(200, report)
            if path == '/api/ota/status':
                return self.reply(200, console.ota_state())
            assets = {'/': ('index.html', 'text/html; charset=utf-8'),
                      '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                      '/ota.js': ('ota.js', 'text/javascript; charset=utf-8'),
                      '/sensors.js': ('sensors.js', 'text/javascript; charset=utf-8'),
                      '/style.css': ('style.css', 'text/css; charset=utf-8')}
            if path in assets:
                filename, mime = assets[path]
                return self.reply(200, (k10.ROOT / 'console_web' / filename).read_bytes(), mime)
            self.reply(404, {'error': 'Not found'})

        def relay_usb(self):
            from validate_jpeg_stream import MJPEG_CONTENT_TYPE

            session = demo.usb.stream_session()
            if session is None:
                return self.reply(503, {'error': 'USB 视频未启动'})
            self.close_connection = True
            self.connection.settimeout(3)
            try:
                self.send_response(200)
                self.send_header('Content-Type', MJPEG_CONTENT_TYPE)
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Connection', 'close')
                self.end_headers()
                sequence = 0
                while True:
                    item = demo.usb.next_frame(session, sequence)
                    if item is None:
                        break
                    sequence, frame = item
                    self.wfile.write(b'--k10frame\r\nContent-Type: image/jpeg\r\n'
                                     b'Content-Length: %d\r\nX-K10-Frame: %d\r\n\r\n' %
                                     (len(frame), sequence))
                    self.wfile.write(frame)
                    self.wfile.write(b'\r\n')
                self.wfile.write(b'--k10frame--\r\n')
            except OSError:
                pass

        def relay_video(self, detail=False, jpeg=False):
            from apps.sensor_lab.video import PAYLOAD_BYTES
            from validate_jpeg_stream import MJPEG_CONTENT_TYPE
            host = demo.video_host()
            if not host:
                return self.reply(503, {'error': '视频暂不可用'})
            upstream = http.client.HTTPConnection(host, 80, timeout=3)
            try:
                try:
                    headers = {'Connection': 'close'}
                    if detail:
                        headers['X-K10-Video-Format'] = 'rgb332'
                    upstream.request('GET', '/jpeg/stream' if jpeg else '/sensor-lab/video',
                                     headers=headers)
                    response = upstream.getresponse()
                except (OSError, http.client.HTTPException):
                    return self.reply(503, {'error': '等待板端视频连接'})
                content_type = response.getheader('Content-Type')
                expected = (MJPEG_CONTENT_TYPE,) if jpeg else PAYLOAD_BYTES
                if response.status != 200 or content_type not in expected:
                    return self.reply(503, {'error': '板端暂未开始视频直播'})
                self.close_connection = True
                self.connection.settimeout(3)
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Connection', 'close')
                self.end_headers()
                while demo.video_host() == host:
                    data = response.read1(32768)
                    if not data:
                        break
                    self.wfile.write(data)
            except (OSError, http.client.HTTPException):
                pass
            finally:
                upstream.close()

        def do_POST(self):
            origin = self.headers.get('Origin')
            if (not self.host_ok() or origin != 'http://' + self.headers.get('Host', '') or
                    self.headers.get('X-K10-Token') != (demo or console).token):
                return self.reply(403, {'error': 'Same-origin console control required'})
            if demo is not None:
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 512:
                        raise ValueError('请求长度无效')
                    result = demo.submit(self.path, json.loads(self.rfile.read(size)))
                    return self.reply(202, result)
                except (TypeError, ValueError) as exc:
                    return self.reply(400, {'error': str(exc)})
                except RuntimeError as exc:
                    return self.reply(409, {'error': str(exc)})
            if self.path != '/api/action':
                return self.reply(404, {'error': 'Not found'})
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 100000:
                    raise ValueError('Invalid body length')
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or not isinstance(body.get('action'), str):
                    raise ValueError('Expected an action object')
                console.submit(body['action'], body.get('package'))
                self.reply(202, {'accepted': True})
            except (ValueError, KeyError, TypeError) as exc:
                self.reply(400, {'error': str(exc)})
            except (RuntimeError, queue.Full) as exc:
                self.reply(409, {'error': str(exc)})
    return Handler


class ConsoleHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default='COM6')
    parser.add_argument('--http-port', type=int, default=8766)
    parser.add_argument('--bind')
    parser.add_argument('--paused', action='store_true')
    parser.add_argument('--demo', action='store_true', help='Run the local Wi-Fi and USB demo')
    parser.add_argument('--board', help='Initial K10 LAN IPv4 for --demo')
    args = parser.parse_args()
    if args.demo:
        from demo_console import DemoConsole
        if args.bind not in (None, '127.0.0.1'):
            parser.error('--demo binds to 127.0.0.1')
        demo = DemoConsole(args.board)
        hosts = {f'{host}:{args.http_port}' for host in ('127.0.0.1', 'localhost')}
        with ConsoleHTTPServer(('127.0.0.1', args.http_port), handler(None, hosts, demo)) as server:
            print(f'K10 demo: http://127.0.0.1:{args.http_port}/', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                demo.usb.close()
                demo.close()
        return
    console = Console(args.port, args.paused)
    addresses = local_addresses()
    server = ConsoleHTTPServer((args.bind or '0.0.0.0', args.http_port), handler(console, {f'{h}:{args.http_port}' for h in addresses}))
    console.worker.start()
    print('K10 console:', ', '.join(f'http://{h}:{args.http_port}' for h in sorted(addresses)), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        console.stop.set()
        server.server_close()
        console.worker.join(10)


if __name__ == '__main__':
    main()
