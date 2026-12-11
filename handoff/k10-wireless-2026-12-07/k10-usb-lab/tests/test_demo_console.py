import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from demo_console import DemoConsole, board_address, make_jpeg_package


class DemoConsoleTests(unittest.TestCase):
    def test_board_address_is_lan_ipv4(self):
        self.assertEqual(board_address('http：//192.168.0.254/'), '192.168.0.254')
        for bad in ('8.8.8.8', 'localhost', '127.0.0.1', '192.168.0.254:80', None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                board_address(bad)

    def test_b_reads_the_running_version_without_enabling_ota(self):
        demo = DemoConsole('192.168.0.254')
        demo.confirmed = {'version': 'demo-v1', 'profile': 'controls'}
        demo.ota = {'core_ready': True, 'core_integrity': True}
        payload = {'boot_mode': 'run', 'running_version': 'demo-v1', 'status': {'profile': 'controls'}}
        with patch('demo_console.http_get', return_value=(200, 'application/json', json.dumps(payload).encode(), 10)) as fetch:
            status = demo.snapshot()
        self.assertEqual(status['telemetry']['running_version'], status['confirmed']['version'])
        self.assertFalse(status['a_ready'])
        fetch.assert_called_once_with('192.168.0.254', '/sensor-lab/state', timeout=2.5)
        with self.assertRaises(RuntimeError):
            demo.submit('/api/demo/deploy', {'profile': 'controls'})

    def test_deploy_confirms_the_selected_preset_on_the_board(self):
        demo = DemoConsole('192.168.0.254')
        demo.ota = {'core_integrity': True}
        with TemporaryDirectory() as folder, patch('demo_console.ROOT', Path(folder)), \
                patch('demo_console.make_package', return_value={}) as pack, \
                patch('demo_console.Client') as client:
            client.return_value.deploy.return_value = {'after': {'running_version': 'demo-v2'}}
            demo.deploy(demo.host, 'controls')
        pack.assert_called_once()
        self.assertEqual(pack.call_args.args[0], 'controls')
        client.return_value.deploy.assert_called_once()
        self.assertEqual(demo.confirmed, {'version': 'demo-v2', 'profile': 'controls'})
        self.assertEqual(demo.job['phase'], 'done')
        self.assertIsNone(demo.ota)

    def test_jpeg_preview_reads_board_version_in_run_mode(self):
        demo = DemoConsole('192.168.0.254')
        payload = {'scenario': 'jpeg-camera', 'mode': 'run', 'version': 'jpeg-motion-v1',
                   'frames': 12, 'sent': 11, 'width': 96, 'height': 96}
        with patch('demo_console.http_get', side_effect=[
            (404, 'application/json', b'{}', 5),
            (200, 'application/json', json.dumps(payload).encode(), 7),
        ]):
            state = demo.snapshot()
        self.assertFalse(state['a_ready'])
        self.assertEqual(state['telemetry']['jpeg'], payload)
        self.assertEqual(state['telemetry']['running_version'], 'jpeg-motion-v1')
        self.assertEqual(demo.telemetry_path, '/jpeg/status')

    def test_detail_package_uses_the_drivers_portrait_scanlines(self):
        with TemporaryDirectory() as folder:
            package = make_jpeg_package(Path(folder), 'test', 'detail')
            values = {}
            exec((Path(folder) / 'source/settings.py').read_text(), values)
        self.assertEqual(package['manifest']['version'], 'jpeg-detail-test')
        self.assertEqual((values['FRAME_SIZE'], values['WIDTH'], values['HEIGHT']),
                         ('FRAME_QVGA', 240, 320))

    def test_jpeg_verification_retries_a_connection_reset(self):
        demo = DemoConsole('192.168.0.254')
        good = {'frames': 23, 'after': {'errors': 0, 'width': 96, 'height': 96}}
        with patch('demo_console.time.sleep'), patch('demo_console.measure_jpeg', side_effect=[
            ConnectionResetError(), good,
        ]) as measure:
            self.assertEqual(demo.verify_jpeg(object()), good)
        self.assertEqual(measure.call_count, 2)
