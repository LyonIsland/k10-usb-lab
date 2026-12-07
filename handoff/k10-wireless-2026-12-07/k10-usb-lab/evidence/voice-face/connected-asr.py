"""K10 A Dev example: offline voice commands change the LCD expression."""

import time

COMMANDS = {1: ('xiao lian', 'smile'), 2: ('ku lian', 'cry')}
FACES = {
    'ready': 'o   o\n  -  ',
    'smile': '^   ^\n\\___/',
    'cry': 'T   T\n/---\\',
}
CAPTIONS = {'ready': 'LISTENING', 'smile': 'SMILE', 'cry': 'CRY'}
COLORS = {'ready': 0xDDE9F3, 'smile': 0xFFD363, 'cry': 0x8BD5FB}

web = None
setup_overlay = None
face = None
caption = None
audio = None
codec_bus = None
boot_at = 0
workers_at = None
voice_ready = False
native_events = 0
last_native_id = None
command_count = 0
shown_count = 0
last_command = 0
expression = 'ready'
memory = []
wake_events = 0
wake_pin = False
codec_status = None


def heard(command_id):
    global last_command, command_count, native_events, last_native_id
    native_events += 1
    last_native_id = command_id if isinstance(command_id, int) else None
    if command_id in COMMANDS:
        last_command = command_id
        command_count += 1


def start(board):
    global audio, codec_bus, web, setup_overlay, boot_at
    import asr
    import gc
    from machine import I2C, Pin
    from project_program import camera_dma_largest

    gc.collect()
    memory.append(camera_dma_largest())
    codec_bus = I2C(0, scl=Pin(48), sda=Pin(47), freq=100000)
    asr.init_asr()
    asr.set_asr_callback(heard)
    audio = asr
    memory.append(camera_dma_largest())
    boot_at = time.ticks_ms()
    web = board._camera_web
    setup_overlay = web.overlay
    web.overlay = update_display


def check_microphone():
    addresses = codec_bus.scan()
    address = next((candidate for candidate in (0x15, 0x11) if candidate in addresses), None)
    if address is None:
        raise RuntimeError('Onboard ES7243E microphone converter did not respond')

    registers = (0x00, 0x01, 0x04, 0x17, 0x20, 0x21)
    expected = (0x80, 0x3A, 0x01, 0x01, 0x10, 0x10)
    original = tuple(codec_bus.readfrom_mem(address, reg, 1)[0] for reg in registers)
    if original != expected:
        from k10_base import _k10_base
        _k10_base.Es7243e(codec_bus)
    # Use the vendor codec's +30 dB startup gain for command recognition.
    for reg in (0x20, 0x21):
        codec_bus.writeto_mem(address, reg, b'\x1a')
    current = tuple(codec_bus.readfrom_mem(address, reg, 1)[0] for reg in registers)
    print('VOICE_CODEC', address, original, current)
    return {'address': address, 'before': original, 'after': current}


def init_screen():
    global face, caption
    import lvgl as lv

    # Reuse the dev screen and its existing overlay label.
    setup_overlay()
    face = web.label
    face.set_pos(4, 94)
    face.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
    font = getattr(lv, 'font_montserrat_32', None) or getattr(lv, 'font_montserrat_24', None)
    if font:
        face.set_style_text_font(font, 0)

    caption = lv.label(lv.layer_top())
    caption.set_width(232)
    caption.set_pos(4, 231)
    caption.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
    caption.set_style_text_color(lv.color_hex(0xF7FAFF), 0)
    show('ready', 'STARTING MIC')


def show(state, title):
    import lvgl as lv

    face.set_text(FACES[state])
    face.set_style_text_color(lv.color_hex(COLORS[state]), 0)
    caption.set_text(title + '\n\nNi hao Xiao Xin\nXiao lian  /  Ku lian')


def update_display():
    global expression, shown_count, voice_ready, workers_at, wake_events, wake_pin, codec_status
    if face is None:
        init_screen()
        return
    now = time.ticks_ms()
    if workers_at is None:
        if not web.ip and time.ticks_diff(now, boot_at) < 8000:
            return
        from project_program import camera_dma_largest
        codec_status = check_microphone()
        memory.append(camera_dma_largest())
        audio.start_asr()
        workers_at = time.ticks_ms()
        return
    if not voice_ready:
        if time.ticks_diff(now, workers_at) < 1600:
            return
        from project_program import camera_dma_largest
        memory.append(camera_dma_largest())
        for command_id, (phrase, _) in COMMANDS.items():
            audio.add_asr_command(command_id, phrase)
        outputs = codec_bus.readfrom_mem(0x20, 0x03, 1)[0]
        codec_bus.writeto_mem(0x20, 0x03, bytes([outputs & 0x7f]))
        voice_ready = True
        show('ready', CAPTIONS['ready'])

    # The native wake detector raises bit 7 on the board's I/O expander.
    try:
        active = bool(codec_bus.readfrom_mem(0x20, 0x03, 1)[0] & 0x80)
        if active and not wake_pin:
            wake_events += 1
        wake_pin = active
    except OSError:
        pass

    received = command_count
    if received != shown_count:
        expression = COMMANDS[last_command][1]
        show(expression, CAPTIONS[expression])
        shown_count = received


def tick(board, now):
    if not board.overlay_enabled:
        raise RuntimeError('Development LCD or voice startup failed')
    board.asr_ready = voice_ready


def status():
    return {'scenario': 'voice-face', 'asr_ready': voice_ready, 'lcd_ready': caption is not None,
            'expression': expression, 'commands_seen': command_count, 'commands_rendered': shown_count,
            'last_command_id': last_command, 'native_events': native_events, 'last_native_id': last_native_id,
            'dma_stages': memory, 'wake_events': wake_events, 'codec': codec_status}
