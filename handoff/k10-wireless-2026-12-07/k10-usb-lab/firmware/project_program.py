"""K10 热点网页配网与摄像头。所有项目代码由 Forme 打包到程序分区。

接口依据：DFRobot/K10_Micropython 的 k10_base.Camera / Screen。
直接使用 Camera，避免 ai.init_ai() 载入识别模型与 Wi-Fi 争用资源。
摄像头原始 RGB565 为高字节在前；厂家 Screen 显示时会交换字节。
HTTP 仅在设备网络内提供画面，不上传云端。实板固件兼容性需烧录验收。
"""
import time
import socket
import errno
import json

K10_EARLY_AP = True
PORT = 80
# 配置在实板运行时写入设备文件系统；项目源码不再内置路由器凭据。
CONFIG_PATH = '/forme_wifi.json'
MAX_HEADER = 2048
MAX_BODY = 1024
WIFI_CONNECT_TIMEOUT_MS = 20000
WIFI_RETRY_MS = 5000
SCAN_COOLDOWN_MS = 8000
MAX_SCAN_NETWORKS = 16
FRAME_BYTES = 160 * 120 * 2
CAPTURE_MS = 250
MAX_CLIENTS = 2
SEND_CHUNK = 8192

CAMERA_PAGE = '''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>K10 摄像头</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#10141b;color:#edf2f8;font:16px system-ui,sans-serif}
main{max-width:620px;margin:0 auto;padding:24px}h1{font-size:24px;margin:0 0 12px}
p{color:#b6c2d0;line-height:1.6}canvas{display:block;width:100%;max-width:360px;height:auto;margin:20px auto;background:#000;border-radius:12px}
button{padding:12px 20px;border:0;border-radius:8px;background:#d6e9ff;color:#102238;font:inherit;cursor:pointer}
#state{min-height:26px}small{display:block;margin-top:16px;color:#aab8ca}
</style><main><h1>K10 摄像头</h1><a href="/" style="color:#d6e9ff">Wi-Fi 配网</a><p>手机或电脑需与 K10 连接同一个 Wi-Fi。画面自动刷新。</p>
<div id="state" role="status" aria-live="polite">正在连接摄像头…</div>
<canvas id="view" width="160" height="120" aria-label="摄像头实时画面"></canvas>
<button id="toggle" type="button">暂停查看</button><small id="stamp">尚未收到画面</small>
</main><script>
const canvas=document.getElementById('view'),ctx=canvas.getContext('2d');
const state=document.getElementById('state'),stamp=document.getElementById('stamp');
const toggle=document.getElementById('toggle'),pixels=ctx.createImageData(canvas.width,canvas.height);
let paused=false,timer=null,controller=null,generation=0;
function decodeFrame(raw,out){
 if(raw.length!==canvas.width*canvas.height*2)throw new Error('画面数据不完整');
 for(let i=0,j=0;i<raw.length;i+=2,j+=4){
  const v=(raw[i]<<8)|raw[i+1];
  const r=(v>>11)&31,g=(v>>5)&63,b=v&31;
  out[j]=(r<<3)|(r>>2);out[j+1]=(g<<2)|(g>>4);out[j+2]=(b<<3)|(b>>2);out[j+3]=255;
 }
}
async function refresh(token){
 if(paused||document.hidden||token!==generation)return;
 const current=new AbortController();controller=current;
 const timeout=setTimeout(()=>current.abort(),12000);let delay=500;
 try{
  const res=await fetch('/frame?t='+Date.now(),{cache:'no-store',signal:current.signal});
  if(!res.ok)throw new Error((await res.text()).slice(0,120)||'摄像头暂不可用');
  const raw=new Uint8Array(await res.arrayBuffer());
  if(token!==generation||paused||document.hidden)return;
  decodeFrame(raw,pixels.data);ctx.putImageData(pixels,0,0);
  state.textContent='画面已连接';stamp.textContent='最近更新：'+new Date().toLocaleTimeString();
 }catch(error){
  if(token===generation&&!paused&&!document.hidden){
   state.textContent='连接中断，正在重试：'+(error.name==='AbortError'?'请求超时':error.message);delay=1500;
  }
 }finally{
  clearTimeout(timeout);if(controller===current)controller=null;
  if(token===generation&&!paused&&!document.hidden)timer=setTimeout(()=>refresh(token),delay);
 }
}
function restart(){
 generation++;clearTimeout(timer);if(controller)controller.abort();
 toggle.textContent=paused?'继续查看':'暂停查看';
 if(paused||document.hidden){state.textContent=paused?'已暂停查看':'页面在后台，已暂停查看';return;}
 state.textContent='正在连接摄像头…';refresh(generation);
}
toggle.onclick=()=>{paused=!paused;restart()};
document.addEventListener('visibilitychange',restart);restart();
</script></html>'''.encode('utf-8')


