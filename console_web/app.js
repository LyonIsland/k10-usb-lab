'use strict';
const $ = id => document.getElementById(id);
let state = null, refreshCount = 0;
let featureMemory = null;
const bytes = n => typeof n !== 'number' ? '—' : n >= 1048576 ? (n/1048576).toFixed(2)+' MiB' : (n/1024).toFixed(1)+' KiB';
const set = (id,text) => { $(id).textContent=text; };
function rows(id, values){const el=$(id);el.replaceChildren();for(const [key,value] of values){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=key;dd.textContent=value??'—';el.append(dt,dd);}}

const trendSeries = [
 {canvas:'sramChart',readout:'sramPoint',pool:'internal',color:'#edbf76',padding:64},
 {canvas:'psramChart',readout:'psramPoint',pool:'psram',color:'#b5a6ff',padding:4096}
];
const trendPadding = {left:60,right:14,top:12,bottom:25};
let trendCursorTime = null;

function renderMemoryTrends(history) {
 const samples = history.filter(sample => Number.isFinite(sample.time));
 const first = samples[0]?.time;
 const last = samples.at(-1)?.time;
 const end = first === last ? last + 1 : last;
 const selected = trendCursorTime === null ? samples.at(-1) : samples.reduce((closest, sample) =>
  Math.abs(sample.time - trendCursorTime) < Math.abs(closest.time - trendCursorTime) ? sample : closest, samples[0]);
 $('memoryTrendRange').textContent = selected
  ? new Date(selected.time * 1000).toLocaleTimeString() + ' · ' + samples.length + ' 个样本'
  : '等待采样';

 for (const series of trendSeries) {
  const canvas = $(series.canvas);
  const {width, height} = canvas.getBoundingClientRect();
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext('2d');
  ctx.scale(scale, scale);
  ctx.font = '11px sans-serif';
  ctx.fillStyle = '#9aa9ba';
  const values = samples.map(sample => sample.memory?.[series.pool]?.free).filter(Number.isFinite);
  const value = selected?.memory?.[series.pool]?.free;
  $(series.readout).textContent = bytes(value);
  if (!values.length) {
   ctx.fillText('等待实板数据', trendPadding.left, 70);
   continue;
  }
  const {left, right, top, bottom} = trendPadding;
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const padding = Math.max(series.padding, (maximum - minimum) * .12);
  const low = Math.max(0, minimum - padding);
  const high = maximum + padding;
  const x = time => left + (time - first) / (end - first) * (width - left - right);
  const y = amount => top + (high - amount) / (high - low) * (height - top - bottom);
  for (let tick = 0; tick < 4; tick += 1) {
   const amount = low + (high - low) * tick / 3;
   const row = y(amount);
   ctx.strokeStyle = '#263445';
   ctx.beginPath();
   ctx.moveTo(left, row);
   ctx.lineTo(width - right, row);
   ctx.stroke();
   ctx.fillText((amount / 1024).toFixed(1) + ' KiB', 0, row + 4);
  }
  ctx.strokeStyle = series.color;
  ctx.lineWidth = 2;
  ctx.beginPath();
  let previous = null;
  for (const sample of samples) {
   const free = sample.memory?.[series.pool]?.free;
   if (!Number.isFinite(free)) {
    previous = null;
    continue;
   }
   const continues = previous && sample.time - previous.time <= 8 && sample.uptime_ms >= previous.uptime_ms;
   if (continues) ctx.lineTo(x(sample.time), y(free));
   else ctx.moveTo(x(sample.time), y(free));
   previous = sample;
  }
  ctx.stroke();
  const marker = x(selected.time);
  ctx.strokeStyle = '#728299';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(marker, top);
  ctx.lineTo(marker, height - bottom);
  ctx.stroke();
  if (Number.isFinite(value)) {
   ctx.fillStyle = series.color;
   ctx.beginPath();
   ctx.arc(marker, y(value), 4, 0, Math.PI * 2);
   ctx.fill();
  }
  ctx.fillStyle = '#9aa9ba';
  ctx.fillText(new Date(first * 1000).toLocaleTimeString(), left, height - 4);
  if (last !== first) {
   ctx.textAlign = 'right';
   ctx.fillText(new Date(last * 1000).toLocaleTimeString(), width - right, height - 4);
  }
 }
}

