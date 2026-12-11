"""K10 video-only input. Sensor capture and JPEG encoding run natively on the board."""

import errno
import socket
import time

from .settings import FRAME_SIZE, HEIGHT, QUALITY, STA_ONLY, WIDTH

tick_budget_ms = 500
SEND_LIMIT = 8192
WRITE_TIMEOUT_MS = 1500
WOULD_BLOCK = (errno.EAGAIN, getattr(errno, 'EWOULDBLOCK', errno.EAGAIN))
HTTP_HEADER = (
    b'HTTP/1.0 200 OK\r\n'
    b'Content-Type: multipart/x-mixed-replace; boundary=k10frame\r\n'
    b'Cache-Control: no-store\r\nConnection: close\r\n\r\n'
)
PAGE = (
    b'<!doctype html><html lang="zh-CN"><meta charset=utf-8>'
    b'<meta name=viewport content="width=device-width, initial-scale=1">'
    b'<title>K10 JPEG</title><style>body{background:#11161b;color:#eaf1f6;'
    b'font:18px system-ui;margin:5vw}img{width:min(100%%,%dpx);height:auto;'
    b'display:block;background:#000}</style><h1>K10 JPEG</h1>'
    b'<img src="/stream" width="%d" height="%d" alt="K10 camera"></html>' % (WIDTH * 2, WIDTH, HEIGHT)
)


class CameraDriver:
    """Keep the vendor's camera power/reset sequence and select one RGB565 buffer."""

    def __init__(self, driver):
        self.driver = driver

    def init(self, device):
        if self.driver.init(device, framesize=getattr(self.driver, FRAME_SIZE), fb_size=1) is False:
            raise OSError('Camera initialization failed: ' + FRAME_SIZE)

    def __getattr__(self, name):
        return getattr(self.driver, name)


