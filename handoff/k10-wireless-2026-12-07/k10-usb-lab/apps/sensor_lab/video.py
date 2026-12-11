"""Bounded, newest-frame RGB565 stream for the cooperative K10 runtime."""

import errno
import socket
import sys
import time
from struct import pack


FRAME_BYTES = 160 * 120 * 2
CONTENT_TYPE = 'application/vnd.k10.rgb565-stream'
COMPACT_TYPE = 'application/vnd.k10.rgb332-stream'
MOTION_TYPE = 'application/vnd.k10.rgb332-80x60-stream'
PAYLOAD_BYTES = {CONTENT_TYPE: FRAME_BYTES, COMPACT_TYPE: FRAME_BYTES // 2, MOTION_TYPE: 80 * 60}
HEADER_SUFFIX = '\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n'
HTTP_HEADER = ('HTTP/1.0 200 OK\r\nContent-Type: ' + CONTENT_TYPE + HEADER_SUFFIX).encode()
COMPACT_HEADER = ('HTTP/1.0 200 OK\r\nContent-Type: ' + COMPACT_TYPE + HEADER_SUFFIX).encode()
MOTION_HEADER = ('HTTP/1.0 200 OK\r\nContent-Type: ' + MOTION_TYPE + HEADER_SUFFIX).encode()
SEND_CHUNK = 16384
FRAME_DEADLINE_MS = 600
IDLE_TIMEOUT_MS = 2400
WOULD_BLOCK = (errno.EAGAIN, getattr(errno, 'EWOULDBLOCK', errno.EAGAIN))


pack_pixels = None


def enable_compact_encoder():
    global pack_pixels
    if sys.implementation.name != 'micropython' or pack_pixels is not None:
        return
    import micropython

    # Compile native code in the new app's boot, before Camera and Wi-Fi take
    # memory. OTA compiles file syntax while the old app may still be streaming.
    scope = {'micropython': micropython}
    exec('''@micropython.viper
def pack(source, target, count: int):
    src = ptr8(source)
    dst = ptr8(target)
    if count == 4800:
        for y in range(60):
            for x in range(80):
                offset = y * 640 + x * 4
                high = src[offset]
                low = src[offset + 1]
                dst[y * 80 + x] = (high & 224) | ((high & 7) << 2) | ((low & 24) >> 3)
    else:
        for i in range(count):
            high = src[i * 2]
            low = src[i * 2 + 1]
            dst[i] = (high & 224) | ((high & 7) << 2) | ((low & 24) >> 3)
''', scope)
    pack_pixels = scope['pack']


class VideoStream:
    def __init__(self, sock, now, compact=False, motion=False):
        self.socket = sock
        self.compact = bool(compact and pack_pixels)
        self.motion = self.compact and motion
        if self.motion:
            length, header = PAYLOAD_BYTES[MOTION_TYPE], MOTION_HEADER
        elif self.compact:
            length, header = PAYLOAD_BYTES[COMPACT_TYPE], COMPACT_HEADER
        else:
            length, header = FRAME_BYTES, HTTP_HEADER
        self.packet = memoryview(bytearray(length + 8))
        self.payload = self.packet[8:]
        self.parts = (memoryview(header),)
        self.part = self.offset = self.sequence = 0
        self.started = self.last_write = now
        self.blocked = 0
        try:
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except (AttributeError, OSError):
            pass

    def close(self):
        try:
            self.socket.close()
        except OSError:
            pass

    def pump(self, now, sequence, captured_at, latest):
        if (self.motion and self.parts and self.parts[0] is self.packet and not self.offset and
                time.ticks_diff(now, self.started) > 180):
            # TCP has accepted none of this frame, so the next tick can capture a new one.
            self.parts = ()
            return True
        deadline = 1500 if self.motion else FRAME_DEADLINE_MS
        if (time.ticks_diff(now, self.last_write) > IDLE_TIMEOUT_MS or
                self.parts and time.ticks_diff(now, self.started) > deadline):
            return False
        if not self.parts:
            if not latest or len(latest) != FRAME_BYTES or sequence == self.sequence:
                return True
            age = time.ticks_diff(now, captured_at)
            if age < 0 or age > FRAME_DEADLINE_MS:
                return True
            if self.compact:
                pack_pixels(latest, self.payload, len(self.payload))
            else:
                self.payload[:] = latest
            self.packet[:8] = pack('>II', sequence, age)
            self.parts = (self.packet,)
            self.part = self.offset = 0
            self.sequence, self.started = sequence, now
        # Bound work per tick so telemetry, OTA and the watchdog retain airtime.
        for _ in range(4):
            segment = self.parts[self.part]
            try:
                sent = self.socket.send(segment[self.offset:self.offset + SEND_CHUNK])
            except OSError as error:
                if error.args and error.args[0] in WOULD_BLOCK:
                    self.blocked += 1
                    return True
                return False
            if not sent:
                return False
            self.last_write = now
            self.offset += sent
            if self.offset == len(segment):
                self.part += 1
                self.offset = 0
                if self.part == len(self.parts):
                    self.parts = ()
                    break
        return True