for (const series of trendSeries) {
 const canvas = $(series.canvas);
 canvas.addEventListener('pointermove', event => {
  if (!state?.history.length) return;
  const {left, width} = canvas.getBoundingClientRect();
  const plotWidth = width - trendPadding.left - trendPadding.right;
  const ratio = Math.max(0, Math.min(1, (event.clientX - left - trendPadding.left) / plotWidth));
  const first = state.history[0].time;
  trendCursorTime = first + ratio * (state.history.at(-1).time - first);
  renderMemoryTrends(state.history);
 });
}
$('memoryTrends').addEventListener('pointerleave', () => {
 trendCursorTime = null;
 if (state) renderMemoryTrends(state.history);
});
$('memoryTrends').addEventListener('keydown', event => {
 if (!state?.history.length || !['ArrowLeft', 'ArrowRight', 'End'].includes(event.key)) return;
 event.preventDefault();
 const history = state.history;
 const current = trendCursorTime === null ? history.length - 1 : history.findIndex(sample => sample.time >= trendCursorTime);
 const next = current + (event.key === 'ArrowLeft' ? -1 : 1);
 trendCursorTime = event.key === 'End' || next >= history.length - 1 ? null : history[Math.max(0, next)].time;
 renderMemoryTrends(history);
});

function signedMemory(value) {
 if (!Number.isFinite(value)) return '未测';
 if (value === 0) return '0 B';
 const magnitude = Math.abs(value);
 return (value > 0 ? '+' : '−') + (magnitude < 1024 ? Math.round(magnitude) + ' B' : bytes(magnitude));
}

function loadComparison(key) {
 const trials = featureMemory?.[key];
 if (!trials?.length) return {};
 const stats = pool => {
  const deltas = trials.map(trial => trial[pool].median);
  return {
   change: deltas.reduce((sum, delta) => sum + delta, 0) / deltas.length,
   range: deltas.map(signedMemory).join(' / '),
   peaks: trials.map(trial => signedMemory(trial[pool].peak)).join(' / ')
  };
 };
 const sram = stats('internal'), psram = stats('psram');
 return {sram:sram.change, psram:psram.change, measurements:{sram,psram}};
}

function renderFeatureComparison() {
 const table = $('featureComparisonRows');
 table.replaceChildren();
 if (!featureMemory) {
  set('featureComparisonMeta','暂无对照试验记录。');
  return;
 }
 set('featureComparisonMeta',new Date(featureMemory.date).toLocaleString() + ' · ' +
  featureMemory.rounds.length + ' 轮 · 每条件 ' + featureMemory.phase_seconds +
  ' 秒。USB 往返取每轮中位数，最长循环取样本最大值。');
 const modes = [
  ['idle','暂停屏幕 · 无 HTTP'],
  ['screen_2s','屏幕每 2 秒 · 无 HTTP'],
  ['screen_1s','屏幕每秒 · 无 HTTP'],
  ['http','屏幕每 2 秒 · 持续传图']
 ];
 for (const [key,label] of modes) {
  const rounds = featureMemory.rounds.map(round => round[key]);
  const values = (field, unit) => rounds.map(round => round[field] + unit).join(' / ');
  const successes = rounds.reduce((count, round) => count + round.http_ok, 0);
  const failures = rounds.reduce((count, round) => count + round.http_errors, 0);
  const row = table.insertRow();
  for (const value of [label,values('fps',' fps'),values('rpc_ms',' ms'),
   Math.round(Math.max(...rounds.map(round => round.max_tick_ms)))+' ms',
   bytes(Math.min(...rounds.map(round => round.dma_min))),
   key === 'http' ? successes+'/'+(successes+failures)+' 帧 · '+values('http_ms',' ms') : '—']) {
   row.insertCell().textContent = value;
  }
 }
}

