"""Report sound amplitude only. No captured audio is stored or sent."""
import time
from struct import unpack_from

block = bytearray(1024)
mic = None
next_sample = None
left_peak = right_peak = 0
left_max = right_max = 0
reads = 0
zeros = 0


def start(board):
    global mic, next_sample
    from k10_base import Mic
    mic = Mic(bits=32, channels=2)
    mic.reinit(bits=32, channels=2)
    next_sample = time.ticks_ms()


def tick(board, now):
    global next_sample, left_peak, right_peak, left_max, right_max, reads, zeros
    if time.ticks_diff(now, next_sample) < 0:
        return
    next_sample = time.ticks_add(now, 100)
    n = mic.i2s.readinto(block)
    if not n:
        return
    reads += 1
    left_peak = right_peak = 0
    for offset in range(0, n - 7, 8):
        l, r = unpack_from('<ii', block, offset)
        left_peak = max(left_peak, abs(l >> 16))
        right_peak = max(right_peak, abs(r >> 16))
    zeros += left_peak == 0 and right_peak == 0
    left_max = max(left_max, left_peak)
    right_max = max(right_max, right_peak)


def status():
    return {'scenario': 'mic-metrics', 'reads': reads, 'zero_reads': zeros,
            'peaks': [left_peak, right_peak], 'max_peaks': [left_max, right_max]}
