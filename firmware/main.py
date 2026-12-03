"""Forme K10 project entry point. Keep USB/BLE polling active after startup."""
# The packer enables this only for programs that request an AP at power-on.
import os
import json

# XL9535 port 1 bit 7 controls the amplifier. Preserve all other outputs.
# This board rejects the frozen Speaker.stop_music() legacy register 0x2a.
def silence_speaker():
    from k10_base import k10_i2c
    value = k10_i2c.readfrom_mem(0x20, 0x03, 1)[0]
    k10_i2c.writeto_mem(0x20, 0x03, bytes([value & 0x7f]))

silence_speaker()
print('K10_AUDIO muted')

class SilentSpeaker:
    def stop_music(self):
        silence_speaker()

    def deinit(self):
        silence_speaker()

    def __getattr__(self, name):
        raise RuntimeError('Speaker disabled by local silent firmware')

_guard = 'k1001_camera_audio.pending'
_report = 'k1001_camera_probe.json'

# One-shot cold-boot experiments. The request is removed before any driver is
# initialized; watchdog recovery therefore cannot repeat a failed experiment.
if 'k10_lab_trial.json' in os.listdir():
    _trial_config = None
    try:
        with open('k10_lab_trial.json') as _request:
            _trial_config = json.load(_request)
    except (ValueError, OSError) as _error:
        print('K10_LAB invalid request skipped:', _error)
    finally:
        os.remove('k10_lab_trial.json')
        os.sync()
    if _trial_config is not None:
        import lab_support
        lab_support.run_trial(_trial_config)

import machine
import lab_support
_startup_watchdog = machine.WDT(timeout=30000)

def _boot_memory(stage):
    print('@K10BOOT ' + json.dumps({'stage': stage, 'memory': lab_support.memory()}))
    _startup_watchdog.feed()

_boot_memory('start')
def _record(stage, **details):
    result = {'stage': stage}
    result.update(details)
    with open(_report + '.tmp', 'w') as out:
        out.write(json.dumps(result))
    os.rename(_report + '.tmp', _report)
    print('K10_CAMERA_BOOT', result)
    _boot_memory(stage)
    return result

_camera_trial = _guard not in os.listdir()
_camera_pending = None
if _camera_trial:
    # If startup aborts before live frames and the AP are ready, use Wi-Fi priority on the next boot.
    with open(_guard, 'w') as pending:
        pending.write('1')
    stage = 'before_wifi_init'
    cold_native = None
    started = False
    try:
        _record(stage)
        import project_program as trial_program
        from k10_base import Camera
        cold_native = Camera()
        cold_native.cam = trial_program.SingleBufferDriver(cold_native.cam)
        cold_native.init()
        started = True
        stage = 'before_wifi_capture'
        _record(stage)
        first = cold_native.camera_capture()
        if not isinstance(first, (bytes, bytearray, memoryview)) or len(first) != trial_program.FRAME_BYTES:
            raise ValueError('Incomplete camera frame')
        _record('before_wifi_frame_ok', size=len(first))
        del first
        _camera_pending = cold_native

        class BootCameraBridge(trial_program.CameraBridge):
            def start(self):
                global _camera_pending
                if _camera_pending is None:
                    return super().start()
                self.native = _camera_pending
                _camera_pending = None

        trial_program.CameraBridge = BootCameraBridge
    except Exception as error:
        _record(stage + '_failed', error=str(error))
        if started and cold_native is not None:
            try:
                cold_native.cam.deinit()
            except Exception:
                pass
    cold_native = None
    import gc
    gc.collect()

EARLY_AP = True
if EARLY_AP:
    startup_ap = None
    startup_ap_error = None
    try:
        import network
        _boot_memory('before_wifi_constructor')
        interface = getattr(network, "AP_IF", None)
        if interface is None:
            interface = network.WLAN.IF_AP
        startup_ap = network.WLAN(interface)
        _boot_memory('after_wifi_constructor')
    except Exception as error:
        startup_ap_error = "%s %s" % (type(error).__name__, error)
        if _camera_trial and _camera_pending is not None:
            _record('wifi_init_failed_after_camera_frame', error=startup_ap_error)
            # The one-shot marker was consumed. A fresh boot restores Wi-Fi priority.
            import machine
            machine.reset()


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
    speaker, mic = k10_base.Speaker, k10_base.Mic
    # The vendor module constructs both singletons at import time. Only these
    # two no-argument constructions need to be deferred in the camera build.
    try:
        k10_base.Speaker = SilentSpeaker
        k10_base.Mic = lambda: DeferredAudio(mic)
        import unihiker_k10
        from unihiker_k10 import _unihiker_k10 as devices
    finally:
        k10_base.Speaker, k10_base.Mic = speaker, mic
    # Preserve the public constructors for callers requesting a new device.
    devices.Speaker, devices.Mic = SilentSpeaker, mic
    unihiker_k10.Speaker, unihiker_k10.Mic = SilentSpeaker, mic
    silence_speaker()