async function refreshFeatureMemory() {
 try {
  const response = await fetch('/api/feature-memory', {cache:'no-store'});
  if (!response.ok) throw new Error('Feature measurement unavailable');
  const next = await response.json();
  if (next?.date === featureMemory?.date && $('featureComparisonRows').childElementCount) return;
  featureMemory = next;
  renderFeatureComparison();
  if (state) renderFunctionMemory(state, state.age_seconds === null || state.age_seconds > 15 || state.paused || Boolean(state.busy));
 } catch {
  set('featureComparisonMeta','暂时无法读取对照试验。');
 }
}

function renderFunctionMemory(s, stale) {
 const live = s.latest;
 const liveLabel = stale ? '最近样本' : '实时';
 const displayBytes = live?.display?.draw_buffer_bytes;
 // Same camera-first boot, 2026-12-03. Measured before/after stage deltas,
 // from .local/20261203T060238-7d3ea88c/boot.log.
 const functions = [
  {name:'板载 Wi-Fi',detail:'12 月 3 日启动实验 · 构造驱动前后净增',sram:135731-17771,psram:0},
  {name:'摄像头',detail:'12 月 3 日启动实验 · 初始化至首帧净增（含期间的分配）',sram:171747-135731,psram:8320148-8084868},
  {name:'Python 对象',detail:liveLabel+' · 按对象已占用估算为 PSRAM',psram:live?.memory?.gc?.used},
  {name:'板上屏幕预览',detail:featureMemory
   ? '运行对照 · 每 2 秒刷新对比暂停预览，已有缓冲保留'
   : '绘制缓冲大小来自板端遥测',buffer:displayBytes,...loadComparison('screen')},
  {name:'HTTP 传图',detail:featureMemory
   ? '运行对照 · 单客户端传图对比空闲，屏幕每 2 秒刷新；复用相机帧'
   : '传图复用相机帧，单帧大小来自板端遥测',buffer:live?.camera?.bytes||undefined,...loadComparison('http')}
 ];
 const maximum = Math.max(1, ...functions.flatMap(item => [item.sram,item.psram,item.buffer]).filter(Number.isFinite).map(Math.abs));
 set('memoryBarScale', '满条 ' + bytes(maximum));
 const body = $('memoryFunctionRows');
 body.replaceChildren();
 for (const item of functions) {
  const row = body.insertRow();
  const heading = document.createElement('th');
  heading.scope = 'row';
  const label = document.createElement('strong');
  label.textContent = item.name;
  const detail = document.createElement('small');
  detail.textContent = item.detail;
  heading.append(label, detail);
  row.append(heading);
  for (const [pool,column] of [['sram','SRAM'],['psram','PSRAM'],['buffer','已知缓冲']]) {
   const cell = row.insertCell();
   const amount = item[pool];
   const measurement = item.measurements?.[pool];
   const valueLabel = document.createElement('span');
   valueLabel.textContent = measurement ? signedMemory(amount) : Number.isFinite(amount) ? bytes(amount) : '—';
   cell.append(valueLabel);
   if (measurement) {
    const rounds = document.createElement('small');
    rounds.textContent = '各轮 ' + measurement.range;
    rounds.title = '各轮采样峰值之差 ' + measurement.peaks;
    cell.append(rounds);
   }
   if (!Number.isFinite(amount)) continue;
   const meter = document.createElement('meter');
   meter.className = 'function-bar function-' + pool;
   meter.max = maximum;
   meter.value = Math.abs(amount);
   meter.setAttribute('aria-label', item.name + ' ' + column);
   meter.setAttribute('aria-valuetext', valueLabel.textContent);
   cell.append(meter);
  }
 }
}

