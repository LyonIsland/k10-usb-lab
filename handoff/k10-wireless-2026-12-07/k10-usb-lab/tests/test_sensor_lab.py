from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from validate_sensor_lab import ALL_PROFILES, make_package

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
    def test_first_tick_keeps_the_installed_ota_route(self):
        ota_route = Mock()
        lab = app.SensorLab.__new__(app.SensorLab)
        lab.web = SimpleNamespace(route=ota_route)
        lab.original_route = None
        lab.enabled = ()
        lab.mic = lab.camera = None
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
