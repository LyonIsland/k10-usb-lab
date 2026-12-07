"""Keep the newest K10 frame in RAM and serve a read-only camera viewer."""
import argparse
import gzip
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import struct
import threading
import time
from urllib.parse import urlsplit

WIDTH, HEIGHT = 160, 120
FRAME_BYTES = WIDTH * HEIGHT * 2
FRESH_FOR = 8
TUNNEL_URL = re.compile(rb'^([a-z0-9.-]+) tunneled with tls termination, https://\1/?\s*$', re.M)

PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>K10 摄像头</title>
<style>
:root{color-scheme:dark;font:15px system-ui;background:#10151b;color:#edf2f5}
body{max-width:760px;margin:64px auto;padding:0 22px}header{display:flex;align-items:center;justify-content:space-between;gap:16px}h1{font-size:28px;margin:0}#status{font-size:14px;color:#a5cbd1}
main{margin:24px 0 12px;background:#1a242d;border:1px solid #344552;border-radius:14px;overflow:hidden;display:grid;place-items:center;aspect-ratio:4/3}img{width:100%;image-rendering:pixelated}
#placeholder{color:#9caeb7}footer{color:#9caeb7;font-size:13px}
</style>
<header><h1>K10 摄像头</h1><span id="status" role="status">正在连接</span></header>
<main><img id="frame" alt="K10 实时画面" hidden><span id="placeholder">等待 K10 推送画面</span></main>
<footer id="details">160 × 120</footer>
<script>
let image=document.getElementById('frame');
const label=document.getElementById('status');
const placeholder=document.getElementById('placeholder'), details=document.getElementById('details');
let imageURL;
function unavailable(status, message) {
  label.textContent=status;
  details.textContent=imageURL?'160 × 120 · 保留最后一帧':'160 × 120';
  placeholder.textContent=message;
  placeholder.hidden=!!imageURL;
}
async function refresh() {
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),20000);
  let nextURL;
  try {
    const response=await fetch('/frame.bmp',{cache:'no-store',signal:controller.signal});
    const frames=Number(response.headers.get('X-K10-Frame'));
    if(response.status===503) {
      unavailable(frames?'画面已中断':'等待设备', '等待 K10 推送画面');
      return;
    }
    if(!response.ok)throw Error();
    nextURL=URL.createObjectURL(await response.blob());
    const next=new Image();
    next.id=image.id;
    next.alt=image.alt;
    next.src=nextURL;
    await next.decode();
    image.replaceWith(next);
    image=next;
    if(imageURL)URL.revokeObjectURL(imageURL);
    imageURL=nextURL;
    nextURL=undefined;
    placeholder.hidden=true;
    const dark=response.headers.get('X-K10-Low-Light')==='1';
    label.textContent=dark?'画面过暗':'正在接收画面';
    details.textContent='160 × 120 · 已接收 '+frames+' 帧'+(dark?' · 请检查镜头遮挡或环境光线':'');
  } catch {
    unavailable('画面加载失败','正在重试');
  } finally {
    if(nextURL)URL.revokeObjectURL(nextURL);
    clearTimeout(timeout);
    setTimeout(refresh,900);
  }
}
refresh();
</script></html>""".encode()


def to_bitmap(frame):
    pixels = bytearray(WIDTH * HEIGHT * 3)
    pixel_count = WIDTH * HEIGHT
    luminance_sum = dark_pixels = 0
    for index in range(pixel_count):
        color = (frame[2 * index] << 8) | frame[2 * index + 1]
        offset = index * 3
        blue = (color & 31) * 255 // 31
        green = ((color >> 5) & 63) * 255 // 63
        red = (color >> 11) * 255 // 31
        pixels[offset], pixels[offset + 1], pixels[offset + 2] = blue, green, red
        luminance = (299 * red + 587 * green + 114 * blue) // 1000
        luminance_sum += luminance
        dark_pixels += luminance <= 32
    # A negative height tells BMP readers the first row is the top row.
    file_header = struct.pack('<2sIHHI', b'BM', 54 + len(pixels), 0, 0, 54)
    image_header = struct.pack('<IiiHHIIiiII', 40, WIDTH, -HEIGHT, 1, 24, 0, len(pixels), 0, 0, 0, 0)
    low_light = luminance_sum <= 24 * pixel_count and 10 * dark_pixels >= 9 * pixel_count
    return file_header + image_header + pixels, low_light


def tunnel_url(log_file):
    if log_file is None:
        return None
    try:
        with log_file.open('rb') as log:
            end = log.seek(0, 2)
            log.seek(max(0, end - 65536))
            matches = TUNNEL_URL.findall(log.read(65536))
    except OSError:
        return None
    if matches:
        host = matches[-1]
        if host.endswith(b'.lhr.life') and len(host) <= 110:
            return 'https://' + host.decode('ascii') + '/'
    return None


class Frames:
    def __init__(self):
        self.lock = threading.Lock()
        self.image = None
        self.compressed_image = None
        self.low_light = None
        self.checksum = None
        self.count = 0
        self.last = None

    def store(self, frame):
        image, low_light = to_bitmap(frame)
        compressed_image = gzip.compress(image, compresslevel=1, mtime=0)
        with self.lock:
            self.image = image
            self.compressed_image = compressed_image
            self.low_light = low_light
            self.checksum = sha256(frame).hexdigest()
            self.count += 1
            self.last = time.monotonic()
            return self.count

    def snapshot(self, use_gzip=False):
        with self.lock:
            age = round(time.monotonic() - self.last, 2) if self.last is not None else None
            fresh = age is not None and age < FRESH_FOR
            image = self.compressed_image if use_gzip else self.image
            return {'frames': self.count, 'age_s': age, 'fresh': fresh, 'low_light': self.low_light,
                    'frame_sha256': self.checksum, 'width': WIDTH, 'height': HEIGHT}, image if fresh else None


class RelayHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/state':
            state, _ = self.server.frames.snapshot()
            self.reply(200, 'application/json', json.dumps(state).encode())
        elif path == '/frame.bmp' and self.server.upload_key is None:
            encoding = self.headers.get('Accept-Encoding', '')
            use_gzip = any(item.strip().lower() == 'gzip' for item in encoding.split(','))
            state, image = self.server.frames.snapshot(use_gzip)
            headers = {'X-K10-Frame': str(state['frames']), 'Vary': 'Accept-Encoding'}
            if image is None:
                return self.reply(503, headers=headers)
            headers['X-K10-Low-Light'] = '1' if state['low_light'] else '0'
            if use_gzip:
                headers['Content-Encoding'] = 'gzip'
            self.reply(200, 'image/bmp', image, headers=headers)
        elif path == '/' and self.server.upload_key is None:
            self.reply(200, 'text/html; charset=utf-8', PAGE)
        else:
            self.reply(404)

    def do_POST(self):
        if self.path != '/ingest' or self.server.upload_key is None:
            return self.reply(404)
        supplied = self.headers.get('Authorization', '').encode()
        if not hmac.compare_digest(supplied, b'Bearer ' + self.server.upload_key):
            return self.reply(403)
        if (self.headers.get('Content-Type') != 'application/octet-stream'
                or self.headers.get('Content-Length') != str(FRAME_BYTES)
                or self.headers.get('Transfer-Encoding')):
            return self.reply(400)
        frame = self.rfile.read(FRAME_BYTES)
        if len(frame) != FRAME_BYTES:
            return self.reply(400)
        count = self.server.frames.store(frame)
        if count == 1 or count % 30 == 0:
            print('K10 frames:', count, flush=True)
        view_url = tunnel_url(self.server.tunnel_log)
        self.reply(204, headers={'X-K10-View-URL': view_url} if view_url else None)

    def reply(self, status, kind='text/plain', body=b'', headers=None):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, *args):
        pass


def listen(host, port, frames, upload_key=None, tunnel_log=None):
    server = ThreadingHTTPServer((host, port), RelayHandler)
    server.frames = frames
    server.upload_key = upload_key
    server.tunnel_log = tunnel_log
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lan-host', required=True)
    parser.add_argument('--upload-port', type=int, default=8768)
    parser.add_argument('--viewer-port', type=int, default=8769)
    parser.add_argument('--token-file', type=Path, required=True)
    parser.add_argument('--localhost-run-log', type=Path,
                        help='Send the current localhost.run address back to the K10')
    args = parser.parse_args()
    key = args.token_file.read_bytes().strip()
    if len(key) != 64 or any(byte not in b'0123456789abcdef' for byte in key):
        parser.error('Expected a 64-character hex upload token')
    frames = Frames()
    with listen(args.lan_host, args.upload_port, frames, key, args.localhost_run_log) as uploader:
        with listen('127.0.0.1', args.viewer_port, frames) as viewer:
            thread = threading.Thread(target=uploader.serve_forever, daemon=True)
            thread.start()
            print('LAN ingest:', uploader.server_address, 'Viewer:', viewer.server_address, flush=True)
            try:
                viewer.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                uploader.shutdown()
                thread.join()


if __name__ == '__main__':
    main()
