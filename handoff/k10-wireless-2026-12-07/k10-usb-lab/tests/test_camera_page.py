"""Verify the board's browser camera script with injected transport conditions."""

import ast
from pathlib import Path
import shutil
import subprocess
import unittest


BOARD_SOURCE = Path(__file__).resolve().parents[1] / 'firmware/project_program.py'
NODE = shutil.which('node')
HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const rendered = [];
const context = {
  createImageData: (w, h) => ({data: new Uint8ClampedArray(w * h * 4)}),
  putImageData: (image) => rendered.push(Array.from(image.data.slice(0, 12))),
};
const elements = {
  view: {width: 160, height: 120, getContext: () => context}, state: {}, stamp: {}, toggle: {},
};
const events = new Map();
const timers = new Map();
const replies = [];
let timerId = 0;
let requests = 0;
const document = {
  hidden: false,
  getElementById: (key) => elements[key],
  addEventListener: (key, fn) => events.set(key, fn),
};
const sandbox = {
  document, AbortController,
  setTimeout(fn, delay) { const id = ++timerId; timers.set(id, {fn, delay}); return id; },
  clearTimeout(id) { timers.delete(id); },
  fetch(url, {signal}) {
    assert.ok(url.startsWith('/frame?'));
    requests++;
    assert.ok(replies.length, 'Unexpected fetch');
    const reply = replies.shift();
    if (reply === 'wait') {
      return new Promise((resolve, reject) => signal.addEventListener('abort',
        () => reject(Object.assign(new Error('Aborted'), {name: 'AbortError'})), {once: true}));
    }
    return Promise.resolve(reply);
  },
};
const flush = () => new Promise(resolve => setImmediate(resolve));
const takeTimer = (delay) => {
  const active = [...timers.entries()].find(([, timer]) => timer.delay === delay);
  assert.ok(active, 'Timer not scheduled for ' + delay);
  timers.delete(active[0]);
  active[1].fn();
};
const valid = new Uint8Array(38400);
valid.set([0xf8, 0, 0x07, 0xe0, 0, 0x1f]);  // Red, green, blue RGB565.
const frame = bytes => ({ok: true, arrayBuffer: async () => bytes.buffer});
(async () => {
  replies.push({ok: false, text: async () => 'frame not ready'});
  vm.runInNewContext(source, sandbox);
  await flush();
  assert.match(elements.state.textContent, /连接中断.*frame not ready/);
  assert.equal(rendered.length, 0);

  replies.push(frame(valid.subarray(0, 2).slice()));
  takeTimer(1500);
  await flush();
  assert.match(elements.state.textContent, /画面数据不完整/);
  assert.equal(rendered.length, 0);

  replies.push('wait');
  takeTimer(1500);
  takeTimer(12000);
  await flush();
  assert.match(elements.state.textContent, /请求超时/);

  replies.push(frame(valid));
  takeTimer(1500);
  await flush();
  assert.equal(elements.state.textContent, '画面已连接');
  assert.deepEqual(rendered[0], [255,0,0,255,0,255,0,255,0,0,255,255]);

  replies.push('wait');
  takeTimer(500);
  elements.toggle.onclick();
  await flush();
  assert.equal(elements.state.textContent, '已暂停查看');
  assert.equal(rendered.length, 1);
  const pausedRequests = requests;

  document.hidden = true;
  elements.toggle.onclick();
  events.get('visibilitychange')();
  await flush();
  assert.equal(requests, pausedRequests);

  replies.push(frame(valid));
  document.hidden = false;
  events.get('visibilitychange')();
  await flush();
  assert.equal(elements.state.textContent, '画面已连接');
  assert.equal(rendered.length, 2);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(NODE, "Node is required to execute the camera page JavaScript")
class CameraPageTests(unittest.TestCase):
    def test_recovers_from_503_truncation_timeout_and_background_pause(self):
        tree = ast.parse(BOARD_SOURCE.read_text(encoding='utf8'))
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == 'CAMERA_PAGE'
                                  for target in node.targets))
        page = ast.literal_eval(assignment.value.func.value)
        script = page.split('<script>', 1)[1].split('</script>', 1)[0]
        result = subprocess.run([NODE, '-e', HARNESS], input=script, text=True,
                                capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
