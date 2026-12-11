"""Single-owner USB video session and newest-frame relay for the K10 console."""

from collections import deque
import json
from threading import Condition, Event, Thread
import time

from mpremote.transport import TransportError
from mpremote.transport_serial import SerialTransport
from serial.tools.list_ports import comports

from validate_jpeg_stream import jpeg_size
from validate_usb_video import HEADER, PROFILES, SOURCE, read_exact, wait_marker

USB_PRESETS = {'motion': '160-jpeg', 'detail': 'hq-jpeg', 'portrait': '240-jpeg'}


def usb_ports():
    return sorted(port.device for port in comports()
                  if (port.vid, port.pid) == (0x303a, 0x1001))


def check_menu(port):
    port.timeout = 0.2
    expires = time.monotonic() + 3
    next_probe = 0
    while time.monotonic() < expires:
        now = time.monotonic()
        if now >= next_probe:
            port.write(b'\n{"id":"usb-video-menu","method":"lab_status","params":{}}\n')
            next_probe = now + 0.8
        line = port.readline(4096)
        if not line.startswith(b'@K10 ') or b'usb-video-menu' not in line:
            continue
        try:
            message = json.loads(line[5:])
        except ValueError:
            continue
        if message.get('id') != 'usb-video-menu':
            continue
        if (message.get('result') or {}).get('mode') == 'select':
            return
        break
    raise RuntimeError('按 K10 的 RST，停在 A/B 菜单，再开始 USB 视频')


class USBVideo:
    def __init__(self):
        self.condition = Condition()
        self.stop = Event()
        self.thread = None
        self.phase = 'idle'
        self.error = ''
        self.port = None
        self.profile = 'motion'
        self.width = self.height = self.count = self.session = 0
        self.frame = None
        self.times = deque(maxlen=60)

    def snapshot(self):
        with self.condition:
            fps = 0
            if len(self.times) > 1:
                fps = (len(self.times) - 1) / (self.times[-1] - self.times[0])
            value = {'phase': self.phase, 'port': self.port, 'profile': self.profile,
                     'width': self.width, 'height': self.height, 'frames': self.count,
                     'fps': round(fps, 1), 'error': self.error}
        return {**value, 'ports': usb_ports()}

    def active(self):
        with self.condition:
            return self.phase in ('starting', 'playing', 'stopping')

    def start(self, port, preset):
        if not isinstance(port, str) or port not in usb_ports():
            raise ValueError('请连接 K10 USB 数据线并选择已识别的端口')
        if not isinstance(preset, str) or preset not in USB_PRESETS:
            raise ValueError('请选择 USB 视频画质')
        with self.condition:
            if self.active():
                raise RuntimeError('请先停止正在运行的 USB 视频')
            _, _, self.width, self.height = PROFILES[USB_PRESETS[preset]]
            self.port, self.profile = port, preset
            self.phase, self.error = 'starting', ''
            self.session += 1
            self.count, self.frame = 0, None
            self.times.clear()
            self.stop.clear()
            self.thread = Thread(target=self.capture, args=(port, USB_PRESETS[preset]), daemon=True)
            self.thread.start()

    def halt(self):
        with self.condition:
            if self.active():
                self.phase = 'stopping'
                self.stop.set()
                self.condition.notify_all()

    def close(self):
        self.halt()
        if self.thread:
            self.thread.join(timeout=20)

    def stream_session(self):
        with self.condition:
            return self.session if self.phase == 'playing' else None

    def next_frame(self, session, previous):
        with self.condition:
            ready = self.condition.wait_for(
                lambda: self.session != session or self.phase != 'playing'
                or self.count > previous, timeout=3)
            if ready and self.session == session and self.phase == 'playing':
                return self.count, self.frame
        return None

    def capture(self, port, profile):
        link = None
        error = ''
        clean_exit = False
        try:
            link = SerialTransport(port, baudrate=115200, timeout=1)
            link.serial.write_timeout = 2
            check_menu(link.serial)
            if self.stop.is_set():
                return
            link.enter_raw_repl(soft_reset=False, timeout_overall=4)
            kind, mode, width, height = PROFILES[profile]
            config = (kind, mode, width, height, 70, 0, 240, 20)
            link.serial.timeout = 1
            link.exec_raw_no_follow(f'CONFIG = {config!r}\n' + SOURCE.read_text(encoding='utf8'))
            wait_marker(link.serial)
            read_exact(link.serial, 4)
            self.receive(link.serial, width, height)
            _, errors = link.follow(3)
            clean_exit = True
            if errors:
                raise RuntimeError(errors.decode(errors='replace'))
            if not self.stop.is_set():
                raise RuntimeError('板端停止了视频，请重连')
        except (OSError, RuntimeError, ValueError, TransportError) as exc:
            error = str(exc)[:250]
        finally:
            try:
                if link and link.in_raw_repl:
                    if not clean_exit:
                        link.enter_raw_repl(soft_reset=False, timeout_overall=4)
                    link.exec_raw_no_follow("import machine; machine.RTC().memory(b''); machine.reset()")
            except (OSError, TransportError) as exc:
                error = error or str(exc)[:250]
            finally:
                try:
                    if link:
                        link.close()
                finally:
                    with self.condition:
                        self.phase = 'error' if error else 'idle'
                        self.error = error
                        self.frame = None
                        self.condition.notify_all()

    def receive(self, port, width, height):
        seq, renewal, stopping = 0, 0, False
        while True:
            now = time.monotonic()
            if self.stop.is_set():
                if not stopping:
                    port.write(b'S')
                    stopping = True
            elif now >= renewal:
                port.write(b'H')
                renewal = now + 1
            magic, received, size, *_ = HEADER.unpack(read_exact(port, HEADER.size))
            if received != seq:
                raise ValueError('USB 视频帧序号不连续')
            if magic == b'K10E' and size == 0:
                return
            if magic != b'K10F' or not 4 <= size <= 32768:
                raise ValueError('USB 视频帧头无效')
            frame = read_exact(port, size)
            if jpeg_size(frame) != (width, height):
                raise ValueError('USB 视频帧尺寸异常')
            seq += 1
            with self.condition:
                if self.phase != 'stopping':
                    self.phase, self.count, self.frame = 'playing', seq, frame
                    self.times.append(time.monotonic())
                    self.condition.notify_all()
