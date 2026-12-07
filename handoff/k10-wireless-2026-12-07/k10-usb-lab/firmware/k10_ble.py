"""Boot-time BLE transport. A connected peer must authenticate every RPC."""
import binascii
import json
import os
import time
from ble_protocol import METHODS, equal, tag


def random_hex(size):
    return binascii.hexlify(os.urandom(size)).decode()


class BluetoothControl:
    def __init__(self, board):
        import bluetooth
        import machine

        self.board = board
        self.device_id = binascii.hexlify(machine.unique_id()).decode()
        try:
            with open("/.forme-ble-key", "r") as file:
                key = file.read().strip()
            if len(binascii.unhexlify(key)) != 16:
                raise ValueError("Invalid BLE key")
        except (OSError, ValueError):
            key = random_hex(16)
            with open("/.forme-ble-key", "w") as file:
                file.write(key)
        self.key_text = key
        self.key = binascii.unhexlify(key)
        self.ble = bluetooth.BLE()
        self.ble.active(True)
        service = bluetooth.UUID("6e400001-b5a3-f393-e0a9-e50e24dcca9e")
        tx = (bluetooth.UUID("6e400003-b5a3-f393-e0a9-e50e24dcca9e"), bluetooth.FLAG_NOTIFY)
        rx = (bluetooth.UUID("6e400002-b5a3-f393-e0a9-e50e24dcca9e"), bluetooth.FLAG_WRITE)
        ((self.tx, self.rx),) = self.ble.gatts_register_services(((service, (tx, rx)),))
        self.ble.gatts_set_buffer(self.rx, 2048, True)
        self.advertisement = b"\x02\x01\x06\x11\x07" + bytes(service)
        self.peer = None
        self.nonce = None
        self.last_id = 0
        self.input = b""
        self.lines = []
        self.hold_at = None
        self.enrollment = "waiting"
        self.next_buttons = time.ticks_ms()
        self.irq_callback = self.irq
        self.ble.irq(self.irq_callback)
        self.advertise()

    def advertise(self):
        self.ble.gap_advertise(100000, adv_data=self.advertisement, resp_data=b"\x0a\x09Forme-K10")

    def irq(self, event, data):
        if event not in (1, 2, 3):
            return
        peer = data[0]
        if event == 1:
            if self.peer is None:
                self.peer = peer
            elif self.peer != peer:
                self.ble.gap_disconnect(peer)
        elif event == 2 and self.peer == peer:
            self.peer = None
            self.nonce = None
            self.input = b""
            self.lines = []
            if self.ble.active():
                self.advertise()
        elif event == 3 and peer == self.peer and data[1] == self.rx:
            self.input += self.ble.gatts_read(self.rx)
            if len(self.input) > 2048:
                self.input = b""
            while b"\n" in self.input:
                line, self.input = self.input.split(b"\n", 1)
                if len(self.lines) < 2:
                    self.lines.append((peer, line))

    def execute(self, peer, request):
        if request.get("method") == "hello":
            self.nonce = random_hex(16)
            self.last_id = 0
            return {"device_id": self.device_id, "nonce": self.nonce, "auth": 1}
        body = request.get("body")
        if not self.nonce or not isinstance(body, str) or not equal(
            tag(self.key, "request", self.nonce, body), request.get("mac")
        ):
            raise ValueError("蓝牙授权码无效，请长按板上 A 键查看授权码")
        inner = json.loads(body)
        identifier = inner.get("id")
        if type(identifier) is not int or identifier != request.get("id") or identifier <= self.last_id:
            raise ValueError("蓝牙请求已过期")
        self.last_id = identifier
        method = inner.get("method")
        if method not in METHODS:
            raise ValueError("该功能请通过 USB 使用")
        if method == "car_pulse":
            params = inner.get("params", {})
            return self.board.car_driver().pulse(
                params["motors"], params["duration_ms"], lambda: self.peer == peer
            )
        return self.board.call(inner)

    def tick(self):
        if self.lines:
            peer, line = self.lines.pop(0)
            if peer == self.peer:
                self.reply(peer, line)
        now = time.ticks_ms()
        if time.ticks_diff(now, self.next_buttons) >= 100:
            self.next_buttons = now
            try:
                pressed = self.board.button("a").status() == 1
                if not pressed:
                    self.hold_at = None
                elif self.hold_at is None:
                    self.hold_at = now
                elif self.hold_at != -1 and time.ticks_diff(now, self.hold_at) >= 1500:
                    parts = [self.key_text[index:index+8] for index in range(0, 32, 8)]
                    self.board.text({"font_size": 24, "text": "蓝牙授权码\n" + "\n".join(parts)})
                    self.hold_at = -1
                    self.enrollment = "shown"
            except Exception:
                self.enrollment = "failed"

    def reply(self, peer, line):
        request = {}
        try:
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                raise ValueError("蓝牙请求格式无效")
            request = parsed
            result = self.execute(peer, request)
            reply = {"id": request.get("id"), "ok": True, "result": result}
            if request.get("method") != "hello":
                body = json.dumps(reply)
                reply = {"id": request["id"], "body": body,
                         "mac": tag(self.key, "reply", self.nonce, body)}
        except Exception as exc:
            reply = {"id": request.get("id"), "ok": False, "error": str(exc)}
        if type(reply.get("id")) is not int:
            return
        payload = (json.dumps(reply) + "\n").encode()
        for offset in range(0, len(payload), 20):
            if self.peer != peer:
                break
            try:
                self.ble.gatts_notify(peer, self.tx, payload[offset:offset+20])
            except OSError:
                break
            time.sleep_ms(8)