class Stream:
    def __init__(self, sock):
        self.sock = sock
        self.parts = (memoryview(HTTP_HEADER),)
        self.part = self.offset = 0
        self.started = time.ticks_ms()
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except (AttributeError, OSError):
            pass

    def set_frame(self, frame, sequence, capture_us, encode_us):
        header = (b'--k10frame\r\nContent-Type: image/jpeg\r\n'
                  b'Content-Length: %d\r\nX-K10-Frame: %d\r\n'
                  b'X-K10-Capture-Us: %d\r\nX-K10-Encode-Us: %d\r\n\r\n'
                  % (len(frame), sequence, capture_us, encode_us))
        self.parts = (memoryview(header), frame, memoryview(b'\r\n'))
        self.part = self.offset = 0
        self.started = time.ticks_ms()
        self.frame_started_us = time.ticks_us()

    def pump(self):
        if time.ticks_diff(time.ticks_ms(), self.started) > WRITE_TIMEOUT_MS:
            return False
        for _ in range(5):
            part = self.parts[self.part]
            try:
                sent = self.sock.send(part[self.offset:self.offset + SEND_LIMIT])
            except OSError as error:
                return bool(error.args and error.args[0] in WOULD_BLOCK)
            if not sent:
                return False
            self.offset += sent
            if self.offset == len(part):
                self.part += 1
                self.offset = 0
                if self.part == len(self.parts):
                    self.parts = ()
                    break
        return True

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Video:
    def __init__(self, board):
        import k10jpeg
        from k10_base import Camera
        from project_program import camera_dma_largest

        self.board = board
        self.web = board._camera_web
        self.camera = Camera()
        self.camera.cam = CameraDriver(self.camera.cam)
        self.encode = k10jpeg.encode_into
        self.dma_largest = camera_dma_largest
        self.frame = memoryview(bytearray(32768))
        self.scratch = bytearray(WIDTH * 16 * 3)
        self.raw = None
        self.stream = None
        self.original_route = None
        self.frames = self.sent_frames = self.bytes = self.errors = self.disconnects = 0
        self.capture_us = self.encode_us = self.send_us = 0
        self.pm_disabled = None
        self.camera.init()
        self.encode_frame(self.capture_frame())
        if STA_ONLY:
            self.configure_station_only()

    def configure_station_only(self):
        if not self.web.credentials:
            raise OSError('Set up Wi-Fi in A before deploying a station-only video profile')
        # Active video only needs the saved LAN. Re-entering a clean A still
        # opens the normal setup hotspot because it does not load this app.
        def start_network():
            self.board.wifi_enabled = True

        def maintain_portal(now):
            pass

        self.board.start_network = start_network
        self.web.maintain_portal = maintain_portal
        self.web.portal_ready = lambda: True
        self.web.overlay = self.show_lan

    def show_lan(self):
        label = self.board.display_label
        if label is None:
            return
        address = self.web.ip
        text = 'JPEG %dx%d\n\n%s' % (
            WIDTH, HEIGHT, 'http://' + address + '/jpeg' if address else self.web.wifi_state)
        if text != self.web.label_text:
            label.set_text(text)
            self.web.label_text = text

    def capture_frame(self):
        started = time.ticks_us()
        # Feed the encoder native scanlines. WIDTH and HEIGHT describe the
        # captured buffer, which can have a different orientation than FRAME_SIZE.
        raw = self.camera.cam.capture()
        self.capture_us = time.ticks_diff(time.ticks_us(), started)
        if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) != WIDTH * HEIGHT * 2:
            raise OSError('Camera did not deliver a complete RGB565 frame')
        return raw

    def encode_frame(self, raw):
        started = time.ticks_us()
        size = self.encode(raw, self.frame, self.scratch, WIDTH, HEIGHT, QUALITY)
        self.encode_us = time.ticks_diff(time.ticks_us(), started)
        if not size:
            raise OSError('JPEG frame exceeds the bounded encoder output')
        self.frames += 1
        self.bytes = size
        return self.frame[:size]

    def tick(self):
        if self.original_route is None:
            self.original_route = self.web.route
            self.web.route = self.route
        if self.web.ip and self.pm_disabled is None:
            try:
                station = self.web.wlan
                station.config(pm=getattr(station, 'PM_NONE', 0))
                self.pm_disabled = True
            except (AttributeError, OSError, TypeError, ValueError):
                self.pm_disabled = False
        if not self.stream:
            return
        if not self.stream.parts:
            try:
                if self.raw is None:
                    self.raw = self.capture_frame()
                    return
                frame = self.encode_frame(self.raw)
                self.raw = None
            except OSError:
                self.errors += 1
                self.close_stream()
                return
            self.stream.set_frame(frame, self.frames, self.capture_us, self.encode_us)
        sending_frame = len(self.stream.parts) > 1
        if not self.stream.pump():
            self.close_stream()
        elif not self.stream.parts and sending_frame:
            self.send_us = time.ticks_diff(time.ticks_us(), self.stream.frame_started_us)
            self.sent_frames += 1

    def close_stream(self):
        self.stream.close()
        self.stream = None
        self.raw = None
        self.disconnects += 1

    def status(self):
        return {'scenario': 'jpeg-camera', 'width': WIDTH, 'height': HEIGHT,
                'frames': self.frames, 'sent': self.sent_frames, 'bytes': self.bytes,
                'capture_us': self.capture_us, 'encode_us': self.encode_us,
                'errors': self.errors}

    def route(self, client):
        method, path, _, _ = client['parsed']
        if method != b'GET':
            return self.original_route(client)
        if path == b'/jpeg':
            self.web.response(client, '200 OK', 'text/html; charset=utf-8', PAGE)
        elif path == b'/jpeg/status':
            status = self.status()
            status.update({
                'version': self.board.dev_runtime.running_version, 'mode': self.board.mode,
                'quality': QUALITY, 'dma_largest_b': self.dma_largest(),
                'send_wall_us': self.send_us, 'disconnects': self.disconnects,
                'stream_open': self.stream is not None, 'wifi_pm_disabled': self.pm_disabled,
                'station_only': STA_ONLY,
            })
            self.web.json_response(client, '200 OK', status)
        elif path in (b'/stream', b'/jpeg/stream'):
            if self.stream or not self.web.ip:
                self.web.response(client, '503 Service Unavailable', 'text/plain', b'Stream unavailable')
                return
            self.stream = Stream(client['socket'])
            self.web.clients.remove(client)
        else:
            return self.original_route(client)


video = None


def start(board):
    global video
    video = Video(board)


def tick(board, now):
    video.tick()


def status():
    return video.status()
