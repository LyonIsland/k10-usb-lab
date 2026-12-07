"""A Dev OTA example with an independent K10 voice mode and a Wi-Fi update mode."""

import os
import json
import time

MODE_FLAG = 'user_apps/probe-offline-20261207T022532'
RESULT_PATH = 'user_apps/probe-result-20261207T022532'
tick_budget_ms = 1500
probe_at = None
listen_at = None
observed = []
completed = None
startup_memory = None
CAPTIONS = {'ready': 'LISTENING', 'smile': 'SMILE', 'cry': 'CRY'}
COLORS = {'ready': 0xDDE9F3, 'smile': 0xFFD363, 'cry': 0x8BD5FB}
FACES = {
    'ready': 'o   o\n  -  ',
    'smile': '^   ^\n\\___/',
    'cry': 'T   T\n/---\\',
}
COMMANDS = {1: ('xiao lian', 'smile'), 2: ('ku lian', 'cry')}

board = None
web = None
setup_overlay = None
codec_bus = None
audio = None
workers_at = None
face = None
caption = None
offline = False
voice_ready = False
last_native_id = None
command_count = 0
shown_count = 0
expression = 'ready'
memory = []
b_seen_released = False
b_since = None


def heard(command_id):
    global last_native_id, command_count
    if command_id in COMMANDS:
        last_native_id = command_id
        command_count += 1


def start(device):
    global board, web, setup_overlay, codec_bus, offline, completed, startup_memory
    from machine import I2C, Pin

    board = device
    web = board._camera_web
    codec_bus = I2C(0, scl=Pin(48), sda=Pin(47), freq=100000)
    try:
        os.stat(MODE_FLAG)
        offline = True
        os.remove(MODE_FLAG)
    except OSError:
        pass
    try:
        with open(RESULT_PATH) as source:
            completed = json.load(source)
    except OSError:
        pass
    from project_program import camera_dma_largest
    startup_memory = camera_dma_largest()

    if offline:
        # Keep the Wi-Fi driver uninitialized while using the board's native ASR.
        board.start_network = lambda: None
        web.maintain_portal = lambda now: None
    setup_overlay = web.overlay
    web.overlay = update_display


def init_screen():
    global face, caption
    import lvgl as lv

    setup_overlay()
    face = web.label
    face.set_pos(4, 94)
    face.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
    font = getattr(lv, 'font_montserrat_32', None) or getattr(lv, 'font_montserrat_24', None)
    if font:
        face.set_style_text_font(font, 0)

    caption = lv.label(lv.layer_top())
    caption.set_width(232)
    caption.set_pos(4, 228)
    caption.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
    caption.set_style_text_color(lv.color_hex(0xF7FAFF), 0)


def show(title, instructions):
    import lvgl as lv

    face.set_text(FACES[expression])
    face.set_style_text_color(lv.color_hex(COLORS[expression]), 0)
    caption.set_text(title + '\n\n' + instructions)


def check_b(now):
    global b_seen_released, b_since
    pressed = not (codec_bus.readfrom_mem(0x20, 0x00, 1)[0] & 0x04)
    if not pressed:
        b_seen_released = True
        b_since = None
        return
    if not b_seen_released:
        return
    if b_since is None:
        b_since = now
        return
    if time.ticks_diff(now, b_since) < 850:
        return

    show('RESTARTING', 'Release B')
    if offline:
        os.remove(MODE_FLAG)
    else:
        with open(MODE_FLAG, 'w') as marker:
            marker.write('offline')
    board.restart_development()


def start_voice():
    global audio, workers_at
    import asr
    import gc
    from project_program import camera_dma_largest

    gc.collect()
    memory.append(camera_dma_largest())
    asr.init_asr()
    asr.set_asr_callback(heard)
    asr.start_asr()
    audio = asr
    workers_at = time.ticks_ms()


def update_display():
    global voice_ready, expression, shown_count, probe_at, listen_at
    if face is None:
        init_screen()
        if offline:
            show('STARTING MIC', 'Hold B for Wi-Fi')
        else:
            show('WI-FI UPDATE MODE', 'Hold B for voice mode')
        return

    now = time.ticks_ms()
    if not offline:
        if completed is not None or board.dev_runtime is None or board.dev_runtime.state.get('pending'):
            return
        if probe_at is None:
            probe_at = now
        if time.ticks_diff(now, probe_at) >= 4500:
            with open(MODE_FLAG, 'w') as marker:
                marker.write('offline')
            board.restart_development()
        return
    if workers_at is None:
        start_voice()
        return
    if not voice_ready:
        if time.ticks_diff(now, workers_at) < 1500:
            return
        from project_program import camera_dma_largest
        for command_id, (phrase, _) in COMMANDS.items():
            audio.add_asr_command(command_id, phrase)
        memory.append(camera_dma_largest())
        voice_ready = True
        listen_at = now
        print('VOICE_READY mode=offline dma_before_after=%s' % memory)
        show('LISTENING', 'Ni hao Xiao Xin\nHold B for Wi-Fi')

    received = command_count
    if received != shown_count:
        expression = COMMANDS[last_native_id][1]
        show(CAPTIONS[expression], 'Ni hao Xiao Xin\nHold B for Wi-Fi')
        shown_count = received
        if expression not in observed:
            observed.append(expression)
        print('VOICE_DISPLAY command=%d face=%s count=%d' % (last_native_id, expression, shown_count))
    if len(observed) == 2 or time.ticks_diff(now, listen_at) >= 32000:
        with open(RESULT_PATH, 'w') as target:
            json.dump({'faces': observed, 'count': shown_count, 'dma': memory, 'startup_dma': startup_memory}, target)
        board.restart_development()


def status():
    return {'scenario': 'voice-face', 'mode': 'voice-offline' if offline else 'wifi-update',
            'asr_ready': voice_ready, 'lcd_ready': caption is not None,
            'expression': expression, 'last_command_id': last_native_id,
            'commands_rendered': shown_count, 'dma_before_after_voice': memory, 'offline_probe': completed}
