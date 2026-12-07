import ast
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class DisplayFrameTests(unittest.TestCase):
    def method(self, name='display_rgb565'):
        path = Path(__file__).resolve().parents[1] / 'firmware/main.py'
        tree = ast.parse(path.read_text(encoding='utf8'))
        board = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'ProjectBoard')
        method = next(n for n in board.body if isinstance(n, ast.FunctionDef) and n.name == name)
        scope = {'time': SimpleNamespace(ticks_ms=lambda: 1000, ticks_us=lambda: 1000, ticks_diff=lambda a, b: a - b)}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), scope)
        return scope[name]

    def test_swap_receives_pixels_and_never_modifies_source_frame(self):
        source = bytearray(b'\x12\x34' * (240 * 320))
        screen = Mock()
        board = SimpleNamespace(screen=lambda: screen, raise_screen_layer=Mock())
        image = Mock()
        lv = SimpleNamespace(image=Mock(return_value=image), screen_active=Mock(),
                             image_dsc_t=lambda config: config, COLOR_FORMAT=SimpleNamespace(RGB565=1))
        def swap(buffer, pixels):
            self.assertEqual(pixels, 240 * 320)
            self.assertEqual(len(buffer), pixels * 2)
            buffer[0], buffer[1] = buffer[1], buffer[0]
        lv.draw_sw_rgb565_swap = swap
        with patch.dict(sys.modules, {'lvgl': lv}):
            self.method()(board, source, True)
            first_buffer = board._safe_display_buf
            self.method()(board, source)
        self.assertEqual(source[:2], b'\x12\x34')
        self.assertEqual(board._safe_display_buf[:2], b'\x34\x12')
        self.assertIs(board._safe_image_dsc['data'], first_buffer)
        self.assertIs(board._safe_display_buf, first_buffer)
        self.assertIs(board.display_image, first_buffer)
        lv.image.assert_called_once()
        self.assertEqual(image.invalidate.call_count, 2)
        board.raise_screen_layer.assert_called_once_with('image')

    def test_incomplete_frame_is_rejected_before_display_access(self):
        board = SimpleNamespace(screen=Mock())
        with self.assertRaises(ValueError):
            self.method()(board, b'\x00' * 38400)
        board.screen.assert_not_called()

    def test_camera_only_invalidates_native_frame_and_generic_frame_can_replace_it(self):
        canvas = bytearray(240 * 320 * 2)
        frame = bytes(b'\x12\x34' * (160 * 120))
        state = SimpleNamespace(camera=SimpleNamespace(screen_frame=canvas), latest=frame)
        board = SimpleNamespace(screen=Mock(), _camera_web=state)
        image = Mock()
        lv = SimpleNamespace(image=Mock(return_value=image), screen_active=Mock(),
                             image_dsc_t=lambda config: config, COLOR_FORMAT=SimpleNamespace(RGB565=1),
                             draw_sw_rgb565_swap=Mock())
        with patch.dict(sys.modules, {'lvgl': lv}):
            display = self.method()
            display(board, canvas)
            self.assertEqual(len(board._safe_display_buf), 38400)
            lv.draw_sw_rgb565_swap.assert_called_with(board._safe_display_buf, 19200)
            image.set_pos.assert_called_with(40, 100)
            self.assertEqual(board._safe_image_dsc['header']['w'], 160)
            old = board._safe_display_buf
            display(board, canvas)
            self.assertEqual(image.invalidate.call_count, 1)
            display(board, bytes(canvas))
            self.assertIsNot(board._safe_display_buf, old)
            self.assertEqual(len(board._safe_display_buf), 153600)
            image.set_pos.assert_called_with(0, 0)
            self.assertEqual(frame[:2], b'\x12\x34')

    def test_native_preview_needs_no_padded_canvas_and_can_be_disabled(self):
        frame = bytes(38400)
        board = SimpleNamespace(screen=Mock(), camera_display_enabled=False)
        lv = SimpleNamespace(image=Mock(), screen_active=Mock())
        with patch.dict(sys.modules, {'lvgl': lv}):
            self.method()(board, frame, _camera_frame=True)
        lv.image.assert_not_called()

    def test_failed_capture_restores_screen_ownership(self):
        state = SimpleNamespace(screen_owned=True, frame_at=0)
        board = SimpleNamespace(_camera_web=state, _capture_original=Mock(side_effect=OSError('camera failed')))
        with self.assertRaises(OSError):
            self.method('_sample_camera')(board)
        self.assertTrue(state.screen_owned)

    def test_live_capture_uses_native_frame_without_full_canvas_expansion(self):
        state = SimpleNamespace(screen_owned=True, frame_at=0, latest=None, first_frame=True, original_raise=Mock())
        frame = bytes(38400)
        def capture():
            self.assertFalse(state.screen_owned)
            state.latest, state.frame_at = frame, 100
        board = SimpleNamespace(_camera_web=state, _capture_original=capture,
                                camera_frames=0, camera_display_enabled=True, display_rgb565=Mock())
        self.method('_sample_camera')(board)
        board.display_rgb565.assert_called_once_with(frame, _camera_frame=True)
        self.assertTrue(state.screen_owned)
        self.assertEqual(board.camera_frames, 1)
        self.assertFalse(state.first_frame)
