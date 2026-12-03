"""Bounded, silent diagnostics for the K10 vendor MicroPython build."""
import gc
import json
import time
import machine
import os

VERSION = 1


def run_board(board):
    # Drain a bounded batch per tick. The original adapter ticked once per
    # character, multiplying display/camera work by the request length.
    import sys
    import uselect
    from forme_k10 import emit
    poll = uselect.poll()
    poll.register(sys.stdin, uselect.POLLIN)
    emit({'type': 'ready', 'adapter': '0.3.0', 'protocol': 1, 'lab_version': VERSION})
    line = ''
    discard = False
    try:
        while True:
            board.tick()
            if not poll.poll(25):
                continue
            for _ in range(128):
                if not poll.poll(0):
                    break
                char = sys.stdin.read(1)
                if not char:
                    break
                if char != '\n':
                    if not discard:
                        line += char
                        if len(line) > 8192:
                            line, discard = '', True
                    continue
                if discard:
                    line, discard = '', False
                    continue
                request = {}
                try:
                    request = json.loads(line)
                    if not isinstance(request, dict):
                        raise ValueError('RPC must be an object')
                    result = board.call(request)
                    emit({'id': request.get('id'), 'ok': True, 'result': result})
                except Exception as error:
                    emit({'id': request.get('id') if isinstance(request, dict) else None,
                          'ok': False, 'error': str(error)})
                line = ''
                break
    finally:
        mute()


def heap(caps):
    try:
        import esp32
        regions = esp32.idf_heap_info(caps)
        return {'total': sum(r[0] for r in regions),
                'free': sum(r[1] for r in regions),
                'largest': max([r[2] for r in regions] or [0])}
    except Exception as error:
        return {'error': str(error)}


def memory():
    # Capabilities overlap. These pools must NEVER be added together.
    free, used = gc.mem_free(), gc.mem_alloc()
    return {'gc': {'free': free, 'used': used, 'total': free + used},
            'internal': heap(0x804), 'dma': heap(0x808), 'psram': heap(0x404)}


def mute():
    from k10_base import k10_i2c
    value = k10_i2c.readfrom_mem(0x20, 3, 1)[0]
    k10_i2c.writeto_mem(0x20, 3, bytes([value & 0x7f]))
    return not bool(k10_i2c.readfrom_mem(0x20, 3, 1)[0] & 0x80)


def status(board, camera_first):
    state = getattr(board, '_camera_web', None)
    now = time.ticks_ms()
    age = time.ticks_diff(now, state.frame_at) if state and state.latest else None
    return {'lab_version': VERSION, 'uptime_ms': now, 'cpu_hz': machine.freq(),
            'memory': memory(), 'audio_muted': mute(),
            'boot': 'camera_first' if camera_first else 'wifi_first',
            'camera': {'ready': board.camera_ready, 'frame_age_ms': age,
                       'fresh': age is not None and age < 1500,
                       'bytes': len(state.latest) if state and state.latest else 0,
                       'error': state.camera_error if state else 'No camera application'},
            'network': {'lan': state.ip if state else '',
                        'ap': bool(state and state.portal_ready()),
                        'clients': len(state.clients) if state else 0},
            'loop': {'last_us': getattr(board, 'lab_tick_us', None),
                     'max_us': getattr(board, 'lab_tick_max_us', None)},
            'features': {'ble': bool(board.ble_control), 'asr': board.asr_ready,
                         'preview': board.preview},
            'development': {'version': board.dev_runtime.running_version,
                            'healthy': board.dev_runtime.healthy(),
                            'application': board.dev_runtime.app_status}
                           if getattr(board, 'dev_runtime', None) else None}


def gc_test():
    before = memory()
    started = time.ticks_us()
    gc.collect()
    elapsed = time.ticks_diff(time.ticks_us(), started)
    return {'before': before, 'after': memory(), 'duration_us': elapsed}


def benchmark():
    # A repeatable Python arithmetic task, not CPU utilization or a general score.
    count = 20000
    start = time.ticks_us()
    value = 0
    for i in range(count):
        value = (value + i * 3) & 0xffff
    elapsed = time.ticks_diff(time.ticks_us(), start)
    return {'iterations': count, 'duration_us': elapsed, 'checksum': value,
            'cpu_hz': machine.freq()}


def run_trial(config):
    name = config['scenario']
    allowed = ('baseline', 'camera', 'wifi', 'camera_wifi', 'wifi_camera', 'allocation')
    if name not in allowed:
        raise ValueError('Unsupported lab trial')
    trial_id = str(config['id'])[:48]
    # Consumed before running: a watchdog reset always returns to normal startup.
    with open('k1001_camera_audio.pending', 'w') as f:
        f.write('1')
    watchdog = machine.WDT(timeout=20000)

    def record(stage, **data):
        data.update({'id': trial_id, 'scenario': name, 'stage': stage,
                     'uptime_ms': time.ticks_ms(), 'memory': memory()})
        print('@K10LAB ' + json.dumps(data))
        watchdog.feed()

    def camera_start():
        record('before_camera_import')
        from k10_base import Camera
        import project_program
        cam = Camera()
        cam.cam = project_program.SingleBufferDriver(cam.cam)
        record('before_camera_init')
        cam.init()
        record('after_camera_init')
        return cam

    def wifi_start():
        import network
        record('before_wifi_constructor')
        ap = network.WLAN(network.AP_IF)
        record('after_wifi_constructor')
        # Do not activate an unsecured hotspot or alter stored Wi-Fi settings.
        return ap

    def capture(cam):
        times = []
        for _ in range(8):
            start = time.ticks_us()
            frame = cam.camera_capture()
            elapsed = time.ticks_diff(time.ticks_us(), start)
            if len(frame) != 38400:
                raise ValueError('Incomplete frame: %s' % len(frame))
            times.append(elapsed)
            del frame
            watchdog.feed()
        record('capture_complete', frames=8, bytes_per_frame=38400,
               capture_us=times, scope='camera only; no display, HTTP or Wi-Fi activation')

    try:
        mute()
        gc.collect()
        record('start', cpu_hz=machine.freq(), reset_cause=machine.reset_cause())
        if name == 'baseline':
            record('compute', benchmark=benchmark())
        elif name == 'allocation':
            # Lower bound only. Never exhaust the heap to manufacture a limit.
            for size in (65536, 262144, 1048576):
                if size > gc.mem_free() // 4:
                    record('allocation_skipped', bytes=size, reason='25 percent free heap budget')
                    continue
                before = memory()
                block = bytearray(size)
                block[0], block[-1] = 17, 23
                record('allocated', bytes=size, before=before)
                del block
                gc.collect()
                record('released', bytes=size)
        else:
            cam = None
            if name in ('wifi', 'wifi_camera'):
                ap = wifi_start()
            if name in ('camera', 'camera_wifi', 'wifi_camera'):
                cam = camera_start()
                capture(cam)
            if name == 'camera_wifi':
                ap = wifi_start()
                capture(cam)
        record('complete', passed=True)
    except Exception as error:
        record('failed', passed=False, error=type(error).__name__ + ': ' + str(error))
    finally:
        mute()
        time.sleep_ms(300)
        machine.reset()
