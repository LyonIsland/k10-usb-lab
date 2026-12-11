"""Bounded stereo PCM capture for K10 A Dev and Run apps."""

from struct import pack, unpack
import time

RATE = 16000
CHANNELS = 2
BLOCK_BYTES = 4096
# A 64 ms block gives about six seconds of backlog and at most 768 ms per reply.
# Larger replies let the host catch up without a new HTTP handshake for each batch of six.
RING_BLOCKS = 96
BATCH_BLOCKS = 12
HEADER = '<4sIIIHH'
HEADER_BYTES = 20
MAX_RESPONSE_BYTES = HEADER_BYTES + BATCH_BLOCKS * (4 + BLOCK_BYTES)
MAGIC = b'K10A'
SAMPLES_PER_BLOCK = BLOCK_BYTES // (CHANNELS * 2)
MAX_BLOCKS_PER_TICK = 4


class StereoCapture:
    def __init__(self):
        from k10_base import Mic
        from os import urandom
        try:
            from select import POLLIN, poll
        except ImportError:
            from uselect import POLLIN, poll
        self.session = unpack('<I', urandom(4))[0] or 1
        self.mic = Mic(bits=16, channels=CHANNELS)
        try:
            self.mic.reinit(bits=16, sample_rate=RATE, channels=CHANNELS)
            self.poll = poll()
            self.poll.register(self.mic.i2s, POLLIN)
            # Keep the in-progress read separate from retained blocks.
            self.ring = [memoryview(bytearray(BLOCK_BYTES)) for _ in range(RING_BLOCKS + 1)]
            self.stamps = [0] * len(self.ring)
        except Exception:
            self.mic.deinit()
            raise
        self.buffer = self.ring[0]
        self.buffered = 0
        self.sequence = 0
        self.started = time.ticks_ms()
        self.captured_at = None
        self.max_interval_ms = 0
        self.last_poll_at = None
        self.max_poll_gap_ms = 0
        self.reads = 0
        self.max_read_us = 0
        self.max_finish_us = 0
        self.peak = [0, 0]
        self.max_peak = [0, 0]

    def collect(self, now):
        if self.last_poll_at is not None:
            self.max_poll_gap_ms = max(self.max_poll_gap_ms, time.ticks_diff(now, self.last_poll_at))
        self.last_poll_at = now
        completed = 0
        # The stream ioctl selects non-blocking I2S reads. A partial read is
        # retained for the next tick; backlogged DMA can be drained in a burst.
        for _ in range(MAX_BLOCKS_PER_TICK):
            if not self.poll.poll(0):
                break
            started = time.ticks_us()
            target = self.buffer[self.buffered:] if self.buffered else self.buffer
            count = self.mic.i2s.readinto(target)
            self.max_read_us = max(self.max_read_us, time.ticks_diff(time.ticks_us(), started))
            self.reads += 1
            if not count:
                break
            if count % (2 * CHANNELS) or count > BLOCK_BYTES - self.buffered:
                raise ValueError('I2S returned an invalid PCM byte count')
            self.buffered += count
            if self.buffered == BLOCK_BYTES:
                self.buffered = 0
                self.finish_block(time.ticks_ms())
                completed += 1
        return completed

    def finish_block(self, now):
        started = time.ticks_us()
        data = self.buffer
        if self.captured_at is not None:
            self.max_interval_ms = max(self.max_interval_ms, time.ticks_diff(now, self.captured_at))
        self.captured_at = now
        self.stamps[self.sequence % len(self.ring)] = now
        self.sequence += 1
        self.buffer = self.ring[self.sequence % len(self.ring)]
        # A downsampled diagnostic peak suffices for observing acoustic changes.
        for channel in range(CHANNELS):
            peak = 0
            for offset in range(channel * 2, BLOCK_BYTES, 32):
                raw = data[offset] | (data[offset + 1] << 8)
                value = 65536 - raw if raw >= 32768 else raw
                if value > peak:
                    peak = value
            self.peak[channel] = peak
            self.max_peak[channel] = max(self.max_peak[channel], peak)
        self.max_finish_us = max(self.max_finish_us, time.ticks_diff(time.ticks_us(), started))

    def status(self):
        elapsed = time.ticks_diff(self.captured_at, self.started) if self.captured_at is not None else 0
        return {'blocks': self.sequence, 'elapsed_ms': elapsed, 'max_interval_ms': self.max_interval_ms,
                'max_poll_gap_ms': self.max_poll_gap_ms, 'i2s_read_count': self.reads,
                'i2s_read_max_us': self.max_read_us, 'pcm_prepare_max_us': self.max_finish_us,
                'buffered_bytes': self.buffered}

    def fetch(self, after, storage=None):
        # Batch enough blocks to catch up after a slow HTTP round trip.
        first = max(after + 1, self.sequence - RING_BLOCKS + 1)
        count = min(BATCH_BLOCKS, self.sequence - first + 1)
        if count <= 0:
            return None
        size = HEADER_BYTES + count * (4 + BLOCK_BYTES)
        payload = memoryview(storage)[:size] if storage is not None else bytearray(size)
        payload[:HEADER_BYTES] = pack(HEADER, MAGIC, RATE, self.session, first, CHANNELS, count)
        offset = HEADER_BYTES
        for sequence in range(first, first + count):
            slot = (sequence - 1) % len(self.ring)
            payload[offset:offset + 4] = pack('<I', self.stamps[slot])
            offset += 4
            payload[offset:offset + BLOCK_BYTES] = self.ring[slot]
            offset += BLOCK_BYTES
        return payload
