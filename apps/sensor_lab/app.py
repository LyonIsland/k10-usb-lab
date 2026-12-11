"""A Dev hardware inputs, local controls, browser camera and bounded telemetry."""

import gc
import time
from .audio import MAX_RESPONSE_BYTES, StereoCapture
from .inputs import ClimateBusy, Inputs
from .profiles import DEFAULT_INPUTS, INPUT_GROUPS, PROFILES, STREAM_PROFILES
from .settings import AUDIO_TOKEN, I2S_AFTER_WIFI, MEDIA_TRACE, PROFILE
from .video import VideoStream, enable_compact_encoder
from project_program import camera_dma_largest

tick_budget_ms = 1500
TRACE_PATH = 'user_apps/media-startup.trace'
COLORS = {'ready': (0, 2, 2), 'normal': (6, 3, 0), 'dark': (0, 0, 7),
          'tilt': (6, 0, 6), 'humid': (0, 7, 4), 'sound': (7, 0, 0),
          'paused': (0, 2, 4), 'manual': (0, 6, 0)}


def start(board):
    global lab
    lab = SensorLab(board)


def status():
    return lab.status()


def tick(board, now):
    started = time.ticks_us()
    lab.tick(now)
    elapsed = time.ticks_diff(time.ticks_us(), started)
    lab.record('tick', elapsed)
    if elapsed > tick_budget_ms * 1000:
        worst = lab.last_tick_phase
        raise RuntimeError('tick=%dms %s=%dms dma=%d' % (
            elapsed // 1000, worst[0], worst[1] // 1000, camera_dma_largest()))


class MeasuredSocket:
    def __init__(self, sock, app, kind, parts, storage=None):
        self.sock = sock
        self.app = app
        self.kind = kind
        self.remaining = sum(len(part) for part in parts)
        self.started = time.ticks_us()
        self.storage = storage

    def send(self, data):
        started = time.ticks_us()
        try:
            sent = self.sock.send(data)
        finally:
            self.app.record(self.kind + '_send', time.ticks_diff(time.ticks_us(), started))
        self.remaining -= sent
        return sent

    def close(self):
        if self.remaining == 0:
            self.app.record(self.kind + '_response', time.ticks_diff(time.ticks_us(), self.started))
        try:
            self.sock.close()
        finally:
            if self.storage is not None:
                self.app.audio_buffers.append(self.storage)
                self.storage = None


class SensorLab:
    def __init__(self, board):
        camera, microphone, self.poll_ms, self.climate_ms, self.frame_ms = PROFILES[PROFILE]
        self.web = board._camera_web
        self.enabled = INPUT_GROUPS.get(PROFILE, DEFAULT_INPUTS)
        self.camera = None
        self.video_stream = None
        self.video_socket_waits = 0
        self.wifi_power_save_disabled = None
        self.mic = None
        self.audio_buffers = []
        self.audio_error = None
        self.last_sound = None
        self.timing = {}
        self.last_tick_phase = ('other', 0)
        self.media_probe = camera and microphone
        self.media_network = None
        self.trace_lines = 0
        self.defer_i2s = self.media_probe and I2S_AFTER_WIFI
        self.video_encoder_error = None
        if PROFILE == 'video':
            try:
                enable_compact_encoder()
            except (ImportError, SyntaxError, OSError, RuntimeError, MemoryError) as error:
                self.video_encoder_error = str(error)[:100]
        self.memory = [camera_dma_largest()]
        self.media_log('start')
        if camera:
            self.media_log('camera_init')
            self.timed('camera_init', self.web.prepare_camera)
            if not board.camera_ready:
                raise RuntimeError('Camera: ' + self.web.camera_error)
            self.camera = self.web.camera
            self.media_log('camera_prime')
            self.timed('camera_prime', self.camera.read_frame)
            self.media_log('camera_ready')
        if microphone and not self.defer_i2s:
            self.start_microphone()
        self.memory.append(camera_dma_largest())
        self.inputs = Inputs(self.enabled) if self.enabled else None
        from machine import Pin
        from neopixel import NeoPixel
        self.pixels = NeoPixel(Pin(46, Pin.OUT), 3) if self.enabled else None
        now = time.ticks_ms()
        self.started = now
        self.next_poll = self.next_frame = self.next_aht = now
        self.aht_due = None
        self.aht_deadline = None
        self.frame_count = 0
        self.frame_time_ms = None
        self.values = {}
        self.counts = {}
        self.errors = {}
        self.events = []
        self.baseline = {}
        self.observed_modes = []
        self.pause = False
        self.manual = False
        self.dark = False
        self.buttons = self.candidate = None
        self.output = ''
        self.lcd_text = None
        self.screen_ip = None
        self.next_lcd = now
        self.original_route = None
        self.original_overlay = self.web.overlay
        self.web.overlay = self.overlay

    def record(self, name, elapsed):
        stats = self.timing.get(name)
        if stats is None:
            self.timing[name] = [1, elapsed, elapsed]
        else:
            stats[0] += 1
            stats[1] += elapsed
            stats[2] = max(elapsed, stats[2])

    def start_microphone(self):
        self.media_log('i2s_init')
        try:
            if self.camera is not None and camera_dma_largest() < 24576:
                raise MemoryError('Less than 24 KiB contiguous DMA before I2S')
            if AUDIO_TOKEN:
                self.audio_buffers = [bytearray(MAX_RESPONSE_BYTES) for _ in range(2)]
            self.mic = self.timed('i2s_init', StereoCapture)
        except (OSError, MemoryError, ValueError) as exc:
            self.audio_error = str(exc)[:120]
            self.audio_buffers = []
        self.media_log('i2s_ready' if self.mic is not None else 'i2s_unavailable')

    def media_log(self, phase, detail=''):
        if self.media_probe:
            dma = camera_dma_largest()
            elapsed = self.last_tick_phase[1] // 1000
            note = (detail or self.audio_error or '').replace('\n', ' ')[:68]
            print('K10_MEDIA', phase, 'dma', dma, note)
            if MEDIA_TRACE and self.trace_lines < 11:
                self.timed('startup_trace', self.write_trace, phase, dma, elapsed, note)

    def write_trace(self, phase, dma, elapsed, note):
        try:
            with open(TRACE_PATH, 'w' if self.trace_lines == 0 else 'a') as trace:
                if self.trace_lines == 0:
                    trace.write(MEDIA_TRACE + '\n')
                trace.write('%s %dB %dms %s\n' % (phase, dma, elapsed, note))
        except OSError as exc:
            print('K10_MEDIA trace_write_failed', type(exc).__name__)
        self.trace_lines += 1

    def timed(self, name, action, *args):
        started = time.ticks_us()
        try:
            return action(*args)
        finally:
            elapsed = time.ticks_diff(time.ticks_us(), started)
            self.record(name, elapsed)
            if elapsed > self.last_tick_phase[1]:
                self.last_tick_phase = (name, elapsed)

    def event(self, kind, value, now):
        self.events.append((time.ticks_diff(now, self.started), kind, value))
        if len(self.events) > 28:
            self.events.pop(0)

    def save(self, name, value):
        self.values[name] = value
        self.counts[name] = self.counts.get(name, 0) + 1
        if name in ('light', 'acceleration', 'climate') and self.counts[name] <= 5:
            self.baseline[name] = value

    def error(self, name, exc):
        count, _ = self.errors.get(name, (0, ''))
        self.errors[name] = (count + 1, str(exc)[:100])

    def read(self, name, reader):
        try:
            return reader()
        except (OSError, ValueError) as exc:
            self.error(name, exc)
            return None

    def update_keys(self, keys, now):
        if self.buttons is None:
            self.buttons = self.candidate = keys
        if keys == self.candidate and keys != self.buttons:
            previous = self.buttons
            self.buttons = keys
            for idx, letter in enumerate(('A', 'B')):
                if keys[idx] != previous[idx]:
                    self.event(letter, keys[idx], now)
            # Resolve a chord as a single safe reset.
            if keys == (1, 1):
                self.pause = self.manual = False
            elif keys == (1, 0) and not previous[0]:
                self.pause = not self.pause
                self.manual = False
                self.event('pause', self.pause, now)
            elif keys == (0, 1) and not previous[1]:
                self.manual = not self.manual
                self.event('manual', self.manual, now)
        self.candidate = keys

    def poll_sensors(self, now):
        for name, reader in (('light', self.inputs.light), ('acceleration', self.inputs.acceleration),
                             ('buttons', self.inputs.buttons)):
            if name not in self.enabled:
                continue
            value = self.read(name, reader)
            if value is not None:
                self.save(name, value)
                if name == 'buttons':
                    self.update_keys(value, now)

    def poll_climate(self, now):
        if self.aht_due is not None:
            if time.ticks_diff(now, self.aht_due) >= 0:
                try:
                    self.save('climate', self.inputs.climate())
                except ClimateBusy as exc:
                    if time.ticks_diff(now, self.aht_deadline) < 0:
                        self.aht_due = time.ticks_add(now, 25)
                        return
                    self.error('climate', exc)
                except (OSError, ValueError) as exc:
                    self.error('climate', exc)
                self.aht_due = None
            return
        if time.ticks_diff(now, self.next_aht) >= 0:
            self.next_aht = time.ticks_add(now, self.climate_ms)
            try:
                self.inputs.trigger_climate()
                self.aht_due = time.ticks_add(now, 90)
                self.aht_deadline = time.ticks_add(now, 260)
            except OSError as exc:
                self.error('climate', exc)

    def poll_mic(self, now):
        ready = self.read('mic', lambda: self.mic.collect(now))
        if ready:
            self.values['mic'] = self.mic.peak
            self.counts['mic'] = self.mic.sequence
            if max(self.mic.peak) >= 900:
                self.last_sound = now

    def decide(self, now):
        current = self.values
        if self.counts.get('light', 0) > 5:
            cutoff = max(1, self.baseline['light'] * (0.68 if self.dark else 0.45))
            self.dark = current['light'] < cutoff
        tilt = False
        if self.counts.get('acceleration', 0) > 5:
            tilt = max(abs(a - b) for a, b in zip(current['acceleration'], self.baseline['acceleration'])) > 260
        humid = self.counts.get('climate', 0) > 5 and current['climate'][1] > self.baseline['climate'][1] + 4
        sound = self.last_sound is not None and time.ticks_diff(now, self.last_sound) < 900
        if self.pause:
            mode = 'paused'
        elif self.manual:
            mode = 'manual'
        elif sound:
            mode = 'sound'
        elif tilt:
            mode = 'tilt'
        elif self.dark:
            mode = 'dark'
        elif humid:
            mode = 'humid'
        else:
            mode = 'normal' if self.values else 'ready'
        if mode != self.output:
            if self.pixels is not None:
                self.pixels.fill(COLORS[mode])
                self.pixels.write()
            self.output = mode
            if mode not in self.observed_modes:
                self.observed_modes.append(mode)
            self.event('output', mode, now)

    def tick(self, now):
        self.last_tick_phase = ('other', 0)
        if self.media_probe:
            state = (self.web.ap_step, self.web.wifi_state, bool(self.web.ip))
            if state != self.media_network:
                self.media_network = state
                self.media_log('network %s %s %s' % state, self.web.ap_error or self.web.network_error)
            if self.defer_i2s and self.web.ip:
                self.defer_i2s = False
                self.start_microphone()
                self.memory.append(camera_dma_largest())
        if self.original_route is None:
            # Dev installs its OTA router after start() and before the first tick.
            self.original_route = self.web.route
            self.web.route = self.route
        if PROFILE == 'video' and self.web.ip and self.wifi_power_save_disabled is None:
            try:
                station = self.web.wlan
                station.config(pm=getattr(station, 'PM_NONE', 0))
                self.wifi_power_save_disabled = True
            except (AttributeError, OSError, TypeError, ValueError):
                self.wifi_power_save_disabled = False
        if 'climate' in self.enabled:
            self.timed('climate', self.poll_climate, now)
        if self.mic is not None:
            self.timed('i2s_collect', self.poll_mic, now)
        if self.poll_ms and time.ticks_diff(now, self.next_poll) >= 0:
            self.next_poll = time.ticks_add(now, self.poll_ms)
            if self.enabled:
                self.timed('inputs', self.poll_sensors, now)
            self.timed('output', self.decide, now)
        # Reserve and prime the camera before Wi-Fi. Start continuous captures
        # after the station has an address to leave the initial join time to Wi-Fi.
        if (self.camera is not None and self.web.ip and not self.pause and
                (PROFILE != 'video' or not self.video_stream or not self.video_stream.parts) and
                time.ticks_diff(now, self.next_frame) >= 0):
            interval = 250 if PROFILE in STREAM_PROFILES and self.video_stream is None else self.frame_ms
            self.next_frame = time.ticks_add(now, interval)
            started = time.ticks_ms()
            try:
                self.timed('camera_capture', self.camera.read_frame)
                if self.frame_count == 0:
                    self.media_log('first_frame')
                self.frame_count += 1
                self.frame_time_ms = time.ticks_diff(time.ticks_ms(), started)
            except (OSError, ValueError, RuntimeError) as exc:
                self.error('camera', exc)
        if PROFILE in STREAM_PROFILES and self.video_stream:
            if self.pause or not self.web.ip or not self.timed('video_stream', self.video_stream.pump,
                    time.ticks_ms(), self.frame_count, self.web.frame_at, self.web.latest):
                self.video_stream.close()
                self.video_socket_waits += self.video_stream.blocked
                self.video_stream = None

    def overlay(self):
        if (self.mic is not None or PROFILE in STREAM_PROFILES) and self.screen_ip == self.web.ip:
            return
        now = time.ticks_ms()
        if time.ticks_diff(now, self.next_lcd) < 0:
            return
        self.next_lcd = time.ticks_add(now, 2000)
        self.timed('screen_update', self.update_screen)

    def update_screen(self):
        if self.web.label is None:
            self.original_overlay()
            self.web.label.set_pos(4, 36)
        if PROFILE == 'video':
            text = 'VIDEO ONLY\nLAN: %s' % (self.web.ip or 'connecting')
        elif PROFILE == 'camera':
            text = 'CAMERA MODE\nLAN: %s\nA pause  B lamp' % (self.web.ip or 'connecting')
        else:
            text = '%s\n%s  %s\nT/RH %s\nLight %s\nXYZ %s\nA pause  B lamp' % (
                PROFILE, self.output, self.web.ip, self.values.get('climate', '-'),
                self.values.get('light', '-'), self.values.get('acceleration', '-'))
        if text != self.lcd_text:
            self.web.label.set_text(text)
            self.lcd_text = text
        self.screen_ip = self.web.ip

    def status(self):
        return {'scenario': 'sensor-lab', 'profile': PROFILE, 'counts': self.counts,
                'frames': self.frame_count, 'mode': self.output, 'paused': self.pause,
                'lcd': self.lcd_text is not None}

    def route(self, client):
        method, path, headers, _ = client['parsed']
        if method == b'GET' and path == b'/sensor-lab/state':
            board = self.web.board
            runtime = getattr(board, 'dev_runtime', None)
            if PROFILE == 'video':
                waits = self.video_socket_waits + (self.video_stream.blocked if self.video_stream else 0)
                self.web.json_response(client, '200 OK', {
                    'status': self.status(), 'boot_mode': getattr(board, 'mode', None),
                    'running_version': getattr(runtime, 'running_version', None), 'video_stream': True,
                    'capture_ms': self.frame_time_ms, 'video_socket_waits': waits,
                    'wifi_power_save_disabled': self.wifi_power_save_disabled,
                    'video_encoder_error': self.video_encoder_error,
                    'timing_us': self.timing})
                return
            self.web.json_response(client, '200 OK', {
                'status': self.status(), 'values': self.values, 'errors': self.errors,
                'boot_mode': getattr(board, 'mode', None),
                'running_version': getattr(runtime, 'running_version', None),
                'video_stream': PROFILE == 'camera' and self.camera is not None,
                'initialization_errors': self.inputs.config_errors if self.inputs else {}, 'baseline': self.baseline,
                'events': self.events, 'output_modes': self.observed_modes,
                'rgb': COLORS.get(self.output) if self.pixels is not None else None,
                'rgb_enabled': self.pixels is not None, 'mic_max': self.mic.max_peak if self.mic else None,
                'audio_capture': self.mic.status() if self.mic else None,
                'audio_error': self.audio_error,
                'capture_ms': self.frame_time_ms, 'dma_b': self.memory + [camera_dma_largest()],
                'uptime_ms': time.ticks_diff(time.ticks_ms(), self.started),
                'timing_us': self.timing,
                'python_free_b': gc.mem_free(), 'sample_period_ms': self.poll_ms,
                'frame_period_ms': self.frame_ms})
        elif method == b'GET' and path == b'/sensor-lab/video' and PROFILE in STREAM_PROFILES:
            if self.video_stream or self.pause or not self.web.ip or not self.frame_count:
                self.web.response(client, '503 Service Unavailable', 'text/plain', b'Video unavailable')
                return
            # Transfer socket ownership from the resident short-response server.
            requested = headers.get(b'x-k10-video-format')
            compact = PROFILE == 'video' and requested != b'rgb565'
            self.video_stream = VideoStream(client['socket'], time.ticks_ms(), compact=compact, motion=requested != b'rgb332')
            self.web.clients.remove(client)
            self.next_frame = time.ticks_ms()
        elif method == b'GET' and path.startswith(b'/sensor-lab/audio/'):
            if not AUDIO_TOKEN or headers.get(b'x-k10-audio-token') != AUDIO_TOKEN.encode():
                self.web.json_response(client, '403 Forbidden', {'error': 'Audio receiver is not authorized'})
                return
            session, cursor = path.rsplit(b'/', 2)[-2:]
            if any(not item.isdigit() or len(item) > 10 for item in (session, cursor)):
                self.web.json_response(client, '400 Bad Request', {'error': 'Expected numeric audio sequence'})
                return
            if self.mic is None:
                self.web.json_response(client, '503 Service Unavailable', {'error': self.audio_error or 'Audio disabled'})
                return
            if int(session) not in (0, self.mic.session):
                self.web.json_response(client, '409 Conflict', {'error': 'Audio source restarted'})
                return
            if not self.audio_buffers:
                self.web.json_response(client, '503 Service Unavailable', {'error': 'Audio responses busy'})
                return
            storage = self.audio_buffers.pop()
            try:
                body = self.mic.fetch(int(cursor), storage)
                if body:
                    self.web.response(client, '200 OK', 'application/octet-stream', body)
                    client['socket'] = MeasuredSocket(client['socket'], self, 'audio', client['parts'], storage)
                    storage = None
            finally:
                if storage is not None:
                    self.audio_buffers.append(storage)
            if not body:
                self.web.response(client, '204 No Content', 'application/octet-stream', b'')
        else:
            self.original_route(client)
            if method == b'GET' and path == b'/frame' and client.get('parts'):
                client['socket'] = MeasuredSocket(client['socket'], self, 'video', client['parts'])
