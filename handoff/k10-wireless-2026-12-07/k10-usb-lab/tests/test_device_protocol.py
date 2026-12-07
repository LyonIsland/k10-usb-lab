import importlib.util
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class DeviceProtocol(unittest.TestCase):
    def run_device(self, incoming):
        stream = io.StringIO(incoming)
        messages, calls = [], []
        ticks = []
        class Poll:
            def register(self, *args):
                pass
            def poll(self, timeout):
                if stream.tell() >= len(incoming):
                    raise KeyboardInterrupt()
                return [(0, 1)]
        modules = {'machine': SimpleNamespace(),
                   'uselect': SimpleNamespace(poll=Poll, POLLIN=1),
                   'forme_k10': SimpleNamespace(emit=messages.append)}
        with patch.dict(sys.modules, modules), patch('sys.stdin', stream):
            path = Path(__file__).resolve().parents[1] / 'device/lab_support.py'
            spec = importlib.util.spec_from_file_location('device_under_test', path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.mute = Mock(return_value=True)
            board = SimpleNamespace(tick=lambda: ticks.append(1), call=lambda r: calls.append(r) or {'ok': 1})
            with self.assertRaises(KeyboardInterrupt):
                module.run_board(board)
            module.mute.assert_called_once()
        return messages, calls, ticks

    def test_receives_request_in_bounded_batch(self):
        messages, calls, ticks = self.run_device('{"id":"a","method":"lab_status","params":{}}\n')
        self.assertEqual(len(calls), 1)
        self.assertEqual(messages[-1]['id'], 'a')
        self.assertTrue(messages[-1]['ok'])
        self.assertLessEqual(len(ticks), 2)

    def test_malformed_and_oversized_packets_resynchronize(self):
        messages, calls, ticks = self.run_device('[]\n' + 'x' * 8200 + '\n{"id":"b"}\n')
        self.assertEqual(calls, [{'id': 'b'}])
        self.assertFalse(messages[1]['ok'])
        self.assertEqual(messages[-1]['id'], 'b')
        self.assertGreater(len(ticks), 60)
