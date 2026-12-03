from types import SimpleNamespace
import unittest
from unittest.mock import patch

import continue_ota_on_connect as continuation


class ContinuationTests(unittest.TestCase):
    def test_only_exact_authorized_usb_identity_is_selected(self):
        foreign = SimpleNamespace(vid=0x303A, pid=0x1001, serial_number='00:11:22:33:44:55', device='COM9')
        expected = SimpleNamespace(vid=0x303A, pid=0x1001, serial_number='DC:B4:D9:2B:4D:34', device='COM6')
        with patch.object(continuation, 'comports', return_value=[foreign]):
            self.assertIsNone(continuation.board_port())
        with patch.object(continuation, 'comports', return_value=[foreign, expected]):
            self.assertEqual(continuation.board_port(), 'COM6')

    def test_expiry_restores_console_without_installing(self):
        with patch('sys.argv', ['continue', '--hours', '1']), \
                patch.object(continuation.time, 'time', side_effect=[0, 3601]), \
                patch.object(continuation, 'console_action', return_value={'port': 'COM6'}) as control, \
                patch.object(continuation, 'write_state') as state, \
                patch.object(continuation, 'install') as install:
            self.assertEqual(continuation.main(), 2)
            self.assertEqual([c.args[0] for c in control.call_args_list], ['pause', 'resume'])
            self.assertEqual(state.call_args.args[0], 'expired')
            install.assert_not_called()

    def test_no_boot_ready_means_no_writes(self):
        events = []
        def control(action):
            events.append(action)
            return {'port': 'COM6'}
        def attached():
            events.append('detect')
            return 'COM6'
        def listen(*args):
            events.append('listen')
            raise TimeoutError('No ready event')
        with patch('sys.argv', ['continue']), \
                patch.object(continuation, 'console_action', side_effect=control), \
                patch.object(continuation, 'board_port', side_effect=attached), \
                patch.object(continuation, 'wait_ready', side_effect=listen), \
                patch.object(continuation, 'write_state') as state, \
                patch.object(continuation, 'install') as install:
            self.assertEqual(continuation.main(), 1)
            self.assertEqual(events, ['pause', 'detect', 'listen', 'resume'])
            self.assertEqual(state.call_args.args[0], 'failed')
            install.assert_not_called()
