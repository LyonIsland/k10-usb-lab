"""Bounded stereo PCM capture for K10 A Dev and Run apps."""

from struct import pack, unpack, unpack_from
import time

RATE = 16000
CHANNELS = 2
BLOCK_BYTES = 4096
RING_BLOCKS = 48
BATCH_BLOCKS = 6
HEADER = '<4sIIIHH'
MAGIC = b'K10A'
SAMPLES_PER_BLOCK = BLOCK_BYTES // (CHANNELS * 2)


class StereoCapture:
    def __init__(self):
        from k10_base import Mic
        from os import urandom
        self.session = unpack('<I', urandom(4))[0] or 1
        self.mic = Mic(bits=16, channels=CHANNELS)
        self.mic.reinit(bits=16, channels=CHANNELS)
        self.buffer = bytearray(BLOCK_BYTES)
        self.completed = False
        self.blocks = []
        self.sequence = 0
        self.started = time.ticks_ms()
        self.captured_at = None
        self.max_interval_ms = 0
        self.peak = [0, 0]
        self.max_peak = [0, 0]
        self.mic.i2s.irq(self.on_block)
        self.mic.i2s.readinto(self.buffer)

    def on_block(self, _):
        self.completed = True

    def collect(self, now):
        if not self.completed:
            return False
        data = bytes(self.buffer)
        self.completed = False
        self.mic.i2s.readinto(self.buffer)
        if self.captured_at is not None:
            self.max_interval_ms = max(self.max_interval_ms, time.ticks_diff(now, self.captured_at))
        self.captured_at = now
        self.sequence += 1
        self.blocks.append((self.sequence, now, data))
        if len(self.blocks) > RING_BLOCKS:
            self.blocks.pop(0)
        # A downsampled diagnostic peak suffices for observing acoustic changes.
        peaks = [0, 0]
        for offset in range(0, BLOCK_BYTES, 16):
            left, right = unpack_from('<hh', data, offset)
            peaks[0] = max(peaks[0], abs(left))
            peaks[1] = max(peaks[1], abs(right))
        self.peak = peaks
        self.max_peak = [max(a, b) for a, b in zip(self.max_peak, peaks)]
        return True

    def status(self):
        elapsed = time.ticks_diff(self.captured_at, self.started) if self.captured_at is not None else 0
        return {'blocks': self.sequence, 'elapsed_ms': elapsed, 'max_interval_ms': self.max_interval_ms}

    def fetch(self, after):
        # Batch enough blocks to catch up after a slow HTTP round trip.
        selected = []
        for item in self.blocks:
            if item[0] > after:
                selected.append(item)
                if len(selected) == BATCH_BLOCKS:
                    break
        if not selected:
            return None
        parts = [pack(HEADER, MAGIC, RATE, self.session, selected[0][0], CHANNELS, len(selected))]
        for _, ticks_ms, pcm in selected:
            parts.append(pack('<I', ticks_ms))
            parts.append(pcm)
        return b''.join(parts)
