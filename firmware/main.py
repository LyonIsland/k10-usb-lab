"""K10 startup chooser, Wi-Fi development mode and offline run mode."""
import json
import machine
import time

import lab_support
from forme_k10 import Board, emit


def panel_i2c():
    return machine.I2C(0, scl=machine.Pin(48), sda=machine.Pin(47), freq=100000)


def silence_speaker():
    # Access only the expander. Importing k10_base starts a sensor timer.
    bus = panel_i2c()
    value = bus.readfrom_mem(0x20, 0x03, 1)[0]
    if value & 0x80:
        bus.writeto_mem(0x20, 0x03, bytes([value & 0x7f]))
    return not bool(bus.readfrom_mem(0x20, 0x03, 1)[0] & 0x80)


def make_display(factory, **kwargs):
    pin = machine.Pin
    spi = machine.SoftSPI(baudrate=20000000, sck=pin(12), mosi=pin(21), miso=pin(13))
    pin(13, pin.OUT)
    display = factory(spi=spi, **kwargs)
    bus = panel_i2c()
    config = bus.readfrom_mem(0x20, 0x06, 1)[0]
    bus.writeto_mem(0x20, 0x06, bytes([config & 0xfe]))
    value = bus.readfrom_mem(0x20, 0x02, 1)[0]
    bus.writeto_mem(0x20, 0x02, bytes([value | 1]))
    return display


class ModeInput:
    # K10's physical buttons are active low.
    # A chord is ignored until both keys are released.
    def __init__(self):
        self.previous = None
        self.stable = 0
        self.chord = False

    def sample(self, buttons):
        if buttons == (0, 0):
            self.chord = True
        if buttons != self.previous:
            self.previous, self.stable = buttons, 1
        else:
            self.stable += 1
        if self.stable < 4:
            return None
        if buttons == (1, 1):
            self.chord = False
        elif not self.chord:
            if buttons == (0, 1):
                return 'development'
            if buttons == (1, 0):
                return 'run'
        return None


