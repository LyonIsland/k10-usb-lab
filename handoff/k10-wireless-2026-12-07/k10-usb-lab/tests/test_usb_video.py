import http.client
from io import BytesIO
import json
from threading import Thread
import unittest
from unittest.mock import patch

from console_server import ConsoleHTTPServer, handler
from demo_console import DemoConsole
from usb_video import USBVideo, check_menu
from validate_usb_video import HEADER

# Protocol fixture. The SOF describes 160x120, independent of JPEG entropy decoding.
JPEG = b'\xff\xd8\xff\xc0\x00\x08\x08\x00\x78\x00\xa0\x03\xff\xd9'


class SerialFixture(BytesIO):
    def __init__(self, inbound):
        super().__init__(inbound)
        self.outbound = []

    def write(self, data):
        self.outbound.append(data)
        return len(data)


class USBVideoTests(unittest.TestCase):
    def test_preflight_rejects_an_active_wireless_application(self):
        port = SerialFixture(b'@K10 {"id":"usb-video-menu","result":{"mode":"development"}}\n')
        with self.assertRaisesRegex(RuntimeError, 'A/B'):
            check_menu(port)
        self.assertIn(b'lab_status', port.outbound[0])

    def test_receive_publishes_only_the_latest_complete_frame(self):
        receiver = USBVideo()
        receiver.phase = 'starting'
        frame = HEADER.pack(b'K10F', 0, len(JPEG), 0, 0, 0, 0) + JPEG
        latest = HEADER.pack(b'K10F', 1, len(JPEG), 0, 0, 0, 0) + JPEG
        end = HEADER.pack(b'K10E', 2, 0, 0, 0, 0, 0)
        port = SerialFixture(frame + latest + end)
        receiver.receive(port, 160, 120)
        self.assertEqual(port.outbound, [b'H'])
        self.assertEqual(receiver.next_frame(0, 0), (2, JPEG))
        receiver.halt()
        self.assertIsNone(receiver.next_frame(0, 2))

    def test_stop_signal_and_bad_dimensions(self):
        receiver = USBVideo()
        receiver.stop.set()
        port = SerialFixture(HEADER.pack(b'K10E', 0, 0, 0, 0, 0, 0))
        receiver.receive(port, 160, 120)
        self.assertEqual(port.outbound, [b'S'])
        frame = HEADER.pack(b'K10F', 0, len(JPEG), 0, 0, 0, 0) + JPEG
        with self.assertRaisesRegex(ValueError, '尺寸'):
            receiver.receive(SerialFixture(frame), 240, 320)

    def test_console_state_and_mjpeg(self):
        demo = DemoConsole()
        with ConsoleHTTPServer(('127.0.0.1', 0), None) as server:
            host = '127.0.0.1:%d' % server.server_port
            server.RequestHandlerClass = handler(None, {host}, demo)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch('usb_video.usb_ports', return_value=['COM6']):
                    connection = http.client.HTTPConnection(host, timeout=3)
                    connection.request('GET', '/api/demo/usb/state')
                    with connection.getresponse() as response:
                        self.assertEqual(json.loads(response.read())['ports'], ['COM6'])
                    with demo.usb.condition:
                        demo.usb.phase, demo.usb.frame, demo.usb.count = 'playing', JPEG, 7
                    connection.request('GET', '/api/demo/usb/stream')
                    with connection.getresponse() as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.readline(), b'--k10frame\r\n')
                        headers = http.client.parse_headers(response)
                        self.assertEqual(headers['X-K10-Frame'], '7')
                        self.assertEqual(response.read(int(headers['Content-Length'])), JPEG)
                    demo.usb.halt()
                    connection.close()
            finally:
                server.shutdown()
                thread.join()