function renderMemoryGauges(s) {
 const stale=s.age_seconds===null||s.age_seconds>15||s.paused||Boolean(s.busy);
 const amount=n=>!Number.isFinite(n)?'—':n>=1048576?(n/1048576).toFixed(2)+' MiB':(n/1024).toFixed(2)+' KiB';
 const arc='M 24 114 A 96 96 0 0 1 216 114';
 const memory=s.latest?.memory;
 const validPool=pool=>Number.isFinite(pool?.total)&&pool.total>0&&Number.isFinite(pool.free)&&pool.free>=0&&pool.free<=pool.total;
 for(const card of document.querySelectorAll('[data-pool]')) {
  const internal=card.dataset.pool==='internal';
  const capacity=internal?512*1024:8*1024*1024;
  const pool=memory?.[card.dataset.pool];
  const gauge=card.querySelector('.resource-gauge');
  if(!gauge.firstElementChild) {
   gauge.innerHTML=`<svg viewBox="0 0 240 190" aria-hidden="true">
    <path d="${arc}" class="gauge-track"/>
    <path d="${arc}" pathLength="100" class="gauge-band gauge-category"/>
    <path d="${arc}" pathLength="100" class="gauge-band gauge-other"/>
    <path d="${arc}" pathLength="100" class="gauge-band gauge-untracked"/>
    <text x="22" y="138" class="gauge-tick">0%</text><text x="120" y="10" class="gauge-tick">50%</text><text x="217" y="138" class="gauge-tick">100%</text>
    <g class="gauge-needle"><path d="M 42 114 L 120 110 L 126 114 L 120 118 Z"/></g>
    <circle cx="120" cy="114" r="5" class="gauge-hub"/>
    <text x="120" y="164" class="gauge-percent">—</text><text x="120" y="184" class="gauge-caption">等待采样</text>
   </svg>`;
   gauge.setAttribute('role','meter');gauge.setAttribute('aria-valuemin','0');gauge.setAttribute('aria-valuemax','100');
  }
  const valid=validPool(pool)&&pool.total<=capacity;
  const used=valid?pool.total-pool.free:null;
  const dma=memory?.dma;
  const dmaUsed=validPool(dma)?dma.total-dma.free:null;
  const pythonUsed=memory?.gc?.used;
  const categoryUsed=internal?dmaUsed:pythonUsed;
  const canAttribute=valid&&Number.isFinite(categoryUsed)&&categoryUsed>=0&&categoryUsed<=used&&
   (!internal||(dma.total<=pool.total&&dma.free<=pool.free));
  const categoryLabel=internal?'DMA 可用区域 · 已用':'Python 对象 · 估算';
  const segments=[
   ['category',categoryLabel,canAttribute?categoryUsed:null],
   ['other',canAttribute?'其余已用':'已用 · 未细分',valid?used-(canAttribute?categoryUsed:0):null],
   ['untracked','堆外 · 当前不可分配',valid?capacity-pool.total:null],
   ['free','当前可分配',valid?pool.free:null]
  ];
  let offset=0;
  for(const [kind,,value] of segments.slice(0,3)) {
   const length=100*(value??0)/capacity;
   const path=gauge.querySelector('.gauge-'+kind);
   path.setAttribute('stroke-dasharray',`${length} ${100-length}`);
   path.setAttribute('stroke-dashoffset',-offset);
   path.style.visibility=length>0?'visible':'hidden';
   offset+=length;
  }
  const percent=valid?100*(capacity-pool.free)/capacity:null;
  card.classList.toggle('resource-stale',stale||!valid);
  card.classList.toggle('resource-critical',valid&&used/pool.total>=.9);
  gauge.querySelector('.gauge-needle').setAttribute('transform',`rotate(${valid?percent*1.8:0} 120 114)`);
  gauge.querySelector('.gauge-needle').style.visibility=valid?'visible':'hidden';
  gauge.querySelector('.gauge-percent').textContent=valid?percent.toFixed(1)+'%':'—';
  const usageLabel='已用或当前不可分配';
  gauge.querySelector('.gauge-caption').textContent=!valid?'暂无有效读数':usageLabel+(stale?' · 历史数据':' · 实时');
  const title=card.querySelector('h3').textContent;
  gauge.setAttribute('aria-label',title+'占用率');
  if(valid)gauge.setAttribute('aria-valuenow',percent.toFixed(2));else gauge.removeAttribute('aria-valuenow');
  gauge.setAttribute('aria-valuetext',valid?`${stale?'历史数据，':''}${usageLabel} ${percent.toFixed(1)}%，动态堆已用 ${amount(used)}，堆外 ${amount(capacity-pool.total)}，可用 ${amount(pool.free)}`:'暂无有效读数');
  const values=card.querySelector('.resource-values');values.replaceChildren();
  for(const [kind,label,value] of segments) {
   if(kind==='untracked'&&value===0)continue;
   const dt=document.createElement('dt'),dd=document.createElement('dd');
   const swatch=document.createElement('span');swatch.className='memory-swatch memory-'+kind;swatch.setAttribute('aria-hidden','true');
   dt.append(swatch,label);dd.textContent=amount(value);
   dd.title=Number.isFinite(value)?value.toLocaleString()+' B':'';values.append(dt,dd);
  }
  const extra=card.querySelector('.pool-extra');
  extra.textContent=internal?`动态堆 ${valid?amount(pool.total):'—'} · 已用 ${valid?(100*used/pool.total).toFixed(1)+'%':'—'} · DMA 最大连续空闲块 ${valid?amount(dma?.largest):'—'}`:
   `最大连续空闲块 ${valid?amount(pool.largest):'—'}`;
 }
}

