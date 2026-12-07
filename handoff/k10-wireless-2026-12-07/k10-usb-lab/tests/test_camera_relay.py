import gzip
import http.client
import threading
import unittest
from unittest.mock import patch

from camera_relay import FRESH_FOR, HEIGHT, WIDTH, Frames, listen


class CameraViewerTests(unittest.TestCase):
    def test_frame_response_reports_dark_bright_and_stale_frames(self):
        frames = Frames()
        with listen('127.0.0.1', 0, frames) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                connection = http.client.HTTPConnection(*server.server_address, timeout=3)

                def frame_request(encoding='identity'):
                    connection.request('GET', '/frame.bmp', headers={'Accept-Encoding': encoding})
                    response = connection.getresponse()
                    return response.status, response.headers, response.read()

                status, headers, _ = frame_request()
                self.assertEqual((status, headers['X-K10-Frame']), (503, '0'))

                frames.store(b'\x00\x00' * (WIDTH * HEIGHT))
                status, headers, compressed = frame_request('gzip')
                self.assertEqual((status, headers['X-K10-Frame'], headers['X-K10-Low-Light']), (200, '1', '1'))
                self.assertEqual(headers['Content-Encoding'], 'gzip')
                _, _, bitmap = frame_request()
                self.assertEqual(gzip.decompress(compressed), bitmap)
                self.assertEqual(bitmap[:2], b'BM')

                frames.store(b'\xff\xff' * (WIDTH * HEIGHT))
                status, headers, _ = frame_request()
                self.assertEqual((status, headers['X-K10-Frame'], headers['X-K10-Low-Light']), (200, '2', '0'))

                with patch('camera_relay.time.monotonic', return_value=frames.last + FRESH_FOR):
                    status, headers, _ = frame_request()
                self.assertEqual((status, headers['X-K10-Frame']), (503, '2'))
            finally:
                server.shutdown()
                thread.join()
