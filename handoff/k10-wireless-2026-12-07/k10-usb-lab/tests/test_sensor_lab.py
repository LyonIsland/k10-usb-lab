from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from validate_sensor_lab import ALL_PROFILES, audio_gate, make_package, missing_media_prerequisite

with patch.dict(sys.modules, {'machine': SimpleNamespace(I2C=object, Pin=object),
                              'project_program': SimpleNamespace(camera_dma_largest=lambda: 0)}):
    from apps.sensor_lab import app, inputs


class SensorMathTests(unittest.TestCase):
    def test_aht20_crc_and_shared_sample(self):
        # Status + 50% RH and 25 °C packed into two consecutive 20-bit words.
        body = bytes((0x08, 0x80, 0, 0x06, 0, 0))
        frame = body + bytes((inputs.crc8(body),))
        self.assertEqual(inputs.climate_values(frame), (25.0, 50.0))
        for corrupt in (frame[:6], frame[:-1] + bytes((frame[-1] ^ 1,)), bytes((0x88,)) + frame[1:]):
            with self.assertRaises(ValueError):
                inputs.climate_values(corrupt)

    def test_signed_vendor_acceleration_and_light_ranges(self):
        self.assertEqual(inputs.accel_values(bytes.fromhex('0001f0ff0080')), [16, -1, -2048])
        self.assertEqual(inputs.light_value(bytes(4)), 0)
        self.assertGreater(inputs.light_value(bytes((0, 0, 64, 0))), 0)

    def test_slow_climate_conversion_has_a_bounded_retry(self):
        lab = app.SensorLab.__new__(app.SensorLab)
        lab.aht_due, lab.aht_deadline = 90, 260
        lab.inputs = SimpleNamespace(climate=Mock(side_effect=[inputs.ClimateBusy(), (23, 50)]))
        lab.save, lab.error = Mock(), Mock()
        with patch.object(app.time, 'ticks_diff', lambda a, b: a - b, create=True), \
                patch.object(app.time, 'ticks_add', lambda a, b: a + b, create=True):
            lab.poll_climate(90)
            self.assertEqual(lab.aht_due, 115)
            lab.poll_climate(115)
            lab.save.assert_called_once_with('climate', (23, 50))
            lab.error.assert_not_called()
            self.assertIsNone(lab.aht_due)

    def test_button_bounce_and_chord(self):
        event = Mock()
        lab = SimpleNamespace(buttons=(0, 0), candidate=(0, 0), pause=False, manual=False, event=event)
        keys = lambda state, stamp: app.SensorLab.update_keys(lab, state, stamp)
        keys((1, 0), 10)
        keys((0, 0), 20)
        self.assertFalse(lab.pause)
        keys((1, 0), 30)
        keys((1, 0), 40)
        self.assertTrue(lab.pause)
        keys((1, 1), 50)
        keys((1, 1), 60)
        self.assertFalse(lab.pause)
        self.assertFalse(lab.manual)
        event.assert_any_call('A', 1, 40)
        event.assert_any_call('B', 1, 60)


class PackageTests(unittest.TestCase):
    def test_media_startup_trace_is_tagged_and_bounded(self):
        lab = app.SensorLab.__new__(app.SensorLab)
        lab.media_probe, lab.trace_lines = True, 0
        lab.audio_error = None
        lab.timing = {}
        lab.last_tick_phase = ('camera_init', 12400)
        with tempfile.TemporaryDirectory() as parent:
            path = Path(parent) / 'startup.trace'
            with patch.object(app, 'TRACE_PATH', path), patch.object(app, 'MEDIA_TRACE', 'run-123'), \
                    patch.object(app, 'camera_dma_largest', return_value=11264), patch('builtins.print'), \
                    patch.object(app.time, 'ticks_us', side_effect=range(100), create=True), \
                    patch.object(app.time, 'ticks_diff', lambda a, b: a - b, create=True):
                for idx in range(20):
                    lab.media_log('checkpoint-%d' % idx)
            lines = path.read_text().splitlines()
            self.assertEqual(lines[:2], ['run-123', 'checkpoint-0 11264B 12ms '])
            self.assertEqual(len(lines), 12)

    def test_media_load_advances_only_after_the_preceding_stage_passes(self):
        self.assertIsNone(missing_media_prerequisite('microphone', set()))
        self.assertIsNotNone(missing_media_prerequisite('audio_camera', set()))
        self.assertIsNone(missing_media_prerequisite('audio_camera', {'microphone'}))
        self.assertIsNotNone(missing_media_prerequisite('audio_camera_inputs', {'microphone'}))
        self.assertIsNone(missing_media_prerequisite('audio_camera_inputs', {'microphone', 'audio_camera'}))

    def test_media_gate_requires_board_coverage_and_additional_camera_frames(self):
        checks = {name: True for name in ('continued_polling', 'all_inputs_advanced', 'values_in_hardware_ranges',
                                          'no_new_sensor_errors', 'audio_continuity', 'stereo_pcm_on_host')}
        self.assertFalse(audio_gate({'checks': checks}, False))
        checks['board_audio_continuity'] = True
        self.assertTrue(audio_gate({'checks': checks}, False))
        self.assertFalse(audio_gate({'checks': checks}, True))
        checks['fresh_frame_path'] = True
        self.assertTrue(audio_gate({'checks': checks}, True))

    def test_closed_audio_socket_returns_its_buffer_to_the_pool(self):
        client = Mock()
        client.send.side_effect = [3, OSError('disconnected')]
        instrumentation = SimpleNamespace(audio_buffers=[], record=Mock())
        storage = bytearray(16)
        with patch.object(app.time, 'ticks_us', side_effect=range(10), create=True), \
                patch.object(app.time, 'ticks_diff', lambda a, b: a - b, create=True):
            conn = app.MeasuredSocket(client, instrumentation, 'audio', (b'123', b'456'), storage)
            self.assertEqual(conn.send(b'123'), 3)
            with self.assertRaises(OSError):
                conn.send(b'456')
            conn.close()
        self.assertEqual(instrumentation.audio_buffers, [storage])
        self.assertEqual([record.args[0] for record in instrumentation.record.call_args_list],
                         ['audio_send', 'audio_send'])

    def test_first_tick_keeps_the_installed_ota_route(self):
        ota_route = Mock()
        lab = app.SensorLab.__new__(app.SensorLab)
        lab.web = SimpleNamespace(route=ota_route)
        lab.original_route = None
        lab.enabled = ()
        lab.mic = lab.camera = None
        lab.video_stream = None
        lab.poll_ms = 0
        lab.media_probe = False
        lab.next_poll = 1
        with patch.object(app.time, 'ticks_diff', lambda a, b: a - b, create=True):
            lab.tick(0)
            lab.tick(0)
        client = {'parsed': (b'GET', b'/dev/ota/status', {}, b'')}
        lab.web.route(client)
        ota_route.assert_called_once_with(client)

    def test_each_profile_fits_current_ota_protocol(self):
        with tempfile.TemporaryDirectory() as parent:
            for profile in ALL_PROFILES:
                folder = Path(parent) / profile
                folder.mkdir()
                package = make_package(profile, folder, '20261207T024500-123')
                self.assertLessEqual(len(package['manifest']['version']), 40)
                self.assertEqual((folder / 'source/settings.py').read_text().splitlines()[0], f'PROFILE = {profile!r}')
                self.assertTrue((folder / 'package.json').exists())