function render(s){state=s;if(window.renderSensors)window.renderSensors(s);const d=s.latest,m=d?.memory,stale=s.age_seconds===null||s.age_seconds>15||s.paused||Boolean(s.busy);set('connection',s.busy?'正在执行：'+s.busy:s.paused?'采样已暂停':stale?'等待 / 数据已过期':'USB 实时连接');$('connection').parentElement.classList.toggle('live',!stale);set('sampleAge',s.age_seconds===null?'暂无样本':'最近样本 '+Math.round(s.age_seconds)+' 秒前');const mode=d?.mode==='development'?'开发模式':d?.mode==='run'?'运行模式':d?.mode==='select'?'等待按键选择':'';set('boardMeta',[s.port,mode,d?.audio_muted?'功放已关闭':'等待静音读回'].filter(Boolean).join(' · '));set('notice',s.error|| (stale?'当前没有新样本，以下可能是历史数据。':d?.mode==='select'?'请按板上 A 键进入开发模式，或按 B 键离线运行。':d?.mode==='development'?'开发模式已启用 Wi-Fi，摄像头与传感器保持关闭。':d?.mode==='run'?'运行模式使用本地预览，板载 Wi-Fi 已关闭。':d?.camera?.fresh?'当前持续取得新帧。HTTP 取帧状态见下方。':'USB 与遥测正常，当前没有实时图像。请结合 DMA 连续块和启动日志诊断。'));$('notice').classList.toggle('ok',!stale&&Boolean(d?.camera?.fresh));renderMemoryGauges(s);rows('runtime',[['启动方式',d?.boot],['CPU 频率',d?d.cpu_hz/1e6+' MHz':'—'],['USB 请求往返',d?d.latency_ms+' ms':'—'],['最近 tick 工作耗时',d?.loop?.last_us==null?'—':(d.loop.last_us/1000).toFixed(2)+' ms'],['最长 tick 工作耗时',d?.loop?.max_us==null?'—':(d.loop.max_us/1000).toFixed(2)+' ms'],['运行计时',d?Math.floor(d.uptime_ms/1000)+' s':'—']]);rows('camera',[['局域网地址',d?.network?.wifi_enabled===false?'Wi-Fi 已关闭':d?.network?.lan],['热点服务',d?.network?.ap?'就绪':'未就绪'],['实时帧',stale?'状态过期':d?.camera?.fresh?'有新帧':'无新帧'],['帧大小',bytes(d?.camera?.bytes)],['HTTP 验帧',mode?'当前模式不提供网络图像':s.frame.state==='ok'?s.frame.bytes+' B · '+s.frame.latency_ms+' ms':s.frame.state==='no_fresh_frame'?'未测试：无实时帧':s.frame.error||'等待测试'],['相机诊断',d?.camera?.error||'无报告']]);renderMemoryTrends(s.history);renderFunctionMemory(s,stale);set('jobState',s.busy||'空闲');document.querySelectorAll('[data-action]').forEach(b=>b.disabled=Boolean(s.busy)||(Boolean(mode)&&b.dataset.action==='experiments')||(['development','select'].includes(d?.mode)&&['sensors','display_1s','display_2s','display_off'].includes(b.dataset.action))||(d?.mode==='select'&&b.dataset.action==='restart'));if(s.jobs.length)set('jobResult',JSON.stringify(s.jobs.at(-1),null,2));set('serialLog',s.logs.map(x=>new Date(x.time*1000).toLocaleTimeString()+'  '+x.text).join('\n')||'遥测正在采集；无额外启动日志。');}
const names={baseline:'冷启动基线 / 运算',allocation:'受限 Python 内存分配',camera:'仅摄像头',wifi:'仅 Wi-Fi 构造',wifi_camera:'Wi-Fi → 摄像头',camera_wifi:'摄像头 → Wi-Fi'};
async function trials(){try{const r=await fetch('/api/experiments');if(!r.ok)throw Error('读取实验结果失败');const data=await r.json();const body=$('trialRows');body.replaceChildren();if(!data.length){const tr=document.createElement('tr'),td=document.createElement('td');td.colSpan=5;td.textContent='实验尚在进行，完整结果稍后显示。';tr.append(td);body.append(tr);}for(const row of data.slice(-36).reverse()){const tr=document.createElement('tr');const capture=row.events.filter(e=>e.stage==='capture_complete').at(-1);let detail=row.last_stage;if(capture){const a=[...capture.capture_us].sort((a,b)=>a-b);detail+=' · 8 帧 / 中位 '+((a[(a.length-1)>>1]+a[a.length>>1])/2000).toFixed(1)+' ms';}const fail=row.events.find(e=>e.stage==='failed');if(fail)detail=fail.error;for(const [i,text] of [names[row.scenario]||row.scenario,row.repeat,row.passed?'通过':row.outcome==='harness_error'?'工具未采到数据':row.outcome==='exception'?'驱动异常':'超时 / 看门狗',detail,row.recovered?'已恢复':'需检查'].entries()){const td=document.createElement('td');if(i===2){const b=document.createElement('span');b.className='badge'+(row.passed?'':' fail');b.textContent=text;td.append(b);}else if(i===3){const box=document.createElement('details'),title=document.createElement('summary'),pre=document.createElement('pre');title.textContent=text;pre.textContent=row.events.map(e=>e.stage+' | Python free '+bytes(e.memory?.gc?.free)+' | DMA free '+bytes(e.memory?.dma?.free)+' | DMA largest '+bytes(e.memory?.dma?.largest)).join('\n');box.append(title,pre);td.append(box);}else td.textContent=text;tr.append(td);}tr.title=row.evidence+' / '+row.id+'.json';body.append(tr);}}catch(e){set('actionMessage',e.message);}}
async function poll(){try{const r=await fetch('/api/state');if(!r.ok)throw Error('控制台服务返回 '+r.status);render(await r.json());if(refreshCount++%5===0)await Promise.all([trials(),refreshFeatureMemory()]);}catch(e){set('connection','控制台连接中断');$('connection').parentElement.classList.remove('live');set('notice','无法取得新数据：'+e.message);$('notice').classList.remove('ok');document.querySelectorAll('[data-action]').forEach(b=>b.disabled=true);}finally{setTimeout(poll,2000);}}
document.querySelectorAll('[data-action]').forEach(b=>b.addEventListener('click',async()=>{b.disabled=true;try{const r=await fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json','X-K10-Token':state?.token||''},body:JSON.stringify({action:b.dataset.action})});const data=await r.json();if(!r.ok)throw Error(data.error);set('actionMessage','操作已进入队列：'+b.textContent);}catch(e){set('actionMessage',e.message);b.disabled=false;}}));$('refreshTrials').addEventListener('click',trials);window.addEventListener('resize',()=>{if(state)render(state);});poll();
