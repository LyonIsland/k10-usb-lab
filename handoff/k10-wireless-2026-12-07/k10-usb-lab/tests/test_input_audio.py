import io
import struct
import unittest
import wave

from apps.sensor_lab.audio import BATCH_BLOCKS, BLOCK_BYTES, CHANNELS, HEADER, MAGIC, RATE, RING_BLOCKS, StereoCapture
from input_audio_receiver import AudioReceiver, decode


class AudioProtocolTests(unittest.TestCase):
    def test_two_stream_blocks_decode_and_make_valid_stereo_wav(self):
        samples = struct.pack('<hh', -500, 1300) * (BLOCK_BYTES // 4)
        body = (struct.pack(HEADER, MAGIC, RATE, 42, 4, CHANNELS, 2)
                + struct.pack('<I', 1000) + samples + struct.pack('<I', 1064) + samples)
        session, frames = decode(body)
        self.assertEqual(session, 42)
        self.assertEqual([frame[0] for frame in frames], [4, 5])
        receiver = AudioReceiver('192.168.0.254', 'local')
        receiver.record(session, frames, 10)
        self.assertEqual(receiver.status()['peak'], [500, 1300])
        self.assertEqual(receiver.status()['max_capture_gap_ms'], 64)
        self.assertEqual(receiver.status()['max_adjacent_capture_gap_ms'], 64)
        with wave.open(io.BytesIO(receiver.wav()), 'rb') as audio:
            self.assertEqual((audio.getnchannels(), audio.getframerate(), audio.getsampwidth()), (2, 16000, 2))
            self.assertEqual(audio.readframes(2048), samples * 2)
        with self.assertRaisesRegex(ValueError, 'payload size'):
            decode(body[:-1])

    def test_sequence_gap_is_counted(self):
        receiver = AudioReceiver('192.168.0.254', 'local')
        payload = b'\x00' * BLOCK_BYTES
        receiver.record(17, [(1, 110, payload)], 20)
        receiver.record(17, [(4, 305, payload)], 20.3)
        self.assertEqual(receiver.status()['missing_blocks'], 2)
        self.assertEqual(receiver.status()['max_capture_gap_ms'], 195)
        self.assertEqual(receiver.status()['max_adjacent_capture_gap_ms'], 0)

    def test_fetch_catches_up_in_a_bounded_batch(self):
        source = StereoCapture.__new__(StereoCapture)
        source.session = 9
        source.ring = [memoryview(bytes([slot]) * BLOCK_BYTES) for slot in range(RING_BLOCKS + 1)]
        source.stamps = [slot * 64 for slot in range(RING_BLOCKS + 1)]
        source.sequence = 5 + BATCH_BLOCKS
        session, frames = decode(source.fetch(4))
        self.assertEqual(session, 9)
        self.assertEqual([frame[0] for frame in frames], list(range(5, 5 + BATCH_BLOCKS)))
        self.assertEqual(frames[0][2][0], 4)
        _, partial = decode(source.fetch(source.sequence - 1))
        self.assertEqual([frame[0] for frame in partial], [source.sequence])
        self.assertIsNone(source.fetch(source.sequence))
        source.sequence = RING_BLOCKS + 5
        _, expired = decode(source.fetch(0))
        self.assertEqual(expired[0][0], 6)
