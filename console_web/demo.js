'use strict';

const el = id => document.getElementById(id);
const names = {controls: '环境与动作', camera: '相机与传感器', video: '仅视频', microphone: '双麦音频'};
const isCamera = sample => ['camera', 'video'].includes(sample?.status?.profile);
const outputs = {ready: '已就绪', normal: '常态', dark: '遮光', tilt: '倾斜', paused: '已暂停', manual: '手动灯光', humid: '湿度变化', sound: '检测到声音'};
const canvas = el('frame');
const jpegFrame = el('jpeg-frame');
const ctx = canvas.getContext('2d');
const frameBytes = canvas.width * canvas.height * 2;
let image = ctx.createImageData(canvas.width, canvas.height);
let token, state, sending = false;
let videoController = null, videoKey = '', retryVideo = null, jpegProgress = null;
let framesShown = 0, firstShown = 0;
let lastCameraSample = null, lastCameraAt = 0;
let usbMode = false, polling = false, refreshTimer, usbSubmitting = false;
const usbImage = el('usb-image');

async function call(path, body) {
  const init = body ? {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-K10-Token': token},
    body: JSON.stringify(body)
  } : {};
  const response = await fetch('/api/demo/' + path, init);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || '请求失败');
  return payload;
}

function value(number, decimals = 1) {
  return Number.isFinite(number) ? number.toFixed(decimals) : '—';
}

function tile(label, text) {
  const element = document.createElement('div');
  element.className = 'tile';
  const title = document.createElement('span');
  const reading = document.createElement('strong');
  title.textContent = label;
  reading.textContent = text;
  element.append(title, reading);
  return element;
}

function liveData(sample, audio) {
  el('standby').hidden = Boolean(sample);
  el('live').hidden = !sample;
  if (!sample) return;
  const {status, values: v = {}} = sample;
  const camera = isCamera(sample);
  const videoOnly = status.profile === 'video';
  const mic = status.profile === 'microphone';
  el('profile-name').textContent = names[status.profile] || 'K10 应用';
  el('run-version').textContent = sample.running_version || '';
  el('video').hidden = !camera;
  el('video-quality').hidden = !videoOnly || Boolean(sample.jpeg);
  el('audio').hidden = !mic;
  el('listen').disabled = !audio?.blocks;
  el('activity').hidden = mic || videoOnly;
  el('activity-value').textContent = outputs[status.mode] || status.mode || '—';
  const readings = mic ? [
    ['麦克风左 / 右峰值', v.mic ? v.mic.join(' / ') : '—'],
    ['板端采集块', String(sample.audio_capture?.blocks ?? '—')],
    ['电脑已收到', String(audio?.blocks ?? '—')],
    ['电脑缺块', String(audio?.missing_blocks ?? '—')]
  ] : [
    ['温度 / 湿度', v.climate ? `${value(v.climate[0])} °C / ${value(v.climate[1])}%` : '—'],
    ['环境光', v.light === undefined ? '—' : `${value(v.light)} lx`],
    ['三轴加速度原始值', v.acceleration?.join(' / ') || '—'],
    ['A / B 按键', v.buttons?.map(pressed => pressed ? '按下' : '松开').join(' / ') || '—']
  ];
  el('tiles').replaceChildren(...(videoOnly ? [] : readings.map(([label, reading]) => tile(label, reading))));
}

