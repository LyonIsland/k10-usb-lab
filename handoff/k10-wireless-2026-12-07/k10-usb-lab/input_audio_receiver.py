"""Collect K10 PCM via local Wi-Fi and optionally preview recent audio in a browser."""

import argparse
from collections import deque
import hashlib
import http.client
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import struct
import threading
import time
import wave

from apps.sensor_lab.audio import BATCH_BLOCKS, BLOCK_BYTES, CHANNELS, HEADER, MAGIC, RATE, SAMPLES_PER_BLOCK

HEADER_SIZE = struct.calcsize(HEADER)
MAX_AUDIO_RESPONSE = HEADER_SIZE + BATCH_BLOCKS * (4 + BLOCK_BYTES)


def decode(data):
    if len(data) < HEADER_SIZE:
        raise ValueError('Audio header truncated')
    magic, rate, session, first, channels, count = struct.unpack_from(HEADER, data)
    if (magic, rate, channels) != (MAGIC, RATE, CHANNELS) or not 1 <= count <= BATCH_BLOCKS or not session or first < 1:
        raise ValueError('Unsupported audio format')
    if len(data) != HEADER_SIZE + count * (4 + BLOCK_BYTES):
        raise ValueError('Audio payload size mismatch')
    result = []
    for index in range(count):
        start = HEADER_SIZE + index * (4 + BLOCK_BYTES)
        stamp = struct.unpack_from('<I', data, start)[0]
        result.append((first + index, stamp, data[start + 4:start + 4 + BLOCK_BYTES]))
    return session, result


class AudioReceiver:
    def __init__(self, host, token):
        self.host = host
        self.token = token
        self.lock = threading.Lock()
        self.frames = deque(maxlen=64)
        self.cursor = 0
        self.session = 0
        self.blocks = 0
        self.missing = 0
        self.restarts = 0
        self.first_at = self.last_at = None
        self.last_tick = None
        self.max_device_interval_ms = 0
        self.max_adjacent_capture_gap_ms = 0
        self.max_arrival_interval_ms = 0
        self.errors = []
        self.digest = hashlib.sha256()
        self.peak = [0, 0]

    def status(self):
        with self.lock:
            dt = self.last_at - self.first_at if self.last_at is not None else 0
            return {'blocks': self.blocks, 'bytes': self.blocks * BLOCK_BYTES, 'last_seq': self.cursor,
                    'missing_blocks': self.missing, 'detected_resets': self.restarts,
                    'max_capture_gap_ms': self.max_device_interval_ms,
                    'max_adjacent_capture_gap_ms': self.max_adjacent_capture_gap_ms,
                    'max_network_gap_ms': self.max_arrival_interval_ms,
                    'nominal_pcm_seconds': round(self.blocks * SAMPLES_PER_BLOCK / RATE, 3),
                    'observed_span_s': round(dt, 3), 'peak': self.peak[:],
                    'payload_sha256': self.digest.hexdigest(), 'last_errors': self.errors[-5:]}

    def record(self, session, frames, now):
        with self.lock:
            self.session = session
            if self.last_at is not None:
                self.max_arrival_interval_ms = max(self.max_arrival_interval_ms, round((now - self.last_at) * 1000))
            for seq, ticks, pcm in frames:
                if self.cursor:
                    self.missing += max(0, seq - self.cursor - 1)
                if self.last_tick is not None:
                    delay = (ticks - self.last_tick) % (1 << 30)
                    self.max_device_interval_ms = max(self.max_device_interval_ms, delay)
                    if seq == self.cursor + 1:
                        self.max_adjacent_capture_gap_ms = max(self.max_adjacent_capture_gap_ms, delay)
                self.last_tick = ticks
                self.cursor = seq
                self.blocks += 1
                self.digest.update(pcm)
                for offset in range(0, len(pcm), 16):
                    left, right = struct.unpack_from('<hh', pcm, offset)
                    self.peak[0] = max(self.peak[0], abs(left))
                    self.peak[1] = max(self.peak[1], abs(right))
                self.frames.append(pcm)
            self.last_at = now
            if self.first_at is None:
                self.first_at = now

    def pull(self):
        connection = http.client.HTTPConnection(self.host, timeout=4)
        try:
            connection.request('GET', '/sensor-lab/audio/%d/%d' % (self.session, self.cursor),
                               headers={'X-K10-Audio-Token': self.token})
            response = connection.getresponse()
            if response.status == 409:
                with self.lock:
                    self.cursor = 0
                    self.session = 0
                    self.last_tick = None
                    self.frames.clear()
                    self.restarts += 1
                return False
            if response.status == 204:
                return False
            if response.status != 200:
                raise RuntimeError('Audio HTTP %d' % response.status)
            data = response.read(MAX_AUDIO_RESPONSE + 1)
            session, frames = decode(data)
            self.record(session, frames, time.monotonic())
            return True
        finally:
            connection.close()

    def run(self, stop):
        while not stop.is_set():
            try:
                if not self.pull():
                    stop.wait(.025)
            except (OSError, ValueError, RuntimeError, http.client.HTTPException) as exc:
                with self.lock:
                    self.errors = (self.errors + [str(exc)])[-5:]
                stop.wait(.35)

    def wav(self):
        with self.lock:
            pcm = b''.join(self.frames)
        result = io.BytesIO()
        with wave.open(result, 'wb') as wav:
            wav.setnchannels(CHANNELS)
            wav.setsampwidth(2)
            wav.setframerate(RATE)
            wav.writeframes(pcm)
        return result.getvalue()


PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>K10 音频输入</title>
<h1>K10 音频输入</h1>
<button id="play">试听最近四秒</button>
<audio id="audio" controls></audio><pre id="state"></pre>
<script>
const audio=document.getElementById('audio');
document.getElementById('play').onclick=()=>{audio.src='/audio.wav?t='+Date.now();audio.play().catch(()=>{});};
async function update(){
 try{
   const r=await fetch('/state',{cache:'no-store'});
   if(!r.ok)throw Error();
   const s=await r.json();
   document.getElementById('state').textContent=JSON.stringify(s,null,2);
 }catch{document.getElementById('state').textContent='等待接收器';}
 setTimeout(update,900);
}
update();</script>""".encode()


def serve(receiver, port=8771):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path == '/':
                mime, payload = 'text/html; charset=utf-8', PAGE
            elif path == '/state':
                mime, payload = 'application/json', json.dumps(receiver.status()).encode()
            elif path == '/audio.wav':
                mime, payload = 'audio/wav', receiver.wav()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    stop = threading.Event()
    thread = threading.Thread(target=receiver.run, args=(stop,), daemon=True)
    with ThreadingHTTPServer(('127.0.0.1', port), Handler) as server:
        thread.start()
        print('K10 audio preview: http://127.0.0.1:%d/' % port, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            thread.join(5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--receiver-config', required=True, type=Path,
                        help='receiver.json from the selected local test run')
    parser.add_argument('--port', type=int, default=8771)
    args = parser.parse_args()
    config = json.loads(args.receiver_config.read_text(encoding='utf8'))
    serve(AudioReceiver(args.host, config['audio_token']), args.port)
