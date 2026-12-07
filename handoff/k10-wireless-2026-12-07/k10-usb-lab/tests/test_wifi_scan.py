"""Provisioning must discover networks without interfering with a join."""
from pathlib import Path
import runpy
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


SOURCE = Path(__file__).resolve().parents[1] / 'firmware/project_program.py'
portal = runpy.run_path(str(SOURCE))
CameraWeb = portal['CameraWeb']
NODE = shutil.which('node')


def record(ssid, signal=-60, channel=6, security=3, hidden=False):
    return ssid, b'bssid', channel, signal, security, hidden


class WifiScanTests(unittest.TestCase):
    def test_results_preserve_ssids_and_use_strongest_match(self):
        results = portal['visible_networks']([
            record('[现场网络名称已移除]'.encode(), -61, 1),
            record(b'Guest ', -55, security=0),
            record('[现场网络名称已移除]'.encode(), -38, 11),
            record(b'Hidden', hidden=True), record(b'Five GHz', channel=36),
            record(b'k1001'), record(b'\xff'), record(b''),
        ], 'k1001')
        self.assertEqual(results, [
            {'ssid': '[现场网络名称已移除]', 'channel': 11, 'rssi': -38, 'secure': True},
            {'ssid': 'Guest ', 'channel': 6, 'rssi': -55, 'secure': False},
        ])

    def test_results_are_bounded(self):
        rows = [record(('ap%d' % i).encode(), -100 + i) for i in range(64)]
        results = portal['visible_networks'](rows, '')
        self.assertEqual(len(results), portal['MAX_SCAN_NETWORKS'])
        self.assertEqual([entry['rssi'] for entry in results], list(range(-37, -53, -1)))

    def test_scan_request_is_restricted_to_the_provisioning_ap_and_token(self):
        web = CameraWeb.__new__(CameraWeb)
        web.setup_token = 'test-token'
        web.queue_scan = Mock()
        web.json_response = Mock()
        for on_ap, token, status in (
            (False, b'test-token', '403 Forbidden'), (True, b'other', '403 Forbidden'),
            (True, b'test-token', '202 Accepted'),
        ):
            client = {'parsed': (b'POST', b'/scan', {b'x-setup-token': token}, b''),
                      'can_configure': on_ap}
            with patch.object(portal['time'], 'ticks_ms', return_value=0, create=True):
                web.route(client)
            self.assertEqual(web.json_response.call_args.args[1], status)
        web.queue_scan.assert_called_once_with(0)

    def test_scan_waits_for_connection_and_reuses_results_during_cooldown(self):
        web = CameraWeb.__new__(CameraWeb)
        web.ap_ssid = 'k1001'
        web.network_stage = 'poll'
        web.scan_completed_at = web.scan_queued_at = None
        web.wifi_state = 'connecting'
        station = SimpleNamespace(scan=Mock(return_value=[record(b'hotspot')]))
        web.station = lambda: station
        with patch.object(portal['time'], 'ticks_diff', lambda a, b: a - b, create=True), \
                patch.object(portal['time'], 'ticks_ms', return_value=920, create=True):
            web.queue_scan(0)
            web.scan_if_due(600)
            station.scan.assert_not_called()
            web.wifi_state = 'retry'
            web.scan_if_due(900)
            station.scan.assert_called_once()
            self.assertEqual(web.scan_networks[0]['ssid'], 'hotspot')
            self.assertEqual(web.network_stage, 'poll')
            web.queue_scan(1500)
            self.assertIsNone(web.scan_queued_at)
            web.queue_scan(920 + portal['SCAN_COOLDOWN_MS'])
            self.assertIsNotNone(web.scan_queued_at)

    def test_previous_disconnect_status_does_not_abort_a_new_connection(self):
        web = CameraWeb.__new__(CameraWeb)
        web.credentials = {'ssid': 'hotspot', 'password': 'test-password'}
        web.wlan = SimpleNamespace(active=lambda: True, isconnected=lambda: False,
                                   status=Mock(return_value=201))
        web.wifi_started = 0
        web.wifi_state = 'connecting'
        web.retry_network = Mock()
        with patch.object(portal['time'], 'ticks_diff', lambda a, b: a - b, create=True), \
                patch.dict('sys.modules', network=SimpleNamespace(STAT_NO_AP_FOUND=201)):
            web.poll_network(300)
            web.retry_network.assert_not_called()
            web.wlan.status.assert_not_called()
            web.poll_network(portal['WIFI_CONNECT_TIMEOUT_MS'])
            web.retry_network.assert_called_once_with(portal['WIFI_CONNECT_TIMEOUT_MS'], 'No AP found (201)')

    @unittest.skipUnless(NODE, 'Node.js is needed for the provisioning browser script')
    def test_browser_submits_the_selected_name_and_entered_password(self):
        page = portal['SETUP_PAGE'].decode()
        script = page.split('<script>', 1)[1].split('</script>', 1)[0]
        harness = r"""
const assert = require('node:assert/strict');
const script = require('node:fs').readFileSync(0, 'utf8');
function element() {
  return {value: '', children: [], append(child) {this.children.push(child)},
          replaceChildren() {this.children = []}, focus() {this.focused = true}};
}
const ids = ['form', 'ssid', 'password', 'status', 'submit', 'address', 'scan', 'rescan', 'scan-status', 'networks'];
const fields = Object.fromEntries(ids.map(id => [id, element()]));
const requests = [];
const alerts = [];
let poll;
let scanState = 'idle';
const ssid = '[现场网络名称已移除]';
const sandbox = {
  AbortController, TextEncoder, setTimeout, clearTimeout, alert(message) {alerts.push(message)},
  setInterval(fn) {poll = fn},
  document: {getElementById(id) {return fields[id]}, createElement: element, addEventListener() {}},
  async fetch(url, options) {
    requests.push({url, options});
    if (url === '/scan') scanState = 'queued';
    const status = {ssid, token: 'test-token', can_configure: true, wifi_state: 'retry', wifi_status: 201,
                    scan_state: scanState, networks: scanState === 'done' ? [{ssid, rssi: -42, secure: true}] : []};
    return {ok: true, json: async () => url === '/status' ? status : {accepted: true}};
  },
};
(async () => {
  require('node:vm').runInNewContext(script, sandbox);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests[1].url, '/scan');
  assert.equal(requests[1].options.headers['X-Setup-Token'], 'test-token');
  scanState = 'done';
  await poll();
  assert.equal(fields.scan.hidden, false);
  assert.match(fields.status.textContent, /扫描到了这个热点/);
  fields.password.value = 'old-password';
  fields.networks.children[0].children[0].onclick();
  assert.equal(fields.ssid.value, ssid);
  assert.equal(fields.password.value, '');
  assert.equal(fields.password.focused, true);
  await fields.form.onsubmit({preventDefault() {}});
  assert.equal(alerts.length, 1);
  assert.ok(!requests.some(request => request.url === '/configure'));
  fields.password.value = 'test-password';
  await fields.form.onsubmit({preventDefault() {}});
  const submission = requests.find(request => request.url === '/configure');
  assert.deepEqual(JSON.parse(submission.options.body), {ssid, password: 'test-password'});
  assert.equal(fields.password.value, '');
})().catch(error => {console.error(error); process.exitCode = 1});
"""
        result = subprocess.run([NODE, '-e', harness], input=script, text=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