function render(next) {
  const fresh = next.telemetry;
  const busy = next.job.phase === 'running';
  if (next.host !== state?.host || busy || (fresh && !isCamera(fresh))) lastCameraSample = null;
  if (isCamera(fresh)) {
    lastCameraSample = fresh;
    lastCameraAt = performance.now();
  }
  const sample = fresh || (performance.now() - lastCameraAt < 6000 ? lastCameraSample : null);
  state = {...next, preview: sample};
  token = next.token;
  if (next.host && !el('host').value) el('host').value = next.host;
  const {job, confirmed} = next;
  const saved = next.saved_version || confirmed?.version;
  const isB = fresh?.boot_mode === 'run';
  const exact = isB && saved && fresh.running_version === saved;
  el('connection').textContent = next.usb_active ? 'USB 有线视频运行中' : next.a_ready ? 'A Dev 在线' :
    isB ? 'B 运行模式在线' : sample ? '已收到板端数据' :
    busy ? '正在无线部署' : next.host ? '未收到板端回包，请核对网络和模式' : '等待连接';
  el('a-status').textContent = busy ? '已进入开发模式' : next.a_ready ? '可无线部署' :
    isB ? '当前在 B 模式' : '等待开机按 A';
  el('deployment').textContent = busy ? '正在上传、校验和启动' :
    job.phase === 'done' ? '已确认并保存' : job.phase === 'error' ? '部署未完成' : '选择内置组合';
  el('b-status').textContent = exact ? '已验证正在运行同一版本' :
    isB ? '板端运行版本已读回' : saved || '等待首次确认';
  el('b-status').title = isB ? sample.running_version || '' : saved || '';
  el('deploy').disabled = sending || busy || !next.a_ready || !next.key_present;
  el('presets').disabled = busy;
  el('jpeg-quality').disabled = busy;
  el('progress').hidden = !job.messages.length && job.phase !== 'error';
  const messages = [...job.messages, ...(job.error ? [job.error] : [])];
  el('messages').replaceChildren(...messages.map(line => {
    const li = document.createElement('li');
    li.textContent = line;
    return li;
  }));
  el('deploy-note').textContent = next.usb_active ? '停止 USB 视频后可进入 A 无线部署。' :
    job.error ? '部署未完成，请展开查看详情。' :
    busy ? '正在上传并校验，板子将自动试运行。' :
    !next.key_present ? '未找到这块 K10 的本地开发密钥。' :
    exact ? '已核对：B 运行的版本与刚才确认的版本一致。' :
    job.phase === 'done' ? '现在可以按 RST，再按 B。等板子联网后会自动核对版本。' :
    '先在 K10 开机菜单按 A。部署确认后，这一版会成为 B 的启动程序。';
  el('live-state').textContent = fresh ? '实时回包 · ' + next.latency_ms + ' ms' :
    sample ? '传感器状态重连中' : '等待板端回包';
  el('live-state').classList.toggle('connected', Boolean(fresh));
  el('standby-title').textContent = busy ? '无线部署中' : '等待输入';
  el('standby-text').textContent = busy ? '应用重启后，页面会读取版本和板端数据。' :
    '部署组合后，这里显示板上回传的传感器、画面或音频。';
  liveData(sample, next.audio);
}

