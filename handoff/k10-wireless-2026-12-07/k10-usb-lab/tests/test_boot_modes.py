import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class BootModeTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / 'firmware/main.py'
        tree = ast.parse(path.read_text(encoding='utf8'))
        chooser = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ModeInput')
        selector = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'SelectorBoard')
        token_table = next(node for node in tree.body if isinstance(node, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id == '_mode_tokens' for target in node.targets))
        take_mode = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'take_mode')
        self.bus = Mock()
        scope = {'panel_i2c': lambda: self.bus, '_startup_watchdog': Mock(),
                 'time': SimpleNamespace(ticks_ms=lambda: 0, ticks_diff=lambda a, b: a - b, ticks_add=lambda a, b: a + b)}
        exec(compile(ast.Module(body=[chooser, selector, token_table, take_mode], type_ignores=[]), str(path), 'exec'), scope)
        self.chooser_type = scope['ModeInput']
        self.selector_type = scope['SelectorBoard']
        self.take_mode = scope['take_mode']

    def choose_from(self, samples):
        chooser = self.chooser_type()
        for buttons in samples:
            selected = chooser.sample(buttons)
            if selected is not None:
                return selected
        self.fail('No mode selected')

    def test_a_and_b_enter_different_modes(self):
        self.assertEqual(self.choose_from([(1, 1)] * 5 + [(0, 1)] * 4), 'development')
        self.assertEqual(self.choose_from([(1, 1)] * 5 + [(1, 0)] * 4), 'run')

    def test_short_press_and_chord_do_not_select_a_mode(self):
        readings = [(0, 1)] * 3 + [(0, 0)] + [(0, 1)] * 8 + [(1, 1)] * 4 + [(1, 0)] * 4
        self.assertEqual(self.choose_from(readings), 'run')

    def test_handoff_is_consumed_once_and_preserves_unrelated_rtc_data(self):
        rtc = Mock()
        rtc.memory.side_effect = [b'K10:development', None, b'']
        self.assertEqual(self.take_mode(rtc), 'development')
        rtc.memory.assert_any_call(b'')
        self.assertIsNone(self.take_mode(rtc))
        rtc.reset_mock()
        rtc.memory.side_effect = None
        rtc.memory.return_value = b'app state'
        self.assertIsNone(self.take_mode(rtc))
        rtc.memory.assert_called_once_with()

    def test_ota_restart_token_is_distinct_from_physical_a(self):
        rtc = Mock()
        rtc.memory.return_value = b'K10:development-resume'
        self.assertEqual(self.take_mode(rtc), 'development-resume')
        self.assertEqual(self.choose_from([(0, 1)] * 4), 'development')

    def test_selector_reads_the_expander_pins_without_changing_other_pin_directions(self):
        # Board mapping is A on P1.4 and B on P0.2, both active low.
        self.bus.readfrom_mem.side_effect = [bytes([0x80, 0x20]), bytes([0x04, 0x00]), bytes([0x00, 0x10])]
        selector = self.selector_type()
        self.bus.writeto_mem.assert_called_once_with(0x20, 0x06, bytes([0x84, 0x30]))
        selector.tick()
        self.assertEqual(selector.buttons, (0, 1))
        selector.next_read = 0
        selector.tick()
        self.assertEqual(selector.buttons, (1, 0))
