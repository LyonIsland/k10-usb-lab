"""A Dev camera application. settings.py is generated on the development computer."""
import errno
import socket
import time
from uselect import poll, POLLOUT

from .settings import HOST, PORT, UPLOAD_TOKEN, VIEW_URL
from project_program import FRAME_BYTES, camera_dma_largest

HOST_ADDRESS = (HOST, PORT)
HEADER = ('POST /ingest HTTP/1.1\r\nHost: %s:%d\r\n'
          'Content-Type: application/octet-stream\r\nContent-Length: %d\r\n'
          'Authorization: Bearer %s\r\nConnection: close\r\n\r\n'
          % (HOST, PORT, FRAME_BYTES, UPLOAD_TOKEN)).encode()
RETRY = (errno.EAGAIN, errno.EINPROGRESS, getattr(errno, 'EALREADY', 114),
         getattr(errno, 'EWOULDBLOCK', errno.EAGAIN))
stream = None
camera = None
board_state = None
next_frame = 0
dma_before = None
sent_frames = 0
error = None
screen = None
screen_text = None


class Upload:
    def __init__(self, frame, now):
        self.parts = (HEADER, frame)
        self.part = 0
        self.offset = 0
        self.response = b''
        self.expiry = time.ticks_add(now, 4500)
        self.sock = socket.socket()
        self.connect_poll = poll()
        try:
            self.sock.setblocking(False)
            try:
                self.sock.connect(HOST_ADDRESS)
            except OSError as exc:
                if not exc.args or exc.args[0] not in RETRY:
                    raise
            self.connect_poll.register(self.sock, POLLOUT)
        except Exception:
            self.sock.close()
            raise

    def advance(self, now):
        if time.ticks_diff(now, self.expiry) >= 0:
            raise OSError('upload timed out')
        try:
            if self.connect_poll is not None:
                if not self.connect_poll.poll(0):
                    return False
                self.connect_poll.unregister(self.sock)
                self.connect_poll = None
            if self.part < len(self.parts):
                data = memoryview(self.parts[self.part])
                n = self.sock.send(data[self.offset:self.offset + 4096])
                if not n:
                    raise OSError('upload closed')
                self.offset += n
                if self.offset == len(data):
                    self.part += 1
                    self.offset = 0
                return False
            chunk = self.sock.recv(128)
            self.response += chunk
            if b'\r\n' not in self.response:
                if not chunk or len(self.response) > 256:
                    raise OSError('invalid upload response')
                return False
            reply = self.response.split(b'\r\n', 1)[0].split()
            if len(reply) < 2 or reply[1] != b'204':
                raise OSError('relay rejected frame')
            return True
        except OSError as exc:
            if exc.args and exc.args[0] in RETRY:
                return False
            raise


def start(board):
    global board_state, camera, dma_before
    board_state = board._camera_web
    dma_before = camera_dma_largest()
    board_state.prepare_camera()
    if not board.camera_ready:
        raise RuntimeError('%s (DMA largest %s B)' % (board_state.camera_error, dma_before))
    camera = board_state.camera


def display_address():
    global screen, screen_text
    text = 'Live camera\n' + VIEW_URL if sent_frames else 'Camera relay\nConnecting...'
    if text == screen_text:
        return
    try:
        if screen is None:
            import lvgl as lv
            screen = lv.label(lv.layer_top())
            screen.set_width(220)
            screen.set_pos(10, 24)
            screen.set_style_text_color(lv.color_hex(0xffffff), 0)
        screen.set_text(text)
        screen_text = text
    except Exception:
        # Keep streaming if the resident screen could not initialize.
        pass


def tick(board, now):
    global stream, next_frame, sent_frames, error
    if not board_state.ip:
        return
    if stream is None and time.ticks_diff(now, next_frame) < 0:
        return
    try:
        if stream is None:
            display_address()
            stream = Upload(camera.read_frame(), now)
        elif stream.advance(now):
            stream.sock.close()
            stream = None
            next_frame = time.ticks_add(now, 350)
            sent_frames += 1
            error = None
    except (OSError, ValueError) as exc:
        if stream is not None:
            stream.sock.close()
            stream = None
        error = str(exc)[:150]
        next_frame = time.ticks_add(now, 1500)


def status():
    return {'scenario': 'camera-push', 'frames': sent_frames, 'last_error': error,
            'dma_before_bytes': dma_before, 'displayed_url': screen_text == 'Live camera\n' + VIEW_URL}