def make_menu():
    from ili9xxx import Ili9341_hw
    import framebuf
    display = make_display(Ili9341_hw, cs=14, dc=13, rot=2)
    display.clear(0)
    # A small synchronous text strip avoids LVGL timers during key selection.
    width = 224
    strip = bytearray(width * 16 * 2)
    pixels = framebuf.FrameBuffer(strip, width, 16, framebuf.RGB565)
    glyphs = framebuf.FrameBuffer(bytearray(width // 2), width // 2, 8, framebuf.MONO_HLSB)
    for y, text in ((40, 'SELECT MODE'), (100, 'A  DEVELOPMENT'), (150, 'B  RUN')):
        glyphs.fill(0)
        glyphs.text(text, 0, 0, 1)
        pixels.fill(0)
        for row in range(8):
            for column in range(width // 2):
                if glyphs.pixel(column, row):
                    pixels.fill_rect(column * 2, row * 2, 2, 2, 0xffff)
        display.blit(8, y, width, 16, strip)
    return display


def make_development_screen():
    from ili9xxx import Ili9341
    import lvgl as lv
    display = make_display(Ili9341, cs=14, dc=13, rot=2, doublebuffer=False, factor=64)
    root = lv.screen_active()
    root.set_style_bg_color(lv.color_hex(0x101b2b), 0)
    label = lv.label(root)
    label.set_style_text_color(lv.color_hex(0xffffff), 0)
    label.set_width(204)
    label.set_pos(18, 45)
    label.set_text('DEVELOPMENT MODE\n\nStarting Wi-Fi setup...')
    return display, label


_mode_tokens = {b'K10:development': 'development', b'K10:run': 'run',
                b'K10:development-resume': 'development-resume'}


def take_mode(rtc):
    token = rtc.memory()
    mode = _mode_tokens.get(token)
    if mode is not None:
        rtc.memory(b'')
    return mode


class SelectorBoard:
    camera_ready = False
    preview = False
    ble_control = None
    asr_ready = False

    def __init__(self):
        self.bus = panel_i2c()
        # Vendor logical pins 5/A and 11/B map to expander IDs 64 and 52.
        # Configure XL9535 P1.4 and P0.2 as inputs, preserving other pins.
        config = self.bus.readfrom_mem(0x20, 0x06, 2)
        self.bus.writeto_mem(0x20, 0x06, bytes([config[0] | 0x04, config[1] | 0x10]))
        self.buttons = (1, 1)
        self.keys = ModeInput()
        self.next_read = time.ticks_ms()

    def tick(self):
        _startup_watchdog.feed()
        now = time.ticks_ms()
        if time.ticks_diff(now, self.next_read) >= 0:
            self.next_read = time.ticks_add(now, 15)
            ports = self.bus.readfrom_mem(0x20, 0x00, 2)
            self.buttons = ((ports[1] >> 4) & 1, (ports[0] >> 2) & 1)
            mode = self.keys.sample(self.buttons)
            if mode is not None:
                # Keep native LVGL state from the menu out of the selected mode.
                emit({'type': 'boot_key_confirmed', 'mode': mode})
                machine.RTC().memory(('K10:' + mode).encode())
                machine.reset()

    def call(self, request):
        method = request.get('method')
        if method in ('lab_status', 'probe'):
            report = lab_support.status(self, False)
            report.update(mode='select', boot='select', sensors_enabled=False)
            report['startup_buttons'] = {'a_pressed': not self.buttons[0], 'b_pressed': not self.buttons[1]}
            report['network']['wifi_enabled'] = False
            report['camera']['error'] = 'Press A for development or B to run'
            return report
        if method == 'sensors':
            return {}
        raise RuntimeError('Select a mode with the physical buttons first')


def wait_for_mode():
    emit({'type': 'boot_select', 'a': 'development', 'b': 'run'})
    serve_board(SelectorBoard())


def serve_board(board):
    while True:
        try:
            lab_support.run_board(board)
        except UnicodeError:
            # USB can deliver a truncated sequence after the host reconnects.
            # Reset the request parser and retain the selected mode and hardware.
            emit({'type': 'usb_receive_error', 'error': 'Invalid serial encoding; parser restarted'})


def _boot_memory(stage):
    print('@K10BOOT ' + json.dumps({'stage': stage, 'memory': lab_support.memory()}))
    _startup_watchdog.feed()


class DevelopmentBoard:
    camera_ready = False
    preview = False
    ble_control = None
    asr_ready = False
    lab_reset_at = None

    def __init__(self, mode='development'):
        import project_program
        self.mode = mode
        self.wifi_enabled = False
        self.display_label = None
        self.startup_ap = None
        state = project_program.CameraWeb(self)
        setup_page = project_program.SETUP_PAGE
        is_bytes = isinstance(setup_page, bytes)
        if is_bytes:
            setup_page = setup_page.decode('utf-8')
        setup_page = setup_page.replace(
            '<p><a href="/camera">查看摄像头</a></p>', '<p>开发模式 · 摄像头由当前应用控制</p>').replace(
            "局域网摄像头：http://'+d.ip+'/camera'", "局域网状态：http://'+d.ip+'/status'").replace(
            "address.href='http://'+d.ip+'/camera'", "address.href='http://'+d.ip+'/status'")
        project_program.SETUP_PAGE = setup_page.encode('utf-8') if is_bytes else setup_page
        self._camera_web = state
        self.default_overlay = state.overlay
        state.overlay = self.default_overlay
        state.camera_error = 'Camera is not enabled by the application'
        self.next_network = time.ticks_ms()
        self.overlay_enabled = False
        self.dev_runtime = None
        self.ota_error = None

    def start_network(self):
        self.wifi_enabled = True
        import network
        interface = getattr(network, 'AP_IF', None)
        if interface is None:
            interface = network.WLAN.IF_AP
        state = self._camera_web
        try:
            self.startup_ap = network.WLAN(interface)
            state.ap = self.startup_ap
        except Exception as error:
            state.ap_step = 'driver_failed'
            state.ap_error = state.describe_error(error, 'AP constructor')

    def start_ota(self, launch_app=True):
        try:
            from ota_runtime import Runtime
            self.dev_runtime = Runtime(self, development=self.mode == 'development', launch_app=launch_app)
        except Exception as error:
            # Provisioning and USB diagnostics must still work before OTA is installed.
            self.ota_error = str(error)
            emit({'type': 'development_ota_unavailable', 'error': self.ota_error})

    def restart_development(self):
        token = b'K10:development'
        if self.dev_runtime is not None and self.dev_runtime.launch_app:
            token = b'K10:development-resume'
        machine.RTC().memory(token)
        machine.reset()

    def raise_screen_layer(self, _):
        pass

    def camera_start(self, _):
        raise RuntimeError('Camera is not enabled by the application')

    def tick(self):
        _startup_watchdog.feed()
        now = time.ticks_ms()
        if self.lab_reset_at is not None and time.ticks_diff(now, self.lab_reset_at) >= 0:
            machine.reset()
        state = self._camera_web
        if time.ticks_diff(now, self.next_network) >= 0:
            self.next_network = time.ticks_add(now, 300)
            if self.wifi_enabled:
                state.maintain_portal(now)
                if state.portal_ready():
                    state.poll_network(now)
                    state.maintain_lan_http(now)
            if self.overlay_enabled:
                try:
                    if self.mode == 'run' and (not self.dev_runtime or not self.dev_runtime.app):
                        error = self.ota_error or (self.dev_runtime and self.dev_runtime.state.get('last_error'))
                        self.display_label.set_text('RUN MODE\n\n' + (error or 'NO CONFIRMED APP') + '\n\nReset and press A')
                    elif self.wifi_enabled or state.overlay is not self.default_overlay:
                        state.overlay()
                except Exception as error:
                    self.overlay_enabled = False
                    emit({'type': 'development_display_error', 'error': str(error)})
        state.serve(now)
        if self.dev_runtime is not None:
            self.dev_runtime.tick()

    def call(self, request):
        method = request.get('method')
        if method == 'lab_restart':
            self.lab_reset_at = time.ticks_add(time.ticks_ms(), 250)
            return {'scheduled': True}
        if method == 'sensors':
            return {}
        if method in ('probe', 'lab_status'):
            state = self._camera_web
            report = lab_support.status(self, False)
            report.update(mode=self.mode, boot=self.mode, sensors_enabled=False)
            report['ota'] = {'ready': self.mode == 'development' and self.dev_runtime is not None,
                             'error': self.ota_error}
            report['network'].update(wifi_enabled=self.wifi_enabled, ap_ip=state.ap_ip, wifi_state=state.wifi_state,
                                     ap_error=state.ap_error, lan_error=state.lan_error,
                                     http_error=state.http_error, network_error=state.network_error)
            return report
        if method == 'lab_gc':
            return lab_support.gc_test()
        if method == 'lab_benchmark':
            return lab_support.benchmark()
        raise RuntimeError('Unavailable in development mode')


class SilentSpeaker:
    def stop_music(self):
        silence_speaker()

    def deinit(self):
        silence_speaker()

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        raise RuntimeError('Speaker disabled by local silent firmware')


class DeferredAudio:
    def __init__(self, factory):
        self._factory = factory
        self._device = None

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        if self._device is None:
            self._device = self._factory()
        return getattr(self._device, name)


def load_peripherals():
    import k10_base
    from k10_base import _k10_base as native_devices
    speaker, mic = k10_base.Speaker, k10_base.Mic
    display_driver = native_devices.Ili9341
    def small_display_driver(**kwargs):
        kwargs.pop('spi').deinit()
        return make_display(display_driver, doublebuffer=False, factor=64, **kwargs)
    # The vendor module constructs both singletons at import time. Only these
    # two no-argument constructions need to be deferred in the camera build.
    try:
        k10_base.Speaker = SilentSpeaker
        k10_base.Mic = lambda: DeferredAudio(mic)
        native_devices.Ili9341 = small_display_driver
        import unihiker_k10
        from unihiker_k10 import _unihiker_k10 as devices
    finally:
        k10_base.Speaker, k10_base.Mic = speaker, mic
        native_devices.Ili9341 = display_driver
    # Preserve the public constructors for callers requesting a new device.
    devices.Speaker, devices.Mic = SilentSpeaker, mic
    unihiker_k10.Speaker, unihiker_k10.Mic = SilentSpeaker, mic
    silence_speaker()

class ProjectBoard(Board):
    def display_rgb565(self, data, raise_layer=False, _camera_frame=False):
        expected = 160 * 120 * 2 if _camera_frame else 240 * 320 * 2
        if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) != expected:
            raise ValueError('Expected a complete RGB565 display frame')
        import lvgl as lv
        self.screen()
        width, height, x, y = 240, 320, 0, 0
        state = getattr(self, '_camera_web', None)
        if _camera_frame or (state is not None and getattr(state.camera, 'screen_frame', None) is data and state.latest is not None):
            if not getattr(self, 'camera_display_enabled', True):
                return
            now = time.ticks_ms()
            last = getattr(self, '_camera_display_at', None)
            if last is not None and time.ticks_diff(now, last) < getattr(self, 'camera_display_interval_ms', 2000):
                return
            self._camera_display_at = now
            # Only invalidate the camera pixels; the padded canvas is static.
            if not _camera_frame:
                data = state.latest
            width, height, x, y = 160, 120, 40, 100
        # Avoid the byte-count/pixel-count mismatch in the vendor public helper.
        # Keep HTTP pixels untouched and retain descriptors across LVGL callbacks.
        previous = (getattr(self, '_safe_display_buf', None), getattr(self, '_safe_image_dsc', None))
        if not hasattr(self, '_safe_image'):
            self._safe_image = lv.image(lv.screen_active())
        if previous[0] is None or len(previous[0]) != len(data):
            self._safe_display_buf = bytearray(len(data))
            self._safe_image_dsc = lv.image_dsc_t(dict(
                header=dict(cf=lv.COLOR_FORMAT.RGB565, w=width, h=height),
                data_size=len(data), data=self._safe_display_buf))
            self._safe_image.set_pos(x, y)
        self._safe_display_buf[:] = data
        lv.draw_sw_rgb565_swap(self._safe_display_buf, len(data) // 2)
        self._safe_image.set_src(self._safe_image_dsc)
        self._safe_image.invalidate()
        self.display_image = self._safe_display_buf
        if raise_layer:
            self.raise_screen_layer('image')

    def call(self, request):
        if request.get('method') in ('audio_play', 'tts', 'asr_start'):
            raise RuntimeError('Audio output disabled by local silent firmware')
        name = request.get('method')
        if name == 'lab_display':
            params = request.get('params', {})
            enabled = params.get('enabled', self.camera_display_enabled)
            interval = params.get('interval_ms', self.camera_display_interval_ms)
            if not isinstance(enabled, bool) or type(interval) is not int or interval not in (1000, 2000, 5000):
                raise ValueError('Expected enabled boolean and interval_ms 1000, 2000 or 5000')
            self.camera_display_enabled = enabled
            self.camera_display_interval_ms = interval
            return {'enabled': enabled, 'interval_ms': interval}
        if name == 'wifi_connect':
            raise RuntimeError('Wi-Fi is enabled only in development mode')
        if name == 'lab_restart':
            self.lab_reset_at = time.ticks_add(time.ticks_ms(), 1000)
            return {'scheduled': True}
        if name in ('lab_status', 'lab_gc', 'lab_benchmark'):
            import lab_support
            if name == 'lab_status':
                result = lab_support.status(self, True)
                result.update(mode='run', sensors_enabled=True)
                result['network']['wifi_enabled'] = False
                result['camera'].update(frames=self.camera_frames, capture_last_us=self.camera_capture_us,
                                        display_interval_ms=self.camera_display_interval_ms,
                                        display_enabled=self.camera_display_enabled,
                                        screen_error=getattr(getattr(self, '_camera_web', None), 'screen_error', ''))
                result['display'] = {'transport': 'software_spi', 'draw_buffer_bytes': 2400}
                return result
            if name == 'lab_gc':
                return lab_support.gc_test()
            return lab_support.benchmark()
        return Board.call(self, request)

    def __init__(self):
        Board.__init__(self)
        self.startup_ap = None
        self.camera_frames = 0
        self.camera_capture_us = None
        self.camera_display_enabled = True
        self.camera_display_interval_ms = 2000
        self.capture_interval_ms = 250
        self.next_capture = time.ticks_ms()
        try:
            from project_program import CameraWeb, CAPTURE_MS
            self.capture_interval_ms = CAPTURE_MS
            state = CameraWeb(self)
            self._camera_web = state
            self._capture_original = state.capture
            state.capture = self._sample_camera
            try:
                self.text({'text': 'RUN MODE - Offline', 'background': '#000000', 'font_size': 24})
            except Exception as error:
                emit({'type': 'run_display_error', 'error': str(error)})
            # Keep the camera/render path while skipping all AP, STA and HTTP work.
            state.screen_owned = True
            state.setup_camera()
        except Exception as error:
            emit({'type': 'startup_error', 'error': str(error)})

    def _sample_camera(self):
        state = self._camera_web
        previous = state.frame_at
        started = time.ticks_us()
        # Preserve the full-canvas USB capture API, but bypass its 120 Python
        # row copies for the live preview. The display accepts the native frame.
        owned = state.screen_owned
        state.screen_owned = False
        try:
            self._capture_original()
        finally:
            state.screen_owned = owned
        if owned and state.latest is not None and state.frame_at != previous:
            try:
                self.display_rgb565(state.latest, _camera_frame=True)
                if state.first_frame and self.camera_display_enabled:
                    state.original_raise('image')
                    state.first_frame = False
                state.screen_error = ''
            except Exception as error:
                state.screen_error = state.describe_error(error, 'screen')
        self.camera_capture_us = time.ticks_diff(time.ticks_us(), started)
        if state.latest is not None and state.frame_at != previous:
            self.camera_frames += 1

    def tick(self):
        import time
        _startup_watchdog.feed()
        if getattr(self, 'lab_reset_at', None) is not None and time.ticks_diff(time.ticks_ms(), self.lab_reset_at) >= 0:
            import machine
            machine.reset()
        _tick_start = time.ticks_us()
        Board.tick(self)
        state = getattr(self, '_camera_web', None)
        now = time.ticks_ms()
        if state is not None and hasattr(self, '_capture_original') and not self.preview:
            if time.ticks_diff(now, self.next_capture) >= 0:
                interval = 1000 if state.failures >= 3 else self.capture_interval_ms
                self.next_capture = time.ticks_add(now, interval)
                self._sample_camera()
        self.lab_tick_us = time.ticks_diff(time.ticks_us(), _tick_start)
        self.lab_tick_max_us = max(getattr(self, 'lab_tick_max_us', 0), self.lab_tick_us)

    def capabilities(self, params):
        # Inspection must not instantiate audio or import heavyweight AI models.
        import sys
        import k10_base
        result = {'inspection': 'loaded_modules_only',
                  'screen_methods': dir(k10_base.Screen),
                  'mic_methods': dir(k10_base.Mic),
                  'speaker_methods': dir(k10_base.Speaker), 'audio_output_enabled': False}
        for name in ('ai', 'asr', 'k10_base', 'bluetooth', 'network', 'ml', 'tflite', 'espdl'):
            module = sys.modules.get(name)
            result[name] = {'available': True if module is not None else None,
                            'loaded': module is not None,
                            'exports': [x for x in dir(module) if not x.startswith('_')] if module is not None else []}
        return result

    def probe(self, params):
        result = Board.probe(self, params)
        status = self.call({'method': 'lab_status'})
        result.update(mode='run', audio_muted=status['audio_muted'])
        result['camera_boot_report'] = {'boot': 'camera_first', 'fresh_frame': status['camera']['fresh'],
                                        'ap': False, 'lan': '', 'wifi_enabled': False}
        return result


# The chooser initializes only the screen, two buttons and the mute expander.
lab_support.mute = silence_speaker
silence_speaker()
_display, _menu = None, None
_startup_watchdog = machine.WDT(timeout=30000)
_selected_mode = take_mode(machine.RTC())
if _selected_mode is None:
    try:
        _display = make_menu()
    except Exception as error:
        emit({'type': 'boot_display_error', 'error': str(error)})
    wait_for_mode()
_mode = 'run' if _selected_mode == 'run' else 'development'
emit({'type': 'boot_mode', 'mode': _mode})
_boot_memory('mode_selected')
_board = DevelopmentBoard(_mode)
# A physical A press opens a clean update session. OTA's internal reboot launches its trial.
_board.start_ota(launch_app=_selected_mode != 'development')
_boot_memory('application_runtime_ready')
if _mode == 'development' or (_board.dev_runtime and _board.dev_runtime.needs_wifi()):
    _board.start_network()
_boot_memory('network_allocations_ready')
try:
    _display, _menu = make_development_screen()
    _board.display_label = _menu
    if _mode == 'run':
        version = _board.dev_runtime and _board.dev_runtime.running_version
        _menu.set_text('RUN MODE\n\n' + (version or 'NO CONFIRMED APP'))
    _board.overlay_enabled = True
except Exception as error:
    emit({'type': 'development_display_error', 'error': str(error)})
serve_board(_board)
