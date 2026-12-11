"""Browser demo using only the board's existing Wi-Fi application protocol."""

from datetime import datetime
import http.client
import ipaddress
import json
from pathlib import Path
import secrets
import shutil
from threading import Event, Lock, Thread
import time

from input_audio_receiver import AudioReceiver
from apps.sensor_lab.profiles import STREAM_PROFILES
from ota_client import Client, KEY_FILE, ROOT, build_package
from usb_video import USBVideo
from validate_jpeg_stream import measure as measure_jpeg
from validate_sensor_lab import FRAME_BYTES, http_get, make_package


JSON = 'application/json; charset=utf-8'
PROFILES = {'controls', 'microphone', *STREAM_PROFILES}
JPEG_PRESETS = {
    'motion': ('FRAME_QQVGA', 160, 120, 66),
    'detail': ('FRAME_QVGA', 240, 320, 72),
}
ASSETS = {'/': ('demo.html', 'text/html'), '/demo.css': ('demo.css', 'text/css'),
          '/demo.js': ('demo.js', 'text/javascript')}


def board_address(value):
    if not isinstance(value, str):
        raise ValueError('请输入 K10 屏幕上的局域网 IPv4 地址')
    proposed = value.strip().replace('：', ':')
    proposed = proposed.removeprefix('http://').removeprefix('http//').rstrip('/')
    try:
        address = ipaddress.IPv4Address(proposed)
    except ValueError as exc:
        raise ValueError('请输入 K10 屏幕上的局域网 IPv4 地址') from exc
    if not address.is_private or address.is_unspecified or address.is_loopback:
        raise ValueError('请选择局域网内的 K10 地址')
    return str(address)


def make_jpeg_package(folder, stamp, quality):
    frame_size, width, height, compression = JPEG_PRESETS[quality]
    source = folder / 'source'
    source.mkdir()
    shutil.copyfile(ROOT / 'apps/jpeg_camera/app.py', source / 'app.py')
    (source / 'settings.py').write_text(
        f'FRAME_SIZE = {frame_size!r}\nWIDTH = {width}\nHEIGHT = {height}\n'
        f'QUALITY = {compression}\nSTA_ONLY = False\n', encoding='utf8')
    package = build_package(source, f'jpeg-{quality}-{stamp}')
    (folder / 'package.json').write_text(json.dumps(package), encoding='utf8')
    return package


