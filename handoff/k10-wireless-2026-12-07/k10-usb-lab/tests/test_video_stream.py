import errno
import struct
import unittest
from unittest.mock import patch

from apps.sensor_lab import video


class Socket:
    def __init__(self):
        self.written = bytearray()
        self.blocked = False
        self.closed = False

    def send(self, data):
        if self.blocked:
            raise OSError(errno.EAGAIN)
        count = min(len(data), 4096)
        self.written.extend(data[:count])
        return count

    def close(self):
        self.closed = True


class VideoStreamTests(unittest.TestCase):
    def setUp(self):
        ticks = patch.object(video.time, 'ticks_diff', lambda a, b: a - b, create=True)
        ticks.start()
        self.addCleanup(ticks.stop)
        self.socket = Socket()
        self.stream = video.VideoStream(self.socket, 0)
        self.stream.pump(0, 0, 0, None)

    def test_partial_writes_finish_one_frame_and_skip_superseded_frames(self):
        first, latest = b'X' * video.FRAME_BYTES, b'Z' * video.FRAME_BYTES
        self.stream.pump(10, 1, 5, first)
        self.stream.pump(35, 2, 30, b'Y' * video.FRAME_BYTES)
        for now in range(60, 235, 25):
            self.assertTrue(self.stream.pump(now, 3, 55, latest))
        payload = self.socket.written[len(video.HTTP_HEADER):]
        stride = video.FRAME_BYTES + 8
        self.assertEqual(len(payload), 2 * stride)
        self.assertEqual(struct.unpack_from('>II', payload), (1, 5))
        self.assertEqual(payload[8:stride], first)
        self.assertEqual(struct.unpack_from('>I', payload, stride)[0], 3)
        self.assertEqual(payload[stride + 8:], latest)

    def test_stalled_partial_frame_closes_connection_instead_of_accumulating(self):
        self.stream.pump(10, 1, 5, b'X' * video.FRAME_BYTES)
        self.socket.blocked = True
        self.assertTrue(self.stream.pump(50, 2, 45, b'Y' * video.FRAME_BYTES))
        self.assertFalse(self.stream.pump(611, 3, 605, b'Z' * video.FRAME_BYTES))
        self.stream.close()
        self.assertTrue(self.socket.closed)

    def test_compact_stream_packs_header_and_half_size_payload(self):
        def red_pixels(source, output, count):
            self.assertEqual(source[:2], b'\xf8\x00')
            output[:] = bytes([224]) * count

        sock = Socket()
        with patch.object(video, 'pack_pixels', red_pixels):
            stream = video.VideoStream(sock, 0, compact=True)
            stream.pump(0, 0, 0, None)
            for tick in range(10, 100, 25):
                self.assertTrue(stream.pump(tick, 1, 5, b'\xf8\x00' * (video.FRAME_BYTES // 2)))
        payload = sock.written[len(video.COMPACT_HEADER):]
        self.assertEqual(len(payload), 8 + video.FRAME_BYTES // 2)
        self.assertEqual(struct.unpack_from('>II', payload), (1, 5))
        self.assertEqual(payload[8:], bytes([224]) * (video.FRAME_BYTES // 2))

    def test_motion_stream_replaces_a_frame_only_before_tcp_accepts_it(self):
        def encode(source, output, count):
            output[:] = bytes([source[0]]) * count

        sock = Socket()
        with patch.object(video, 'pack_pixels', encode):
            stream = video.VideoStream(sock, 0, compact=True, motion=True)
            stream.pump(0, 0, 0, None)
            sock.blocked = True
            self.assertTrue(stream.pump(10, 1, 10, b'X' * video.FRAME_BYTES))
            self.assertTrue(stream.pump(191, 1, 10, b'X' * video.FRAME_BYTES))
            self.assertFalse(stream.parts)
            sock.blocked = False
            self.assertTrue(stream.pump(195, 2, 194, b'Y' * video.FRAME_BYTES))
        payload = sock.written[len(video.MOTION_HEADER):]
        self.assertEqual(struct.unpack_from('>II', payload), (2, 1))
        self.assertEqual(payload[8:], b'Y' * (80 * 60))