SETUP_PAGE = r'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>K10 Wi-Fi 配网</title>
<style>*{box-sizing:border-box}body{margin:0;background:#10141b;color:#edf2f8;font:16px system-ui,sans-serif}
main{max-width:560px;margin:auto;padding:24px}h1{font-size:24px}p{line-height:1.6;color:#bdc9d7}
label{display:block;margin-top:20px}input{display:block;width:100%;margin-top:8px;padding:12px;background:#202a37;color:#fff;border:1px solid #637085;border-radius:8px;font:inherit}
button{margin-top:24px;width:100%;padding:14px;background:#d6e9ff;color:#102238;border:0;border-radius:8px;font:inherit;cursor:pointer}button:disabled{opacity:.5}
#status{margin-top:24px;padding:16px;background:#202a37;border-radius:8px;white-space:pre-line;overflow-wrap:anywhere}
a{color:#bedcff}small{color:#bdc9d7;line-height:1.6}#address{display:block;margin:12px 0;overflow-wrap:anywhere}[hidden]{display:none!important}
.scan-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:24px}
.scan-head h2{font-size:16px;margin:0}.scan-head button{width:auto;margin:0;padding:8px 12px}
#networks{list-style:none;padding:0;margin:8px 0;max-height:220px;overflow:auto}
#networks button{margin-top:4px;padding:10px 12px;text-align:left;background:#202a37;color:#edf2f8;overflow-wrap:anywhere}
</style><main><h1>K10 Wi-Fi 配网</h1><p>连接 K10 屏幕显示的热点后，填写要加入的 2.4GHz Wi-Fi。连接成功后保存配置；配网热点会继续开启。</p>
<section id="scan" hidden><div class="scan-head"><h2>附近的 Wi-Fi</h2><button id="rescan" type="button">重新扫描</button></div>
<p id="scan-status" role="status"></p><ul id="networks"></ul></section>
<form id="form"><label for="ssid">Wi-Fi 名称</label><input id="ssid" name="ssid" required autocomplete="off" maxlength="32">
<label for="password">Wi-Fi 密码</label><input id="password" name="password" type="password" autocomplete="new-password" maxlength="64">
<small>无密码网络可留空。已有密码不会在网页中回显。</small><button id="submit" type="submit" disabled>连接并保存</button></form>
<div id="status" role="status" aria-live="polite">正在读取设备状态…</div><a id="address" hidden></a>
<p><a href="/camera">查看摄像头</a></p><small>如果手机提示热点无法上网，请保持连接。连接路由器时热点可能短暂重连；也可重新打开屏幕上的地址。</small>
</main><script>
const form=document.getElementById('form'),ssid=document.getElementById('ssid'),password=document.getElementById('password');
const statusBox=document.getElementById('status'),submit=document.getElementById('submit'),address=document.getElementById('address');
const scan=document.getElementById('scan'),rescan=document.getElementById('rescan'),scanStatus=document.getElementById('scan-status'),networks=document.getElementById('networks');
let token='',busy=false,initialized=false,polling=false;
let autoScanned=false,requestingScan=false,displayedScan,selectedNetwork;
async function api(path,options={}){
 const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),8000);
 try{const r=await fetch(path,{...options,signal:ctrl.signal,cache:'no-store'});const d=await r.json();if(!r.ok)throw new Error(d.error||'请求失败');return d}
 finally{clearTimeout(timer)}
}
async function requestScan(){
 if(!token||requestingScan||busy)return;
 requestingScan=true;rescan.disabled=true;scanStatus.textContent='K10 正在扫描附近的 Wi-Fi…';
 try{await api('/scan',{method:'POST',headers:{'X-Setup-Token':token}})}
 catch(e){displayedScan=undefined;scanStatus.textContent='扫描请求未确认，可以重新扫描。'}
 finally{requestingScan=false;rescan.disabled=false}
}
function showScan(d){
 scan.hidden=!d.can_configure;
 if(!token)return;
 if(!autoScanned){autoScanned=true;if(d.scan_state==='idle')requestScan()}
 if(requestingScan)return;
 rescan.disabled=busy||d.scan_state==='queued';
 const update=JSON.stringify([d.scan_state,d.networks,d.scan_error]);
 if(update===displayedScan)return;
 displayedScan=update;
 networks.replaceChildren();
 if(d.scan_state==='queued'){scanStatus.textContent='K10 正在扫描；若正在连接，会在本次连接结束后扫描。';return}
 if(d.scan_error){scanStatus.textContent=d.scan_error;return}
 const entries=d.networks||[];
 scanStatus.textContent=entries.length?'点击网络名称。隐藏网络可在下方手动填写。':'K10 未扫到可选择的网络。请确认热点已开启 2.4 GHz，再重新扫描。';
 for(const entry of entries){
  const row=document.createElement('li'),button=document.createElement('button');
  button.type='button';button.textContent=entry.ssid+' · '+entry.rssi+' dBm'+(entry.secure?' · 需要密码':' · 开放');
  button.onclick=()=>{if(busy)return;selectedNetwork=entry;ssid.value=entry.ssid;password.value='';password.focus()};
  row.append(button);networks.append(row);
 }
}
function show(d){
 token=d.token||'';submit.disabled=busy||!token;
 if(!initialized){if(!ssid.value)ssid.value=d.ssid||'';initialized=true}
 const names={unconfigured:'等待填写 Wi-Fi 信息',queued:'已收到配置，准备连接',connecting:'正在连接 Wi-Fi…',retry:'连接未成功，将自动重试',connected:'Wi-Fi 已连接'};
 let message=names[d.wifi_state]||'正在准备配网';
 if(d.network_error)message+='\n'+d.network_error;
 if(d.wifi_state==='retry'&&d.wifi_status===201){
  const match=(d.networks||[]).find(entry=>entry.ssid===d.ssid);
  message+=match?'\nK10 扫描到了这个热点，但连接没有完成。请确认密码和热点安全模式。':'\n请重新扫描，确认热点已开启 2.4 GHz。';
 }
 if(d.wifi_state==='connected')message+='\n'+(d.saved?'配置已保存，重启后自动连接。':'配置尚未保存。');
 if(d.storage_error)message+='\n'+d.storage_error;
 if(d.lan_error)message+='\n局域网页面暂不可用，请继续使用热点地址。';
 if(!d.can_configure)message+='\n修改配置请先连接设备屏幕上的 K10 热点，再打开热点 IP。';
 statusBox.textContent=message;
 address.hidden=!d.ip;
 if(d.ip){address.textContent='局域网摄像头：http://'+d.ip+'/camera';address.href='http://'+d.ip+'/camera'}
 showScan(d);
}
async function poll(){
 if(polling||busy||document.hidden)return;polling=true;
 try{show(await api('/status'))}catch(e){statusBox.textContent='设备暂时无法访问，正在重试。请保持连接 K10 热点。'}finally{polling=false}
}
form.onsubmit=async e=>{
 e.preventDefault();if(busy||!token)return;
 if(selectedNetwork&&selectedNetwork.ssid===ssid.value&&selectedNetwork.secure&&!password.value){
  alert('这个 Wi-Fi 需要密码。请输入手机热点或路由器的 Wi-Fi 密码。');password.focus();return;
 }
 const n=new TextEncoder().encode(ssid.value).length,k=new TextEncoder().encode(password.value).length;
 if(n<1||n>32){statusBox.textContent='Wi-Fi 名称须为 1–32 字节。';return}
 if(k!==0&&!(k>=8&&k<=63)&&!(/^[0-9a-fA-F]{64}$/.test(password.value))){statusBox.textContent='密码须为 8–63 字节，或 64 位十六进制密钥；开放网络留空。';return}
 busy=true;submit.disabled=true;
 try{await api('/configure',{method:'POST',headers:{'Content-Type':'application/json','X-Setup-Token':token},body:JSON.stringify({ssid:ssid.value,password:password.value})});password.value='';statusBox.textContent='已提交，设备正在连接。请保持热点连接。'}
 catch(e){statusBox.textContent='提交未确认：'+e.message+'。请查看下方设备状态，必要时重新提交。'}
 finally{busy=false;submit.disabled=!token;poll()}
};
ssid.oninput=()=>{selectedNetwork=undefined};
rescan.onclick=requestScan;
poll();setInterval(poll,1500);document.addEventListener('visibilitychange',poll);
</script></html>'''.encode('utf-8')


def validate_credentials(value):
    if not isinstance(value, dict):
        raise ValueError('配置格式错误')
    ssid, password = value.get('ssid'), value.get('password')
    if not isinstance(ssid, str) or not 1 <= len(ssid.encode('utf-8')) <= 32 or '\x00' in ssid:
        raise ValueError('Wi-Fi 名称须为 1–32 字节')
    if not isinstance(password, str) or '\x00' in password:
        raise ValueError('密码格式错误')
    size = len(password.encode('utf-8'))
    is_hex = len(password) == 64 and all(c in '0123456789abcdefABCDEF' for c in password)
    if size != 0 and not 8 <= size <= 63 and not is_hex:
        raise ValueError('密码须为 8–63 字节；开放网络留空')
    return {'ssid': ssid, 'password': password}


def visible_networks(records, own_ssid):
    """Keep the strongest distinct SSIDs. Limit the list and omit BSSIDs."""
    networks = []
    for ssid, _, channel, rssi, security, hidden in records:
        if hidden or not ssid or not 1 <= channel <= 14:
            continue
        try:
            name = ssid.decode('utf-8') if isinstance(ssid, bytes) else ssid
        except ValueError:
            continue
        if not name or len(ssid) > 32 or '\x00' in name or name == own_ssid:
            continue
        for existing in networks:
            if existing['ssid'] == name:
                if rssi > existing['rssi']:
                    existing.update(channel=channel, rssi=rssi, secure=security != 0)
                break
        else:
            if len(networks) == MAX_SCAN_NETWORKS:
                weakest = min(networks, key=lambda entry: entry['rssi'])
                if rssi <= weakest['rssi']:
                    continue
                networks.remove(weakest)
            networks.append({'ssid': name, 'channel': channel, 'rssi': rssi, 'secure': security != 0})
    networks.sort(key=lambda entry: -entry['rssi'])
    return networks


def read_config(path=CONFIG_PATH):
    try:
        with open(path, 'r') as f:
            text = f.read(MAX_BODY + 1)
        if len(text.encode('utf-8')) > MAX_BODY:
            raise ValueError('配置文件过大')
        return validate_credentials(json.loads(text)), ''
    except OSError as error:
        if error.args and error.args[0] == errno.ENOENT:
            if path == CONFIG_PATH:
                return read_config('/k1001_router_default.json')
            return None, ''
        return None, '无法读取已保存配置，请重新配网。'
    except Exception:
        return None, '已保存配置无效，请重新配网。'


def write_config(config):
    import os
    temporary = CONFIG_PATH + '.tmp'
    try:
        with open(temporary, 'w') as f:
            json.dump(config, f)
            f.flush()
        # 同一设备文件系统内替换；失败时保留旧配置，不先删除旧文件。
        os.rename(temporary, CONFIG_PATH)
    finally:
        try:
            os.remove(temporary)
        except OSError:
            pass


def _would_block(error):
    return bool(error.args) and error.args[0] in (errno.EAGAIN, getattr(errno, "EWOULDBLOCK", errno.EAGAIN))


def _close(sock):
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass


def _wifi_failure(status):
    """按固件导出的常量判断，ESP32 的错误码也可能是正数。"""
    import network
    if not isinstance(status, int):
        return None
    reasons = (
        ('STAT_WRONG_PASSWORD', 'Auth failed'),
        ('STAT_NO_AP_FOUND', 'No AP found'),
        ('STAT_NO_AP_FOUND_IN_RSSI_THRESHOLD', 'Weak signal'),
        ('STAT_NO_AP_FOUND_IN_AUTHMODE_THRESHOLD', 'Security mismatch'),
        ('STAT_NO_AP_FOUND_W_COMPATIBLE_SECURITY', 'Security mismatch'),
        ('STAT_HANDSHAKE_TIMEOUT', 'Handshake timeout'),
        ('STAT_BEACON_TIMEOUT', 'Signal lost'),
        ('STAT_CONNECT_FAIL', 'Connect failed'),
        ('STAT_ASSOC_FAIL', 'Connect failed'),
    )
    for name, message in reasons:
        if status == getattr(network, name, None):
            return '%s (%s)' % (message, status)
    for name in ('STAT_IDLE', 'STAT_CONNECTING', 'STAT_GOT_IP'):
        if status == getattr(network, name, None):
            return None
    return 'WiFi status (%s)' % status


def _wifi_exception(error, stage, secrets=()):
    # 先脱敏、后截断，保留厂家 RuntimeError 中的 ESP-IDF 十六进制错误码。
    detail = str(error)
    for secret in secrets:
        if secret:
            for value in (secret, repr(secret)[1:-1], json.dumps(secret)[1:-1]):
                detail = detail.replace(value, '[redacted]')
    detail = ''.join(c if 32 <= ord(c) < 127 else ' ' for c in detail)
    return '%s: %s %s' % (stage, type(error).__name__, detail[:180])


def _unsupported_option(error):
    # 只在明确不支持参数名时换用厂家兼容别名；内存/驱动故障仍重试原配置。
    return isinstance(error, (TypeError, ValueError)) and any(
        text in str(error).lower() for text in
        ('unknown config', 'unknown param', 'unknown keyword', 'unexpected keyword', 'unexpected key'))


class SingleBufferDriver:
    # Keep the vendor sensor reset sequence; change only the native buffer count.
    def __init__(self, driver):
        self.driver = driver

    def init(self, device):
        if self.driver.init(device, framesize=self.driver.FRAME_QQVGA, fb_size=1) is False:
            raise OSError('Camera Init Failed')

    def __getattr__(self, name):
        return getattr(self.driver, name)


def camera_dma_largest():
    try:
        import esp32
        heaps = esp32.idf_heap_info(0x808)  # MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA
        return max(h[2] for h in heaps)
    except Exception:
        return -1


class CameraBridge:
    """保留适配器 camera_stop/capture/preview 使用的相机接口。"""
    def __init__(self, state):
        from k10_base import Camera
        self.native = Camera()
        self.native.cam = SingleBufferDriver(self.native.cam)
        self.state = state
        self.screen_frame = None

    def start(self):
        self.native.init()

    def camera_capture(self):
        # Board display and USB expect a 240x320 RGB565 canvas.
        frame = memoryview(self.read_frame())
        if self.screen_frame is None:
            self.screen_frame = bytearray(240 * 320 * 2)
        for y in range(120):
            pos = ((100 + y) * 240 + 40) * 2
            self.screen_frame[pos:pos+320] = frame[y*320:(y+1)*320]
        return self.screen_frame

    def read_frame(self):
        try:
            data = self.native.camera_capture()
            if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) != FRAME_BYTES:
                raise ValueError('摄像头未返回完整的 160×120 RGB565 画面')
            # 独立快照：屏幕驱动可能原地交换字节，HTTP 慢连接也不能读到下一帧。
            self.state.latest = data if isinstance(data, bytes) else bytes(memoryview(data))
            self.state.frame_at = time.ticks_ms()
            self.state.camera_error = ''
            if not self.state.camera_frame_reported:
                self.state.camera_frame_reported = True
                print('K10_CAMERA_FRAME bytes=%s' % len(data))
            return data
        except Exception as error:
            self.state.latest = None
            self.state.camera_error = self.state.describe_error(error, 'camera capture')
            raise

    def deinit_ai(self):
        self.state.latest = None
        self.state.camera_error = '摄像头已停止'
        self.native.cam.deinit()


class CameraWeb:
    def __init__(self, board):
        self.board = board
        self.camera = None
        self.wlan = None
        self.ap = board.startup_ap
        self.ap_ip = ''
        self.ap_ssid = ''
        self.ap_key = ''
        self.ap_error = ''
        self.http_error = ''
        self.ap_stage = 'AP identity'
        self.http_stage = ''
        self.ap_step = 'identity'
        self.ap_ready = False
        self.ap_profile = 0
        self.last_ap_health = None
        self.ap_security = None
        self.setup_token = ''
        self.credentials, self.storage_error = read_config()
        self.saved = self.credentials is not None
        self.save_pending = False
        self.last_ap_try = None
        self.listener = None
        self.lan_listener = None
        self.lan_ip = ''
        self.lan_error = ''
        self.last_lan_try = None
        self.clients = []
        self.latest = None
        self.frame_at = 0
        self.last_capture = time.ticks_ms()
        self.last_network = self.last_capture
        self.camera_error = '摄像头启动中'
        self.network_error = ''
        self.screen_error = ''
        self.ip = ''
        self.ssid = self.credentials['ssid'] if self.credentials else ''
        self.wifi_state = 'queued' if self.credentials else 'unconfigured'
        self.wifi_status = None
        self.scan_queued_at = None
        self.scan_completed_at = None
        self.scan_networks = []
        self.scan_error = ''
        self.network_stage = 'init'
        self.wifi_started = self.last_capture
        self.last_http_try = None
        self.label = None
        self.label_text = None
        self.screen_owned = True
        self.first_frame = True
        self.camera_attempted = False
        self.camera_frame_reported = False
        self.phase = 0
        self.failures = 0
        self.original_raise = board.raise_screen_layer
        self.original_start = board.camera_start

    def describe_error(self, error, stage):
        credentials = self.credentials or {}
        return _wifi_exception(error, stage, (self.ap_key, self.setup_token,
                               credentials.get('password'), credentials.get('ssid'), self.ap_ssid))

    def portal_ready(self):
        return self.ap_ready and self.listener is not None

    def close_ap_http(self):
        _close(self.listener)
        self.listener = None
        self.last_http_try = None
        for client in self.clients[:]:
            if client['can_configure']:
                self.drop(client)

    def close_http(self):
        for client in self.clients:
            _close(client['socket'])
        self.clients = []
        _close(self.listener)
        self.listener = None
        _close(self.lan_listener)
        self.lan_listener = None

    def close(self):
        self.close_http()
        if self.camera is not None and self.board.camera_ready:
            self.board.camera_stop({})
        if self.wlan is not None:
            self.wlan.active(False)
        if self.ap is not None:
            self.ap.active(False)
        if self.label is not None:
            self.label.delete()
        self.board.raise_screen_layer = self.original_raise
        self.board.camera_start = self.original_start

    def start_camera(self, params):
        if params.get('pause_preview'):
            self.board.preview = False
        if self.board.asr_ready:
            self.board.asr_stop({})
        if not self.board.camera_ready:
            self.camera.start()
            self.board.ai = self.camera
            self.board.camera_ready = True
        return {'camera': True, 'api': 'k10_base.Camera.camera_capture'}

    def screen_taken_over(self, layer):
        result = self.original_raise(layer)
        self.screen_owned = False
        return result

    def prepare_camera(self):
        if self.camera_attempted:
            return
        self.camera_attempted = True
        import gc
        gc.collect()
        dma = camera_dma_largest()
        print('K10_CAMERA_INIT 160x120 buffers=1 dma_largest=%s' % dma)
        try:
            self.camera = CameraBridge(self)
            self.start_camera({})
        except Exception as error:
            self.camera_error = self.describe_error(error, 'camera init')
            print('K10_CAMERA_ERROR:', self.camera_error)

    def setup_camera(self):
        self.prepare_camera()
        if self.camera is not None:
            self.board.camera_start = self.start_camera
        self.board.raise_screen_layer = self.screen_taken_over
        if self.board.camera_ready:
            self.capture()

    def setup_ap(self):
        # 每次只推进一个阶段，不 sleep、不循环等待驱动或 DHCP。
        # 厂家 network_wlan.c 同时支持 ssid/key/security 与旧的三个别名。
        import network
        if self.ap_step == 'identity':
            self.ap_stage = 'AP identity'
            import os
            import binascii
            import machine
            key = binascii.hexlify(os.urandom(6)).decode()
            token = binascii.hexlify(os.urandom(16)).decode()
            self.ap_ssid = 'k1001'
            self.ap_key, self.setup_token = key, token
            self.ap_step = 'prepare'
        elif self.ap_step in ('prepare', 'secure_stop'):
            self.ap_stage = 'AP stop before config'
            self.ap.active(False)
            self.ap_step = 'secure_start'
        elif self.ap_step == 'secure_start':
            self.ap_stage = 'AP WPA2 support'
            security = getattr(network, 'AUTH_WPA2_PSK', None)
            if security is None:
                security = getattr(network.WLAN, 'SEC_WPA2', None)
            if security is None:
                raise RuntimeError('WPA2 constant unavailable; AP kept off')
            self.ap_security = security
            # 厂家 ESP32 接口需要先激活。激活、配置、校验在同一回调完成，
            # 任何失败立即关闭 AP；从不省略 WPA2/密码，HTTP 只在校验后开放。
            # https://github.com/DFRobot/K10_Micropython/blob/main/tests/multi_wlan/01_ap_sta.py
            try:
                self.ap_stage = 'AP activate'
                import gc
                gc.collect()
                self.ap.active(True)
                self.ap_stage = 'AP config (%s)' % ('security' if self.ap_profile == 0 else 'authmode')
                try:
                    if self.ap_profile == 0:
                        self.ap.config(ssid=self.ap_ssid, key=self.ap_key, security=security)
                    else:
                        self.ap.config(essid=self.ap_ssid, password=self.ap_key, authmode=security)
                except Exception as error:
                    if self.ap_profile == 0 and _unsupported_option(error):
                        self.ap_profile = 1
                    raise
                self.ap_stage = 'AP verify WPA2'
                option = 'security' if self.ap_profile == 0 else 'authmode'
                if self.ap.config(option) != security:
                    raise RuntimeError('WPA2 verification failed')
            except Exception:
                self.ap_step = 'secure_stop'
                try:
                    self.ap.active(False)
                    self.ap_step = 'secure_start'
                except Exception as cleanup_error:
                    print('K10_SETUP_ERROR:', self.describe_error(cleanup_error, 'AP stop after failure'))
                raise
            self.ap_step = 'address'
        elif self.ap_step == 'address':
            self.ap_stage = 'AP address'
            address = self.ap.ifconfig()[0]
            if not address or address == '0.0.0.0':
                # 配置已完成：只等待地址，不重置热点、密钥或无线接口。
                raise RuntimeError('AP IP pending; keeping secured AP active')
            self.ap_ip = address
            self.ap_ready = True
            self.ap_step = 'ready'
            self.ap_stage = 'AP ready'

    def station(self):
        if self.wlan is None:
            import network
            interface = getattr(network, 'STA_IF', None)
            if interface is None:
                interface = network.WLAN.IF_STA
            self.wlan = network.WLAN(interface)
        self.network_stage = 'activate'
        if not self.wlan.active():
            self.wlan.active(True)
        return self.wlan

    def queue_scan(self, now):
        if self.scan_queued_at is None and (self.scan_completed_at is None or
                time.ticks_diff(now, self.scan_completed_at) >= SCAN_COOLDOWN_MS):
            self.scan_queued_at = now
            self.scan_error = ''

    def scan_if_due(self, now):
        if (self.scan_queued_at is None or time.ticks_diff(now, self.scan_queued_at) < 300 or
                self.wifi_state in ('queued', 'connecting')):
            return
        # Yield time for the HTTP acknowledgement before the synchronous radio scan.
        previous_stage = self.network_stage
        try:
            self.scan_networks = visible_networks(self.station().scan(), self.ap_ssid)
        except Exception as error:
            self.scan_networks = []
            self.scan_error = 'K10 无法扫描附近的 Wi-Fi，可重新扫描或手动输入。'
            print('K10_WIFI_SCAN_ERROR:', self.describe_error(error, 'STA scan'))
        finally:
            self.network_stage = previous_stage
            self.scan_queued_at = None
            self.scan_completed_at = time.ticks_ms()

    def setup_network(self):
        if self.credentials is None:
            self.wifi_state = 'unconfigured'
            return
        self.network_stage = 'init'
        self.station()
        try:
            self.wlan.disconnect()
        except Exception:
            if self.wlan.isconnected():
                raise
        self.wifi_started = time.ticks_ms()
        self.wifi_state = 'connecting'
        self.network_error = ''
        self.wifi_status = None
        self.network_stage = 'connect'
        self.wlan.connect(self.credentials['ssid'], self.credentials['password'])

    def retry_network(self, now, message):
        # 热点和 HTTP 保持运行，用户仍能修改配网参数。
        self.ip = ''
        self.wifi_state = 'retry'
        self.wifi_started = now
        self.network_error = message
        if self.wlan is not None:
            try:
                self.wlan.disconnect()
            except Exception:
                pass

    def maintain_portal(self, now):
        if self.ap_step == 'driver_failed':
            return
        if self.last_ap_try is not None and time.ticks_diff(now, self.last_ap_try) < WIFI_RETRY_MS:
            return
        try:
            if self.ap_step == 'ready':
                if self.last_ap_health is None or time.ticks_diff(now, self.last_ap_health) >= 1000:
                    self.last_ap_health = now
                    self.ap_stage = 'AP active check'
                    if not self.ap.active():
                        self.ap_step = 'secure_start'
                        raise RuntimeError('AP inactive; reactivating secured AP')
                    self.ap_stage = 'AP address check'
                    if self.ap.ifconfig()[0] != self.ap_ip:
                        self.ap_step = 'address'
                        raise RuntimeError('AP address changed; refreshing listener')
                    self.ap_ready = True
                    self.ap_stage = 'AP ready'
            else:
                self.setup_ap()
            self.last_ap_try = None
            self.ap_error = ''
        except Exception as error:
            self.ap_ready = False
            self.close_ap_http()
            self.last_ap_try = now
            self.ap_error = self.describe_error(error, self.ap_stage)
            print('K10_SETUP_ERROR:', self.ap_error)
            return
        if self.ap_ready and self.listener is None and (self.last_http_try is None or
                time.ticks_diff(now, self.last_http_try) >= WIFI_RETRY_MS):
            self.last_http_try = now
            try:
                self.listener = self.start_http(self.ap_ip)
                self.http_error = ''
            except Exception as error:
                self.http_error = self.describe_error(error, self.http_stage)
                print('K10_SETUP_ERROR:', self.http_error)

    def start_http(self, address, scope='AP HTTP'):
        listener = None
        try:
            self.http_stage = scope + ' address'
            if not address or address in ('0.0.0.0', '::'):
                raise ValueError('Refusing wildcard listener')
            self.http_stage = scope + ' socket'
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.http_stage = scope + ' options'
            try:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except AttributeError:
                pass  # 部分厂家 socket 不提供此可选项。
            except OSError as error:
                if not error.args or error.args[0] not in (
                        getattr(errno, 'ENOPROTOOPT', 92), getattr(errno, 'ENOTSUP', 95), errno.EINVAL):
                    raise
            self.http_stage = scope + ' nonblock'
            listener.setblocking(False)
            self.http_stage = scope + ' bind'
            listener.bind((address, PORT))
            self.http_stage = scope + ' listen'
            listener.listen(MAX_CLIENTS)
            self.http_stage = scope + ' ready'
            return listener
        except Exception:
            _close(listener)
            raise

    def maintain_lan_http(self, now):
        # 分别监听两个接口，避免依赖 ESP32 MicroPython 缺少的 getsockname。
        if self.lan_ip != self.ip:
            _close(self.lan_listener)
            self.lan_listener = None
            self.lan_ip = self.ip
            self.last_lan_try = None
            self.lan_error = ''
            for client in self.clients[:]:
                if not client['can_configure']:
                    self.drop(client)
        if self.ip and self.lan_listener is None and (self.last_lan_try is None or
                time.ticks_diff(now, self.last_lan_try) >= WIFI_RETRY_MS):
            self.last_lan_try = now
            try:
                self.lan_listener = self.start_http(self.ip, 'LAN HTTP')
                self.lan_error = ''
            except Exception as error:
                self.lan_error = self.describe_error(error, self.http_stage)

    def poll_network(self, now):
        self.network_stage = 'poll'
        if self.credentials is None:
            return
        try:
            if self.wifi_state == 'queued':
                # 先发送提交确认，再切换无线信道；旧连接不能被视为新配置成功。
                if time.ticks_diff(now, self.wifi_started) >= 500:
                    self.setup_network()
                return
            if self.wlan is not None and self.wlan.active() and self.wlan.isconnected():
                address = self.wlan.ifconfig()[0]
                if address and address != '0.0.0.0':
                    self.ip = address
                    self.wifi_state = 'connected'
                    self.wifi_status = None
                    self.network_error = ''
                    if self.save_pending:
                        self.save_pending = False
                        try:
                            write_config(self.credentials)
                            self.saved = True
                            self.storage_error = ''
                        except Exception:
                            self.saved = False
                            self.storage_error = '已连接，但保存失败；请重新提交配置以重试保存。'
                    return
            if self.wifi_state == 'connected':
                self.retry_network(now, 'WiFi disconnected; retrying')
            elif self.wifi_state == 'connecting':
                # ESP32 MicroPython can report the previous disconnect reason
                # until the new attempt obtains an IP or fails again.
                if time.ticks_diff(now, self.wifi_started) >= WIFI_CONNECT_TIMEOUT_MS:
                    status = self.wlan.status()
                    self.wifi_status = status if isinstance(status, int) else None
                    self.retry_network(now, _wifi_failure(status) or 'Connect/IP timeout (%s)' % self.wifi_status)
            elif (self.wifi_state == 'retry' and self.scan_queued_at is None and
                    time.ticks_diff(now, self.wifi_started) >= WIFI_RETRY_MS):
                self.setup_network()
        except Exception as error:
            self.retry_network(now, self.describe_error(error, self.network_stage))

    def queue_config(self, config):
        self.credentials = config
        self.ssid = config['ssid']
        self.ip = ''
        self.saved = False
        self.save_pending = True
        self.storage_error = ''
        self.wifi_state = 'queued'
        self.wifi_status = None
        self.network_error = ''
        self.wifi_started = time.ticks_ms()

    def public_status(self, can_configure):
        status = {'ssid': self.ssid, 'ip': self.ip, 'ap_ip': self.ap_ip,
                'wifi_state': self.wifi_state, 'wifi_status': self.wifi_status,
                'network_error': self.network_error, 'saved': self.saved,
                'lan_error': self.lan_error,
                'ap_error': self.ap_error, 'http_error': self.http_error,
                'storage_error': self.storage_error, 'camera': self.board.camera_ready, 'camera_error': self.camera_error,
                'frame_ready': self.latest is not None and time.ticks_diff(time.ticks_ms(), self.frame_at) <= 1500,
                'can_configure': can_configure,
                'token': self.setup_token if can_configure else None}
        if can_configure:
            status.update(scan_state='queued' if self.scan_queued_at is not None else
                          'done' if self.scan_completed_at is not None else 'idle',
                          networks=self.scan_networks, scan_error=self.scan_error)
        return status

    def overlay(self):
        # 独立的 LVGL 顶层文字，不把整块绘图画布盖在摄像头图像上。
        import lvgl as lv
        if self.label is None:
            self.label = lv.label(lv.layer_top())
            self.label.set_width(232)
            self.label.set_pos(4, 206)
            self.label.set_style_bg_color(lv.color_hex(0x000000), 0)
            self.label.set_style_bg_opa(255, 0)
            self.label.set_style_text_color(lv.color_hex(0xFFFFFF), 0)
            self.label.set_style_pad_all(3, 0)
            font = getattr(lv, 'font_montserrat_14', None)
            if font is not None:
                self.label.set_style_text_font(font, 0)
        if self.portal_ready():
            self.label.set_pos(4, 206)
            text = 'AP: %s\nKEY: %s\nSetup: http://%s' % (self.ap_ssid, self.ap_key, self.ap_ip)
            if self.ip:
                text += '\nLAN: http://%s' % self.ip
            else:
                text += '\nWiFi: %s' % self.wifi_state
        else:
            # 启动错误用整屏高度，底层错误码不会被摄像头区域挤出屏幕。
            self.label.set_pos(4, 8)
            text = 'Setup starting\n' + (self.ap_error or self.http_error or self.ap_stage)
            if self.ap_step == 'driver_failed':
                text += '\nPress RST to retry'
            elif self.ap_error or self.http_error:
                text += '\nRetry in 5s'
        if text != self.label_text:
            self.label.set_text(text)
            self.label_text = text

    def capture(self):
        if not self.board.camera_ready:
            self.latest = None
            if not self.camera_error:
                self.camera_error = '摄像头已停止，请重启设备或通过 USB 启动摄像头'
            return
        try:
            data = self.camera.camera_capture() if self.screen_owned else self.camera.read_frame()
            self.failures = 0
        except Exception as error:
            self.failures += 1
            if self.failures == 1:
                print('K10_CAMERA_ERROR:', self.describe_error(error, 'capture'))
            return
        if self.screen_owned:
            try:
                self.board.display_rgb565(data)
                if self.first_frame:
                    self.original_raise('image')
                    self.first_frame = False
                self.screen_error = ''
            except Exception as error:
                if not self.screen_error:
                    print('K10_SCREEN_ERROR:', self.describe_error(error, 'screen'))
                self.screen_error = self.describe_error(error, 'screen')

    def response(self, client, status, content_type, body):
        header = ('HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n'
                  'Cache-Control: no-store\r\nConnection: close\r\n'
                  'X-Content-Type-Options: nosniff\r\n'
                  'Content-Security-Policy: frame-ancestors \'self\' https://codey-childapp.jialeli.cloud\r\n'
                  '\r\n') % (status, content_type, len(body))
        client['parts'] = (header.encode(), body)
        client['part'] = 0
        client['offset'] = 0
        client['request'] = b''
        client['parsed'] = None

    def json_response(self, client, status, value):
        self.response(client, status, 'application/json; charset=utf-8', json.dumps(value).encode())

    def route(self, client):
        method, path, headers, body = client['parsed']
        can_configure = client['can_configure']
        if method == b'POST' and path in (b'/configure', b'/scan'):
            if not can_configure or headers.get(b'x-setup-token') != self.setup_token.encode():
                self.json_response(client, '403 Forbidden', {'error': '请连接 K10 配网热点并刷新页面。'})
                return
            if path == b'/scan':
                self.queue_scan(time.ticks_ms())
                self.json_response(client, '202 Accepted', {'accepted': True})
                return
            if headers.get(b'content-type', b'').split(b';', 1)[0].strip().lower() != b'application/json':
                self.json_response(client, '415 Unsupported Media Type', {'error': '请使用配网页面提交。'})
                return
            try:
                config = validate_credentials(json.loads(body.decode('utf-8')))
            except Exception:
                self.json_response(client, '400 Bad Request', {'error': '请检查 Wi-Fi 名称和密码格式。'})
                return
            try:
                self.queue_config(config)
            except Exception:
                self.json_response(client, '503 Service Unavailable', {'error': '无法启动配网，请稍后重试。'})
                return
            self.json_response(client, '202 Accepted', {'accepted': True})
        elif method != b'GET':
            self.json_response(client, '405 Method Not Allowed', {'error': '不支持的请求方法'})
        elif path in (b'/', b'/index.html'):
            self.response(client, '200 OK', 'text/html; charset=utf-8', SETUP_PAGE)
        elif path == b'/camera':
            self.response(client, '200 OK', 'text/html; charset=utf-8', CAMERA_PAGE)
        elif path == b'/frame':
            if (not self.board.camera_ready or self.latest is None or
                    time.ticks_diff(time.ticks_ms(), self.frame_at) > 1500):
                self.response(client, '503 Service Unavailable', 'text/plain; charset=utf-8',
                              (self.camera_error or '暂未取得新画面').encode())
            else:
                self.response(client, '200 OK', 'application/octet-stream', self.latest)
        elif path == b'/status':
            self.json_response(client, '200 OK', self.public_status(can_configure))
        else:
            self.json_response(client, '404 Not Found', {'error': '页面不存在'})
        client['parsed'] = None

    def receive(self, client, chunk):
        request = client['request'] + chunk
        client['request'] = request
        end = request.find(b'\r\n\r\n')
        if end < 0:
            if len(request) > MAX_HEADER:
                self.json_response(client, '431 Request Header Fields Too Large', {'error': '请求头过大'})
            return
        if end > MAX_HEADER:
            self.json_response(client, '431 Request Header Fields Too Large', {'error': '请求头过大'})
            return
        try:
            lines = request[:end].split(b'\r\n')
            fields = lines[0].split()
            if len(fields) != 3 or fields[2] not in (b'HTTP/1.0', b'HTTP/1.1'):
                raise ValueError()
            headers = {}
            for line in lines[1:]:
                key, value = line.split(b':', 1)
                key = key.strip().lower()
                if not key or key in headers:
                    raise ValueError()
                headers[key] = value.strip()
            if b'transfer-encoding' in headers:
                raise ValueError()
            raw_length = headers.get(b'content-length', b'0')
            if not raw_length.isdigit():
                raise ValueError()
            length = int(raw_length)
            if length > MAX_BODY:
                self.json_response(client, '413 Content Too Large', {'error': '请求内容过大'})
                return
            if len(request) < end + 4 + length:
                return
            if len(request) != end + 4 + length:
                raise ValueError()
            client['parsed'] = (fields[0], fields[1].split(b'?', 1)[0], headers, request[end + 4:])
        except Exception:
            self.json_response(client, '400 Bad Request', {'error': '请求格式错误'})
            return
        self.route(client)

    def serve(self, now):
        if self.listener is None:
            return
        # 每 tick 最多接入一个客户端；多余连接立即关闭，内存占用有上限。
        for listener, can_configure in ((self.listener, True), (self.lan_listener, False)):
            if listener is None:
                continue
            try:
                conn, _ = listener.accept()
                if len(self.clients) >= MAX_CLIENTS:
                    _close(conn)
                else:
                    conn.setblocking(False)
                    self.clients.append({'socket': conn, 'request': b'', 'parts': None,
                                         'started': now, 'activity': now,
                                         'can_configure': can_configure})
            except OSError as error:
                if not _would_block(error):
                    print('K10_HTTP_ACCEPT_ERROR:', self.describe_error(error, 'accept'))
        for client in self.clients[:]:
            try:
                limit = 3000 if client['parts'] is None else 8000
                if (time.ticks_diff(now, client['activity']) > limit or
                        time.ticks_diff(now, client['started']) > 15000):
                    self.drop(client)
                    continue
                if client['parts'] is None:
                    chunk = client['socket'].recv(512)
                    if not chunk:
                        self.drop(client)
                        continue
                    client['activity'] = now
                    self.receive(client, chunk)
                else:
                    part = client['parts'][client['part']]
                    offset = client['offset']
                    sent = client['socket'].send(memoryview(part)[offset:offset + SEND_CHUNK])
                    if not sent:
                        self.drop(client)
                        continue
                    client['activity'] = now
                    client['offset'] += sent
                    if client['offset'] == len(part):
                        client['part'] += 1
                        client['offset'] = 0
                        if client['part'] == len(client['parts']):
                            self.drop(client)
            except OSError as error:
                if not _would_block(error):
                    self.drop(client)
            except Exception as error:
                print('K10_HTTP_ERROR:', type(error).__name__)
                self.drop(client)
        self.scan_if_due(now)

    def drop(self, client):
        _close(client['socket'])
        self.clients.remove(client)

    def tick(self):
        now = time.ticks_ms()
        self.maintain_portal(now)
        if self.phase == 0:
            try:
                self.overlay()
            except Exception:
                pass
            if self.portal_ready():
                self.phase = 1
            return
        if self.phase == 1:
            if not self.portal_ready():
                self.phase = 0
                return
            self.phase = 2
            try:
                self.setup_camera()
            except Exception as error:
                self.camera_error = '摄像头初始化失败：' + type(error).__name__
            return
        # 正常采样约 4 fps；持续失败时降到每秒一次，不反复初始化设备。
        interval = 1000 if self.failures >= 3 else CAPTURE_MS
        if not self.board.preview and time.ticks_diff(now, self.last_capture) >= interval:
            self.last_capture = now
            if self.camera is not None:
                self.capture()
        if self.label_text is None or time.ticks_diff(now, self.last_network) >= 1000:
            self.last_network = now
            if self.portal_ready():
                self.poll_network(now)
            self.maintain_lan_http(now)
            try:
                self.overlay()
            except Exception as error:
                # 兼容性错误显示到日志，不让整个 USB/BLE 主循环退出。
                if self.label_text != 'overlay-error':
                    print('K10_OVERLAY_ERROR:', self.describe_error(error, 'overlay'))
                self.label_text = 'overlay-error'
        self.serve(now)


def on_boot(board):
    previous = getattr(board, '_camera_web', None)
    if previous is not None:
        previous.close()
    board.preview = False
    state = CameraWeb(board)
    board._camera_web = state
    if state.ap is None:
        # A second WLAN constructor can recreate partially initialized native interfaces.
        # Keep USB servicing and report the original native error until a board reset.
        state.ap_step = 'driver_failed'
        raw = board.startup_ap_error or 'missing startup interface'
        state.ap_error = 'AP create (early)\n' + raw
        start = raw.lower().find('0x')
        if start >= 0:
            end = start + 2
            while end < len(raw) and raw[end].lower() in '0123456789abcdef':
                end += 1
            if end > start + 2:
                state.ap_error += '\nCode: ' + raw[start:end]
        try:
            import esp32
            regions = esp32.idf_heap_info(0x804)  # INTERNAL | 8BIT
            if regions:
                state.ap_error += '\nRAM now: %d B max' % max(region[2] for region in regions)
        except Exception:
            pass
        print('K10_SETUP_ERROR:', state.ap_error)
    else:
        # Prime identity, AP preparation and WPA2 activation before display/BLE.
        # Address assignment and HTTP retries remain scheduled by the regular tick.
        state.prepare_camera()
        for step in ('identity', 'prepare', 'secure_start'):
            if state.ap_step != step or state.ap_error:
                break
            state.maintain_portal(time.ticks_ms())
    if state.ap_error and board.camera_ready:
        board.camera_stop({})
        state.camera_error = '摄像头已暂停，等待热点启动'
        state.camera_attempted = False
    board.text({'text': '配网热点启动中', 'background': '#000000', 'font_size': 24})



def on_tick(board):
    state = getattr(board, '_camera_web', None)
    if state is not None:
        state.tick()