function drawFrame(data, age, compact = false, motion = false) {
  const width = motion ? 80 : 160, height = motion ? 60 : 120;
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
    image = ctx.createImageData(width, height);
  }
  if (compact) {
    for (let i = 0, j = 0; i < data.length; i += 1, j += 4) {
      const pixel = data[i];
      const r = pixel >> 5, g = (pixel >> 2) & 7;
      image.data[j] = (r << 5) | (r << 2) | (r >> 1);
      image.data[j + 1] = (g << 5) | (g << 2) | (g >> 1);
      image.data[j + 2] = (pixel & 3) * 85;
      image.data[j + 3] = 255;
    }
  } else {
    for (let i = 0, j = 0; i < data.length; i += 2, j += 4) {
      const pixel = (data[i] << 8) | data[i + 1];
      const r = (pixel >> 11) & 31, g = (pixel >> 5) & 63, b = pixel & 31;
      image.data[j] = (r << 3) | (r >> 2);
      image.data[j + 1] = (g << 2) | (g >> 4);
      image.data[j + 2] = (b << 3) | (b >> 2);
      image.data[j + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  const now = performance.now();
  if (!framesShown) firstShown = now;
  framesShown += 1;
  const elapsed = now - firstShown;
  if (age === null) {
    el('frame-feedback').textContent = '单帧预览 · 重新无线部署相机组合可启用连续视频';
  } else if (elapsed >= 1000) {
    const format = compact ? 'RGB332' : 'RGB565';
    el('frame-feedback').textContent = `${width} × ${height} · ${format} · ${((framesShown - 1) * 1000 / elapsed).toFixed(1)} fps · 板端取帧后 ${age} ms 开始发送`;
    framesShown = 1;
    firstShown = now;
  } else if (framesShown === 1) {
    el('frame-feedback').textContent = `${width} × ${height} · 连续视频已连接`;
  }
}

async function streamVideo(signal, detail) {
  const response = await fetch('/api/demo/video' + (detail ? '?quality=detail' : ''), {signal});
  if (!response.ok || !response.body) throw new Error('等待板端开始视频直播');
  const mime = response.headers.get('Content-Type');
  const motion = mime === 'application/vnd.k10.rgb332-80x60-stream';
  const compact = motion || mime === 'application/vnd.k10.rgb332-stream';
  const reader = response.body.getReader();
  const packet = new Uint8Array((motion ? 80 * 60 : compact ? frameBytes / 2 : frameBytes) + 8);
  const header = new DataView(packet.buffer, 0, 8);
  const pixels = packet.subarray(8);
  const latest = new Uint8Array(pixels.length);
  let filled = 0;
  let drawing = null, age;
  try {
    while (!signal.aborted) {
      const {done, value} = await reader.read();
      if (done) break;
      let offset = 0;
      while (offset < value.length && !signal.aborted) {
        const count = Math.min(packet.length - filled, value.length - offset);
        packet.set(value.subarray(offset, offset + count), filled);
        offset += count;
        filled += count;
        if (filled === packet.length) {
          latest.set(pixels);
          age = header.getUint32(4);
          if (drawing === null) drawing = requestAnimationFrame(() => {
            drawing = null;
            if (!signal.aborted) drawFrame(latest, age, compact, motion);
          });
          filled = 0;
        }
      }
    }
  } finally {
    if (drawing !== null) cancelAnimationFrame(drawing);
    reader.releaseLock();
  }
}

async function playVideo(kind, controller) {
  const {signal} = controller;
  let delay = 150;
  try {
    if (kind !== 'frame') {
      delay = 400;
      await streamVideo(signal, kind === 'detail');
      if (!signal.aborted) el('frame-feedback').textContent = '视频连接中断，正在重连';
    } else {
      const response = await fetch('/api/demo/frame', {signal});
      if (!response.ok) throw new Error('等待摄像头返回新画面');
      const data = new Uint8Array(await response.arrayBuffer());
      if (data.length !== frameBytes) throw new Error('收到不完整的画面');
      if (!signal.aborted) drawFrame(data, null);
    }
  } catch (error) {
    if (!signal.aborted) el('frame-feedback').textContent = error.message;
    delay = 550;
  }
  if (!signal.aborted) retryVideo = setTimeout(() => playVideo(kind, controller), delay);
}

function connectJpeg(key) {
  if (videoKey !== key) return;
  jpegProgress = null;
  jpegFrame.src = '/api/demo/mjpeg?' + Date.now();
}

function updateJpegFeedback(sample, key) {
  if (sample !== state.telemetry) return;
  const {sent, width, height} = sample.jpeg;
  const now = performance.now();
  if (!jpegProgress || sent < jpegProgress.sent) {
    jpegProgress = {sent, now};
  } else if (sent > jpegProgress.sent) {
    const fps = (sent - jpegProgress.sent) * 1000 / (now - jpegProgress.now);
    if (jpegFrame.naturalWidth) {
      el('frame-feedback').textContent = `${width} × ${height} · JPEG · 板端发送 ${fps.toFixed(1)} fps`;
    }
    jpegProgress = {sent, now};
  } else if (now - jpegProgress.now > (sample.jpeg.stream_open ? 6000 : 3000) && !retryVideo) {
    el('frame-feedback').textContent = '正在重连视频';
    connectJpeg(key);
  }
}

function syncVideo() {
  const sample = state?.preview;
  const viewable = !usbMode && !state?.usb_active && !document.hidden && !sending && isCamera(sample) && !sample.status.paused;
  const detailed = sample?.status.profile === 'video' && el('quality').value === 'detail';
  const kind = viewable ? (sample.jpeg ? 'jpeg' :
    sample.video_stream ? (detailed ? 'detail' : 'stream') : 'frame') : '';
  const key = kind ? [kind, state.host, sample.running_version].join(':') : '';
  if (key === videoKey) {
    if (kind === 'jpeg') updateJpegFeedback(sample, key);
    return;
  }
  clearTimeout(retryVideo);
  retryVideo = null;
  videoController?.abort();
  jpegFrame.onerror = null;
  jpegFrame.removeAttribute('src');
  videoKey = key;
  jpegFrame.hidden = kind !== 'jpeg';
  canvas.hidden = kind === 'jpeg';
  framesShown = 0;
  if (kind === 'jpeg') {
    el('frame-feedback').textContent = '正在连接 JPEG 视频';
    jpegFrame.onerror = () => {
      if (videoKey !== key) return;
      el('frame-feedback').textContent = '正在重连视频';
      clearTimeout(retryVideo);
      retryVideo = setTimeout(() => {
        retryVideo = null;
        connectJpeg(key);
      }, 700);
    };
    connectJpeg(key);
  } else if (kind) {
    videoController = new AbortController();
    el('frame-feedback').textContent = '正在连接相机';
    playVideo(kind, videoController);
  } else if (sample?.status.paused) {
    el('frame-feedback').textContent = '板端已暂停相机';
  }
}

function renderUsb(next) {
  token = next.token;
  const ports = el('usb-port');
  const selected = next.port && next.phase !== 'idle' ? next.port : ports.value;
  if (JSON.stringify([...ports.options].map(item => item.value)) !== JSON.stringify(next.ports)) {
    ports.replaceChildren(...next.ports.map(port => new Option(port, port)));
  }
  if (next.ports.includes(selected)) ports.value = selected;
  const active = ['starting', 'playing', 'stopping'].includes(next.phase);
  const playing = next.phase === 'playing';
  ports.disabled = active || usbSubmitting;
  el('usb-quality').disabled = active || usbSubmitting;
  el('usb-start').disabled = active || usbSubmitting || !ports.value;
  el('usb-stop').disabled = !active || next.phase === 'stopping' || usbSubmitting;
  el('usb-state').textContent = next.error || {
    starting: '正在启动板端相机',
    playing: '通过 USB 接收画面',
    stopping: '正在停止并释放端口',
  }[next.phase] || (next.ports.length ? '已识别 K10 数据口' : '等待连接 K10 USB 数据线');
  el('usb-stats').textContent = playing ?
    `${next.width} × ${next.height} · ${next.fps.toFixed(1)} fps · ${next.frames} 帧` : '';
  el('usb-placeholder').hidden = playing;
  usbImage.hidden = !playing;
  if (playing && !document.hidden) {
    if (!usbImage.getAttribute('src')) usbImage.src = '/api/demo/usb/stream?' + Date.now();
  } else {
    usbImage.removeAttribute('src');
  }
}

function refreshSoon() {
  clearTimeout(refreshTimer);
  refresh();
}

async function refresh() {
  if (polling) return;
  polling = true;
  try {
    if (usbMode) {
      const next = await call('usb/state');
      if (usbMode) renderUsb(next);
    } else {
      const next = await call('state');
      if (!usbMode) {
        render(next);
        syncVideo();
      }
    }
  } catch {
    el(usbMode ? 'usb-state' : 'connection').textContent = '电脑本地服务暂不可用';
    el('deploy').disabled = true;
    el('usb-start').disabled = true;
  } finally {
    polling = false;
    refreshTimer = setTimeout(refresh, usbMode ? 750 : state?.telemetry?.status.profile === 'video' ? 3000 : isCamera(state?.telemetry) ? 1500 :
      state?.telemetry?.status.profile === 'microphone' ? 2400 : 1050);
  }
}

function switchTransport(useUsb) {
  usbMode = useUsb;
  el('wifi-panel').hidden = useUsb;
  el('connect').hidden = useUsb;
  el('usb-panel').hidden = !useUsb;
  el('select-wifi').setAttribute('aria-pressed', String(!useUsb));
  el('select-usb').setAttribute('aria-pressed', String(useUsb));
  if (!useUsb) usbImage.removeAttribute('src');
  syncVideo();
  refreshSoon();
}

async function controlUsb(action, body) {
  usbSubmitting = true;
  el('usb-start').disabled = el('usb-stop').disabled = true;
  try {
    await call('usb/' + action, body);
  } catch (error) {
    el('usb-state').textContent = error.message;
    // Resume polling after the command error has been visible.
    await new Promise(resolve => setTimeout(resolve, 1200));
  } finally {
    usbSubmitting = false;
    refreshSoon();
  }
}

el('select-wifi').addEventListener('click', () => switchTransport(false));
el('select-usb').addEventListener('click', () => switchTransport(true));
el('usb-start').addEventListener('click', () => controlUsb('start',
  {port: el('usb-port').value, profile: el('usb-quality').value}));
el('usb-stop').addEventListener('click', () => controlUsb('stop', {}));
usbImage.addEventListener('error', () => usbImage.removeAttribute('src'));

el('connect').addEventListener('submit', async event => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  try {
    await call('connect', {host: el('host').value});
    el('connection').textContent = '正在检查板端连接';
  } catch (error) {
    el('connection').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

el('deploy').addEventListener('click', async () => {
  sending = true;
  el('deploy').disabled = true;
  syncVideo();
  try {
    const profile = document.querySelector('[name="profile"]:checked').value;
    const selection = profile === 'video' ? {profile, quality: el('jpeg-quality').value} : {profile};
    await call('deploy', selection);
    el('progress').open = true;
    el('deploy-note').textContent = '部署开始，等待板端确认。';
  } catch (error) {
    el('deploy-note').textContent = error.message;
  } finally {
    sending = false;
  }
});

el('listen').addEventListener('click', async () => {
  const player = el('player');
  player.src = '/api/demo/audio.wav?' + Date.now();
  try { await player.play(); }
  catch { el('listen').textContent = '重新尝试试听'; }
});
refresh();
document.addEventListener('visibilitychange', () => {
  if (document.hidden) usbImage.removeAttribute('src');
  syncVideo();
  if (usbMode) refreshSoon();
});
el('quality').addEventListener('change', syncVideo);
function showVideoOptions() {
  el('jpeg-options').hidden = document.querySelector('[name="profile"]:checked').value !== 'video';
}
el('presets').addEventListener('change', showVideoOptions);
showVideoOptions();