class DemoConsole:
    def __init__(self, host=None):
        self.token = secrets.token_urlsafe(24)
        self.lock = Lock()
        self.usb = USBVideo()
        self.board_io = Lock()
        self.host = board_address(host) if host else None
        self.ota = None
        self.ota_checked = 0.0
        self.confirmed = None
        self.telemetry_path = '/sensor-lab/state'
        self.job = {'phase': 'idle', 'messages': []}
        self.audio = self.audio_thread = self.audio_stop = None

    def close(self):
        if self.audio_stop:
            self.audio_stop.set()
            self.audio_thread.join(timeout=5)
            self.audio = self.audio_thread = self.audio_stop = None

    def submit(self, route, body):
        if not isinstance(body, dict):
            raise ValueError('请求格式无效')
        with self.lock:
            if route == '/api/demo/usb/stop':
                self.usb.halt()
                return {'accepted': True}
            if self.job['phase'] == 'running':
                raise RuntimeError('无线部署进行中，请等待这次完成')
            if route == '/api/demo/usb/start':
                self.usb.start(body.get('port'), body.get('profile', 'motion'))
                self.close()
                return {'accepted': True}
            if route == '/api/demo/connect':
                host = board_address(body.get('host'))
                if host != self.host:
                    self.close()
                    self.confirmed = None
                    self.job = {'phase': 'idle', 'messages': []}
                    self.telemetry_path = '/sensor-lab/state'
                self.host = host
                self.ota_checked = 0.0
                self.ota = None
                return {'host': host}
            if route != '/api/demo/deploy':
                raise ValueError('未知演示操作')
            if self.usb.active():
                raise RuntimeError('请先停止 USB 视频，再进入 A 无线部署')
            profile = body.get('profile')
            if not isinstance(profile, str) or profile not in PROFILES:
                raise ValueError('请选择内置演示组合')
            quality = body.get('quality', 'motion')
            if profile == 'video' and (not isinstance(quality, str) or quality not in JPEG_PRESETS):
                raise ValueError('请选择视频画质')
            if not self.host or not self.ota or not self.ota.get('core_integrity'):
                raise RuntimeError('请在 K10 开机菜单按 A，连接后再部署')
            if not KEY_FILE.is_file():
                raise RuntimeError('电脑缺少这块 K10 的开发密钥')
            self.job = {'phase': 'running', 'profile': profile, 'messages': []}
            args = (self.host, profile, quality) if profile == 'video' else (self.host, profile)
            Thread(target=self.deploy, args=args, daemon=True).start()
            return {'accepted': True}

    def progress(self, message):
        if message.startswith('Wi-Fi upload:'):
            message = '通过 Wi-Fi 上传 ' + message.split(': ', 1)[1]
        elif message.startswith('Verified upload bytes:'):
            message = '已校验 ' + message.split(': ', 1)[1]
        elif message.startswith('Confirmed application:'):
            message = '试运行通过，已设为 B 启动版本'
        with self.lock:
            self.job['messages'].append(message)

    def deploy(self, host, profile, quality='motion'):
        with self.board_io:
            try:
                self.close()
                now = datetime.now().strftime('%Y%m%dT%H%M%S%f')
                folder = ROOT / '.local/demo-console' / now
                folder.mkdir(mode=0o700, parents=True)
                stamp = now[:15] + '-' + now[-3:]
                if profile == 'video':
                    package = make_jpeg_package(folder, stamp, quality)
                else:
                    package = make_package(profile, folder, stamp)
                config = folder / 'receiver.json'
                receiver = AudioReceiver(host, json.loads(config.read_text())['audio_token']) if config.exists() else None
                client = Client(host)
                if profile == 'video':
                    trial = client.deploy(package, progress=self.progress, trial_only=True)
                    evidence = self.verify_jpeg(client)
                    got = evidence['after']
                    _, width, height, _ = JPEG_PRESETS[quality]
                    if got['errors'] or (got['width'], got['height']) != (width, height):
                        raise RuntimeError('JPEG 试运行画幅异常，板子会回退到上次确认版本')
                    after = client.confirm_trial(trial['after'])
                    (folder / 'jpeg-verification.json').write_text(
                        json.dumps({'trial': trial, 'after': after, 'stream': evidence}, indent=2),
                        encoding='utf8')
                    self.progress('JPEG 连续验帧通过，已设为 B 启动版本')
                else:
                    after = client.deploy(package, progress=self.progress)['after']
                version = after['running_version']
                if receiver:
                    self.audio_stop = Event()
                    self.audio_thread = Thread(target=receiver.run, args=(self.audio_stop,), daemon=True)
                    self.audio = receiver
                    self.audio_thread.start()
                with self.lock:
                    self.confirmed = {'version': version, 'profile': profile}
                    self.job.update(phase='done', version=version)
                    if profile == 'video':
                        self.confirmed['quality'] = quality
            except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
                with self.lock:
                    self.job.update(phase='error', error=str(exc)[:350])
            finally:
                with self.lock:
                    self.ota_checked = 0.0
                    self.ota = None

    def verify_jpeg(self, client):
        for attempt in range(3):
            try:
                return measure_jpeg(client, 2.5)
            except (OSError, http.client.HTTPException):
                if attempt == 2:
                    raise
                self.progress('视频验帧连接中断，正在重试')
                time.sleep(0.5)

    def snapshot(self):
        with self.lock:
            host = self.host
            job = {**self.job, 'messages': self.job['messages'][:]}
            result = {'host': host, 'token': self.token, 'job': job, 'confirmed': self.confirmed,
                      'key_present': KEY_FILE.is_file(), 'a_ready': False, 'telemetry': None, 'audio': None,
                      'usb_active': self.usb.active()}
            if not host or job['phase'] == 'running' or result['usb_active']:
                return result
        with self.board_io:
            with self.lock:
                if host != self.host or self.job['phase'] == 'running':
                    return result
                check_ota = time.monotonic() - self.ota_checked >= 6
            began = time.monotonic()
            fresh = None
            try:
                path = self.telemetry_path
                status, _, payload, latency = http_get(host, path, timeout=2.5)
                if status == 404:
                    path = '/jpeg/status' if path == '/sensor-lab/state' else '/sensor-lab/state'
                    status, _, payload, latency = http_get(host, path, timeout=2.5)
                if status == 200:
                    fresh = json.loads(payload)
                    if not isinstance(fresh, dict):
                        raise ValueError('Unexpected telemetry')
                    if path == '/jpeg/status':
                        if fresh.get('scenario') != 'jpeg-camera':
                            raise ValueError('Unexpected JPEG status')
                        fresh = {'status': {'profile': 'video', 'frames': fresh['frames']},
                                 'boot_mode': fresh['mode'], 'running_version': fresh['version'],
                                 'video_stream': True, 'jpeg': fresh}
                    with self.lock:
                        if host == self.host:
                            self.telemetry_path = path
                    result.update(telemetry=fresh, latency_ms=latency)
            except (OSError, ValueError, KeyError, http.client.HTTPException):
                fresh = None
            with self.lock:
                known_video = (fresh and fresh.get('boot_mode') == 'development' and fresh.get('video_stream')
                               and self.ota and self.ota.get('running_version') == fresh.get('running_version'))
            # OTA status hashes flash files. Verify on connect or version change,
            # and recheck inside Client.deploy before every actual upload.
            if (check_ota and not known_video) or (fresh and fresh.get('boot_mode') == 'run'):
                ota = None
                if not fresh or fresh.get('boot_mode') != 'run':
                    try:
                        code, _, raw, _ = http_get(host, '/dev/ota/status', timeout=2.5)
                        if code == 200:
                            value = json.loads(raw)
                            if value.get('core_ready') and value.get('core_integrity'):
                                ota = value
                    except (OSError, ValueError, http.client.HTTPException):
                        pass
                with self.lock:
                    if host != self.host:
                        return result
                    self.ota, self.ota_checked = ota, began
            with self.lock:
                if host == self.host:
                    result['a_ready'] = bool(self.ota)
                    result['saved_version'] = (self.ota or {}).get('active_version')
                    result['audio'] = self.audio.status() if self.audio and fresh else None
            return result

    def get(self, path):
        if path in ASSETS:
            name, mime = ASSETS[path]
            return 200, (Path(ROOT) / 'console_web' / name).read_bytes(), mime + '; charset=utf-8'
        if path == '/api/demo/state':
            return 200, self.snapshot(), JSON
        if path == '/api/demo/usb/state':
            return 200, {**self.usb.snapshot(), 'token': self.token}, JSON
        if path == '/api/demo/audio.wav':
            with self.lock:
                receiver = self.audio if self.job['phase'] != 'running' else None
            if receiver and receiver.status()['blocks']:
                return 200, receiver.wav(), 'audio/wav'
        if path == '/api/demo/frame':
            with self.board_io:
                with self.lock:
                    host = self.host if self.job['phase'] != 'running' else None
                if host:
                    try:
                        code, kind, data, _ = http_get(host, '/frame', timeout=3)
                        if code == 200 and kind == 'application/octet-stream' and len(data) == FRAME_BYTES:
                            return 200, data, 'application/octet-stream'
                    except (OSError, http.client.HTTPException):
                        pass
        return 404, {'error': '当前没有可读取的数据'}, JSON

    def video_host(self):
        with self.lock:
            return self.host if self.job['phase'] != 'running' and not self.usb.active() else None
