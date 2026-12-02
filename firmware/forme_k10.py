"""Forme K10 adapter. Runs on the official K10 MicroPython firmware.

RPC output is prefixed so native library logs can coexist with JSON messages.
No network credentials are stored by this adapter.
"""
import sys
import time
import gc
import json
import binascii

VERSION = "0.3.0"
PREFIX = "@K10 "


def emit(data):
    print(PREFIX + json.dumps(data))


class Board:
    def __init__(self):
        import unihiker_k10 as k10
        self.k10 = k10
        self.screen_ready = False
        self.camera_ready = False
        self.asr_ready = False
        self.buttons = {}
        self.ai = None
        self.wifi = None
        self.tf = None
        self.preview = False
        self.last_preview = 0
        self.preview_frames = 0
        self.preview_error = None
        self.preview_failures = 0
        self.ble_control = None
        self.last_asr = None
        self.asr_callback = None
        self.last_tts = None
        self.recorded = None
        self.image_buffer = None
        self.motor_board = None

    def car_driver(self):
        if self.motor_board is None:
            from k10_base import k10_i2c
            from k10_car import MotorBoard
            self.motor_board = MotorBoard(k10_i2c, time.sleep_ms)
        return self.motor_board

    def car_status(self, p):
        return self.car_driver().status()

    def car_pulse(self, p):
        return self.car_driver().pulse(p["motors"], p["duration_ms"])

    def car_stop(self, p):
        return self.car_driver().stop()

    def screen(self):
        if not self.screen_ready:
            self.k10.screen.init(dir=2)
            self.screen_ready = True
        return self.k10.screen

    def raise_screen_layer(self, layer_name):
        import lvgl as lv
        root = lv.screen_active()
        layer_class = getattr(lv, layer_name)
        top_index = root.get_child_count() - 1
        for index in range(top_index, -1, -1):
            layer = root.get_child(index)
            if isinstance(layer, layer_class):
                if index != top_index:
                    layer.move_foreground()
                return
        raise RuntimeError("找不到 K10 屏幕的 " + layer_name + " 图层")

    def display_rgb565(self, data, raise_layer=False):
        if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) != 153600:
            raise RuntimeError("未收到完整的 240×320 RGB565 图像")
        self.screen().show_camera_img(data)
        # LVGL can still reference the previous buffer while the new one is set.
        self.display_image = data
        if raise_layer:
            self.raise_screen_layer("image")

    def rgb(self, p):
        color = p.get("color", "#000000")
        if not isinstance(color, str) or len(color) != 7 or color[0] != "#":
            raise ValueError("color must be #RRGGBB")
        brightness = int(p.get("brightness", 3))
        index = int(p.get("index", -1))
        if not 0 <= brightness <= 9 or index not in (-1, 0, 1, 2):
            raise ValueError("RGB brightness/index out of range")
        self.k10.rgb.brightness(brightness)
        self.k10.rgb.write(num=index, color=int(color[1:], 16))
        return {"color": color, "brightness": brightness, "index": index}

    def text(self, p):
        text = str(p.get("text", "Forme K10"))[:320]
        size = int(p.get("font_size", 24))
        if size not in (16, 24, 32):
            raise ValueError("字号请选择 16、24 或 32")
        bg = int(str(p.get("background", "#101D32")).lstrip("#"), 16)
        fg = int(str(p.get("color", "#FFFFFF")).lstrip("#"), 16)
        self.preview = False
        self.preview_error = None
        s = self.screen()
        s.show_bg(color=bg)
        # Wrap Chinese and Latin text to the physical 240 px panel.
        lines, line, width = [], "", 0
        for ch in text:
            cw = size if ord(ch) > 255 else size // 2
            if ch == "\n" or width + cw > 224:
                lines.append(line); line = ""; width = 0
            if ch != "\n": line += ch; width += cw
        lines.append(line)
        visible = lines[:max(1, 296 // (size + 4))]
        s.draw_text(text="\n".join(visible), x=8, y=12, font_size=size, color=fg)
        s.show_draw()
        self.raise_screen_layer("canvas")
        return {"text": text, "visible_text": "\n".join(visible), "font_size": size,
                "truncated": len(visible) < len(lines), "screen_mode": "text"}

    def screen_image_begin(self, p):
        size = int(p.get("bytes", 0))
        encoding = p.get("encoding", "raw")
        if not ((encoding == "raw" and size == 153600) or
                (encoding == "zlib" and 0 < size <= 153600 and self.image_deflate())):
            raise ValueError("图片必须为 240×320 RGB565")
        self.image_size = size
        self.image_encoding = encoding
        self.image_buffer = bytearray()
        return {"ready": True}

    def image_deflate(self):
        try:
            from deflate import DeflateIO
            return True
        except ImportError:
            return False

    def screen_image_chunk(self, p):
        if self.image_buffer is None: raise RuntimeError("请重新上传图片")
        data = binascii.a2b_base64(p["data"])
        if int(p["offset"]) != len(self.image_buffer) or len(self.image_buffer)+len(data)>self.image_size:
            self.image_buffer = None
            raise ValueError("图片分块顺序或大小不正确")
        self.image_buffer.extend(data)
        return {"received": len(self.image_buffer)}

    def screen_image_commit(self, p):
        import hashlib
        data = self.image_buffer
        self.image_buffer = None
        if data is None or len(data) != self.image_size: raise ValueError("图片未上传完整")
        if self.image_encoding == "zlib":
            import deflate
            from io import BytesIO
            with deflate.DeflateIO(BytesIO(data), deflate.ZLIB) as stream:
                data = stream.read(153601)
        if len(data) != 153600:
            raise ValueError("解码后的图片尺寸不正确")
        digest = binascii.hexlify(hashlib.sha256(data).digest()).decode()
        if digest != p.get("sha256"): raise ValueError("图片校验失败")
        self.display_rgb565(data, raise_layer=True)
        self.preview = False
        self.preview_error = None
        return {"screen_mode": "image", "bytes": len(data), "sha256": digest}

    def sensors(self, p):
        result = {}
        reads = {
            "temperature_c": lambda: self.k10.temp_humi.read_temp(),
            "humidity_percent": lambda: self.k10.temp_humi.read_humi(),
            "light": lambda: self.k10.light.read(),
            "acceleration": lambda: [self.k10.acce.read_x(), self.k10.acce.read_y(), self.k10.acce.read_z()],
            "button_a": lambda: self.button("a").status(),
            "button_b": lambda: self.button("b").status(),
        }
        for name, fn in reads.items():
            for attempt in range(3):
                try:
                    result[name] = {"ok": True, "value": fn()}
                    break
                except Exception as e:
                    result[name] = {"ok": False, "error": str(e)}
                    if attempt < 2: time.sleep_ms(80)
        return result

    def button(self, name):
        if name not in self.buttons:
            self.buttons[name] = self.k10.button(getattr(self.k10.button, name))
        return self.buttons[name]

    def camera_start(self, p):
        if p.get("pause_preview"):
            self.preview = False
            self.preview_error = None
        if self.asr_ready:
            self.asr_stop({})
        if not self.camera_ready:
            import ai
            self.ai = ai
            ai.init_ai()
            ai.camera_start()
            self.camera_ready = True
            time.sleep_ms(500)
        return {"camera": True, "api": "ai.camera_capture"}

    def camera_stop(self, p):
        self.preview = False
        self.preview_error = None
        if self.camera_ready:
            self.ai.deinit_ai()
            self.camera_ready = False
            gc.collect()
        return {"camera": False}

    def capture(self, p, request_id):
        if not self.camera_ready:
            raise RuntimeError("请先启动相机")
        self.preview = False
        self.preview_error = None
        data = self.ai.camera_capture()
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise RuntimeError("Unsupported camera buffer: " + str(type(data)))
        width, height = int(p.get("width", 240)), int(p.get("height", 320))
        fmt = "jpeg" if len(data) > 2 and data[0] == 255 and data[1] == 216 else "rgb565"
        if fmt == "rgb565" and len(data) != width * height * 2:
            raise ValueError("RGB565 length %d does not match %dx%d; inspect firmware frame dimensions" % (len(data), width, height))
        emit({"id": request_id, "type": "frame_start", "format": fmt, "width": width, "height": height, "bytes": len(data)})
        view = memoryview(data)
        for offset in range(0, len(data), 1536):
            emit({"id": request_id, "type": "frame_chunk", "offset": offset,
                  "data": binascii.b2a_base64(view[offset:offset + 1536]).decode().strip()})
        return {"frame_complete": True, "bytes": len(data), "format": fmt}

    def camera_preview(self, p):
        self.preview = False
        self.preview_frames = 0
        self.preview_failures = 0
        self.preview_error = None
        try:
            self.camera_start(p)
            self.display_rgb565(self.ai.camera_capture(), raise_layer=True)
        except Exception as exc:
            self.preview_error = str(exc)
            raise
        self.preview = True
        self.last_preview = time.ticks_ms()
        self.preview_frames = 1
        return {"preview": True, "preview_frames": 1, "screen_mode": "camera", "continuous": True}

    def tick(self):
        if self.preview and time.ticks_diff(time.ticks_ms(), self.last_preview) > 150:
            try:
                self.display_rgb565(self.ai.camera_capture())
                self.preview_failures = 0
                self.preview_frames += 1
            except Exception as exc:
                self.preview_failures += 1
                if self.preview_failures >= 3:
                    self.preview = False
                    self.preview_error = str(exc)
                    emit({"type": "preview_error", "error": self.preview_error})
            finally:
                # Leave time for USB commands after the display write, even
                # when a native frame takes more than the nominal interval.
                self.last_preview = time.ticks_ms()
        if self.ble_control:
            self.ble_control.tick()

    def status(self, p):
        last_asr = self.last_asr
        if last_asr:
            last_asr = dict(last_asr)
            last_asr["age_ms"] = time.ticks_diff(time.ticks_ms(), last_asr["ticks_ms"])
        return {"camera": self.camera_ready, "preview": self.preview, "preview_frames": self.preview_frames, "asr": self.asr_ready,
                "preview_error": self.preview_error,
                "recorded": self.recorded, "last_asr": last_asr, "last_tts": self.last_tts,
                "ble_active": bool(self.ble_control and self.ble_control.ble.active()),
                "ble_connections": int(bool(self.ble_control and self.ble_control.peer is not None)),
                "ble_enrollment": self.ble_control.enrollment if self.ble_control else None}

    def sd(self, p):
        import os
        from k10_base import TF_card
        if self.tf is None:
            self.tf = TF_card()
        files = os.listdir("/sd")
        # Unique scratch filename: never overwrite a user's existing SD file.
        path = "/sd/.forme-test-%d.txt" % time.ticks_ms()
        if p.get("write_test", False):
            if path.split("/")[-1] in files:
                raise RuntimeError("Scratch path already exists")
            try:
                with open(path, "w") as f:
                    f.write("Forme K10 storage test")
                with open(path) as f:
                    if f.read() != "Forme K10 storage test":
                        raise RuntimeError("SD readback mismatch")
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        return {"files": files[:80], "write_verified": bool(p.get("write_test", False))}

    def audio_record(self, p):
        seconds = int(p.get("seconds", 2))
        if not 1 <= seconds <= 5:
            raise ValueError("Record for 1 to 5 seconds")
        self.asr_stop({})
        self.camera_stop({})
        name = "forme-test-%d.wav" % time.ticks_ms()
        self.k10.mic.recode_sys(name=name, time=seconds)
        import os
        size = os.stat(name)[6]
        if size <= 44: raise RuntimeError("录音文件为空，请重试")
        self.recorded = name
        return {"file": name, "seconds": seconds, "bytes": size}

    def audio_play(self, p):
        if not getattr(self, "recorded", None):
            raise RuntimeError("请先完成一次录音")
        self.asr_stop({})
        self.camera_stop({})
        self.k10.speaker.play_sys_music(self.recorded)
        return {"file": self.recorded, "play_call_completed": True}

    def wifi_connect(self, p):
        from k10_base import WiFi
        ssid, password = p.get("ssid", ""), p.get("password", "")
        if not ssid or len(ssid) > 32:
            raise ValueError("Wi-Fi SSID required")
        self.wifi = WiFi()
        self.wifi.connect(ssid=ssid, psd=password, timeout=10000)
        return {"connected": bool(self.wifi.status()), "info": self.wifi.info()}

    def audio_read(self, p, request_id):
        if not self.recorded: raise RuntimeError("请先完成一次录音")
        import os
        size = os.stat(self.recorded)[6]
        emit({"id": request_id, "type": "frame_start", "format": "wav", "bytes": size})
        with open(self.recorded, "rb") as audio:
            offset = 0
            while True:
                data = audio.read(1536)
                if not data: break
                emit({"id": request_id, "type": "frame_chunk", "offset": offset,
                      "data": binascii.b2a_base64(data).decode().strip()})
                offset += len(data)
        return {"file": self.recorded, "bytes": size}

    def ble(self, p):
        if self.ble_control is None:
            from k10_ble import BluetoothControl
            self.ble_control = BluetoothControl(self)
        return {"active": True, "name": "Forme-K10"}

    def ble_stop(self, p):
        if self.ble_control:
            self.ble_control.ble.active(False)
            self.ble_control = None
        return {"active": False}

    def ble_provision(self, p):
        self.ble({})
        return {"device_id": self.ble_control.device_id, "key": self.ble_control.key_text}

    def asr_start(self, p):
        commands = p.get("commands", [{"id": 1, "phrase": "kai deng"}, {"id": 2, "phrase": "guan deng"}])
        if not 1 <= len(commands) <= 10: raise ValueError("请配置 1–10 条拼音命令")
        for entry in commands:
            phrase = entry.get("phrase", "")
            if not phrase or len(phrase) > 80 or any(c not in "abcdefghijklmnopqrstuvwxyz " for c in phrase):
                raise ValueError("命令词请使用小写拼音，以空格分隔")
        if len(set(int(c["id"]) for c in commands)) != len(commands): raise ValueError("命令 ID 不能重复")
        if self.asr_ready:
            if p.get("extend"):
                current = {int(entry["id"]): entry["phrase"] for entry in self.asr_commands}
                for entry in commands:
                    identifier = int(entry["id"])
                    if identifier in current and current[identifier] != entry["phrase"]:
                        raise ValueError("现有语音命令占用了小车 ID，请重启 K10 后再试")
                additions = [entry for entry in commands if int(entry["id"]) not in current]
                if len(current) + len(additions) > 10:
                    raise ValueError("现有语音命令过多，请重启 K10 后再启动小车语音")
                for entry in additions:
                    self.asr.add_asr_command(int(entry["id"]), entry["phrase"])
                    self.asr_commands.append(entry)
            return {"asr": True, "commands": self.asr_commands, "wake": "你好，小鑫"}
        self.camera_stop({})
        import asr
        self.asr = asr
        asr.init_asr()
        def callback(value):
            self.last_asr = {"id": value, "ticks_ms": time.ticks_ms()}
            emit({"type": "asr", "value": value})
        # The native callback registration does not keep a reliable Python
        # reference alive across garbage collection.
        self.asr_callback = callback
        asr.set_asr_callback(self.asr_callback)
        asr.start_asr(); asr.start_tts()
        for entry in commands: asr.add_asr_command(int(entry["id"]), entry["phrase"])
        self.asr_commands = commands
        self.asr_ready = True
        return {"asr": True, "commands": commands, "wake": "你好，小鑫"}

    def asr_stop(self, p):
        if self.asr_ready:
            self.asr.free_asr()
            self.asr_ready = False
            self.asr_callback = None
        return {"asr": False}

    def tts(self, p):
        if not self.asr_ready: self.asr_start({})
        text = str(p.get("text", ""))[:100].strip()
        if not text: raise ValueError("请输入要朗读的文字")
        self.asr.add_tts_data(text)
        self.last_tts = text
        return {"queued": True, "text": text, "completion": "queued-not-playback-confirmed"}

    def ai_mode(self, p):
        self.camera_start(p)
        mode = p.get("mode", "face")
        methods = {"face": "face_recognize_start", "cat": "cat_detect", "move": "move_detect", "qr": "code_scanner"}
        if mode not in methods:
            raise ValueError("Unknown AI mode")
        getattr(self.ai, methods[mode])()
        return {"mode": mode}

    def ai_read(self, p):
        if not self.camera_ready:
            raise RuntimeError("请先启用板载视觉算法")
        return {"updated": bool(self.ai.is_ai_data_updated()), "data": self.ai.get_ai_data()}

    def probe(self, p):
        import os
        return {"adapter": VERSION, "platform": sys.platform, "uname": str(os.uname()),
                "free_heap": gc.mem_free(), "exports": [x for x in dir(self.k10) if not x.startswith("_")],
                "board": "unihiker-k10", "protocol": 1, "image_deflate": self.image_deflate(),
                "car_driver": "dfr0548", "ble_auth": 1}

    def capabilities(self, p):
        result = {}
        for name in ("ai", "asr", "k10_base", "bluetooth", "network", "ml", "tflite", "espdl"):
            try:
                module = __import__(name)
                result[name] = {"available": True, "exports": [x for x in dir(module) if not x.startswith("_")]}
            except ImportError:
                result[name] = {"available": False}
        result["screen_methods"] = dir(self.k10.screen)
        result["mic_methods"] = dir(self.k10.mic)
        result["speaker_methods"] = dir(self.k10.speaker)
        return result

    def call(self, request):
        name, params = request.get("method"), request.get("params", {})
        allowed = ("probe", "capabilities", "rgb", "text", "sensors", "camera_start", "camera_stop", "camera_preview", "capture",
                   "sd", "audio_record", "audio_play", "audio_read", "wifi_connect", "ble", "ble_stop", "asr_start", "asr_stop", "tts", "ai_mode", "ai_read", "status", "screen_image_begin", "screen_image_chunk", "screen_image_commit",
                   "car_status", "car_pulse", "car_stop", "ble_provision")
        if name not in allowed:
            raise ValueError("Unknown method")
        if name in ("capture", "audio_read"):
            return getattr(self, name)(params, request.get("id"))
        return getattr(self, name)(params)


def run(board):
    import uselect
    try:
        emit({"type": "cold_test", "auto_ble": False})
    except Exception as exc:
        emit({"type": "ble_error", "error": str(exc)})
    poll = uselect.poll()
    poll.register(sys.stdin, uselect.POLLIN)
    emit({"type": "ready", "adapter": VERSION, "protocol": 1})
    line = ""
    try:
        while True:
            board.tick()
            if not poll.poll(25):
                continue
            char = sys.stdin.read(1)
            if not char:
                continue
            if char != "\n":
                line += char
                if len(line) > 8192:
                    line = ""
                continue
            request = {}
            try:
                request = json.loads(line)
                result = board.call(request)
                emit({"id": request.get("id"), "ok": True, "result": result})
            except Exception as e:
                emit({"id": request.get("id"), "ok": False, "error": str(e)})
            line = ""
    finally:
        try:
            board.k10.rgb.clear()
        except Exception:
            pass