_boot_memory('before_peripherals')
load_peripherals()
_boot_memory('after_peripherals')
from forme_k10 import Board, emit, run



class ProjectBoard(Board):
    def call(self, request):
        if request.get('method') in ('audio_play', 'tts', 'asr_start'):
            raise RuntimeError('Audio output disabled by local silent firmware')
        name = request.get('method')
        if name in ('lab_trial', 'lab_restart'):
            import time
            if name == 'lab_restart' and request.get('params', {}).get('camera_first'):
                if _guard in os.listdir():
                    os.remove(_guard)
                os.sync()
            if name == 'lab_trial':
                config = request.get('params', {})
                if config.get('scenario') not in ('baseline', 'allocation', 'camera', 'wifi', 'wifi_camera', 'camera_wifi'):
                    raise ValueError('Unsupported trial')
                identifier = config.get('id', '')
                if not isinstance(identifier, str) or not 1 <= len(identifier) <= 32 or any(c not in '0123456789abcdef' for c in identifier):
                    raise ValueError('Invalid trial ID')
                with open('k10_lab_trial.json', 'w') as out:
                    out.write(json.dumps({'scenario': config['scenario'], 'id': identifier}))
                os.sync()
            self.lab_reset_at = time.ticks_add(time.ticks_ms(), 1000)
            return {'scheduled': True}
        if name in ('lab_status', 'lab_gc', 'lab_benchmark'):
            import lab_support
            if name == 'lab_status':
                return lab_support.status(self, _camera_trial)
            if name == 'lab_gc':
                return lab_support.gc_test()
            return lab_support.benchmark()
        return Board.call(self, request)

    def __init__(self):
        Board.__init__(self)
        if EARLY_AP:
            self.startup_ap = startup_ap
            self.startup_ap_error = startup_ap_error
        self.camera_boot_confirmed = False
        self.project_tick = None
        try:
            import project_program
            project_program.on_boot(self)
            self.project_tick = getattr(project_program, "on_tick", None)
        except Exception as error:
            emit({"type": "startup_error", "error": str(error)})

    def tick(self):
        import time
        _startup_watchdog.feed()
        if getattr(self, 'lab_reset_at', None) is not None and time.ticks_diff(time.ticks_ms(), self.lab_reset_at) >= 0:
            import machine
            machine.reset()
        _tick_start = time.ticks_us()
        Board.tick(self)
        if self.project_tick:
            try:
                self.project_tick(self)
                state = self._camera_web
                if not self.camera_boot_confirmed and state.portal_ready() and state.latest is not None:
                    self.camera_boot_confirmed = True
                    if _guard in os.listdir():
                        os.remove(_guard)
                    emit({'type': 'camera_http_ready', 'frame_bytes': len(state.latest)})
            except Exception as error:
                self.project_tick = None
                emit({"type": "project_tick_error", "error": str(error)})
        runtime = getattr(self, 'dev_runtime', None)
        if runtime is not None:
            runtime.tick()
        self.lab_tick_us = time.ticks_diff(time.ticks_us(), _tick_start)
        self.lab_tick_max_us = max(getattr(self, 'lab_tick_max_us', 0), self.lab_tick_us)

    def capabilities(self, params):
        result = Board.capabilities(self, params)
        import k10_base
        result['mic_methods'] = dir(k10_base.Mic)
        result['speaker_methods'] = dir(k10_base.Speaker)
        return result

    def probe(self, params):
        result = Board.probe(self, params)
        import time
        state = getattr(self, '_camera_web', None)
        try:
            with open(_report) as src:
                report = json.loads(src.read(512))
        except (ValueError, OSError):
            report = {'stage': 'not_run'}
        fresh = bool(state and state.latest is not None and time.ticks_diff(time.ticks_ms(), state.frame_at) < 1500)
        report.update({'boot': 'camera_first' if _camera_trial else 'wifi_first',
                       'ap': bool(state and state.portal_ready()), 'lan': state.ip if state else '',
                       'fresh_frame': fresh, 'audio_startup': 'deferred'})
        result['camera_boot_report'] = report
        result['audio_muted'] = True
        result["startup_program"] = "k10-usb-lab-camera-audio"
        return result


_boot_memory('before_application')
_board = ProjectBoard()
_boot_memory('after_application')
silence_speaker()
try:
    import ota_runtime
    _board.dev_runtime = ota_runtime.Runtime(_board)
except Exception as error:
    emit({'type': 'development_runtime_error', 'error': str(error)})
lab_support.run_board(_board)
