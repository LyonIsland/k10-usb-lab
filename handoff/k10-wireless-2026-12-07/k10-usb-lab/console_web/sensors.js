'use strict';
window.renderSensors = function(s) {
 const sample=s.latest, readings=sample?.sensors;
 const stale=s.age_seconds===null||s.age_seconds>15||s.paused||Boolean(s.busy);
 const off=sample?.sensors_enabled===false;
 const format=(name,unit='')=>{
  if(off)return '已停用';
  const r=readings?.[name];
  if(!r)return '等待采样';
  if(!r.ok)return '读取失败：'+r.error;
  if(Array.isArray(r.value))return r.value.map(x=>Number(x).toFixed(0)).join(' / ');
  return typeof r.value==='number'?r.value.toFixed(name.startsWith('button_')?0:2)+unit:String(r.value);
 };
 set('sensorStatus',stale?'历史数据 / 采样暂停':sample?.mode==='select'?'等待开机选择':off?'开发模式 · 传感器已停用':readings?'实时采样':'等待采样');
 rows('sensorValues',[
  ['温度',format('temperature_c',' °C')],['相对湿度',format('humidity_percent',' %')],
  ['光线 · 厂商原始值',format('light')],['加速度 X / Y / Z · 原始值',format('acceleration')],
  ['按键 A · 原始状态',format('button_a')],['按键 B · 原始状态',format('button_b')],
  ['本组读取往返',sample?.sensor_latency_ms==null?'—':sample.sensor_latency_ms+' ms']
 ]);
 const history=s.history.filter(x=>x.sensors_enabled!==false&&x.sensors);
 const failures=history.reduce((total,x)=>total+Object.values(x.sensors).filter(r=>!r.ok).length,0);
 const observed=name=>[...new Set(history.filter(x=>x.sensors[name]?.ok).map(x=>x.sensors[name].value))].join(' / ')||'尚无数据';
 rows('sensorHealth',[
  ['最近有效采样组数',history.length],['传感器错误读数',failures],
  ['观察到的 A 状态',observed('button_a')],['观察到的 B 状态',observed('button_b')],
  ['功放静音',sample?.audio_muted?'读回确认已关闭':'等待确认'],
  ['摄像头',stale?'状态过期':sample?.camera?.fresh?'正在产生新帧':sample?.camera?.error||'暂无新帧'],
  ['DMA 最大连续块',bytes(sample?.memory?.dma?.largest)]
 ]);
 const previous=s.history.length>1?s.history[s.history.length-2]:null;
 const elapsed=sample&&previous?sample.uptime_ms-previous.uptime_ms:0;
 const frames=sample?.camera?.frames-previous?.camera?.frames;
 rows('cameraPerformance',[
  ['本次开机已取帧数',sample?.camera?.frames??'等待采样'],
  ['采样区间取帧率',!stale&&elapsed>0&&frames>=0?(frames*1000/elapsed).toFixed(2)+' 帧/秒':'—'],
  ['板上屏幕预览',sample?.camera?.display_enabled===false?'已暂停':sample?.camera?.display_interval_ms?'每 '+sample.camera.display_interval_ms/1000+' 秒刷新':'等待采样'],
  ['最近取帧及显示调度耗时',sample?.camera?.capture_last_us==null?'—':(sample.camera.capture_last_us/1000).toFixed(1)+' ms'],
  ['显示诊断',sample?.camera?.screen_error||'无报告'],
  ['DMA 余量',stale?'状态过期':sample?.memory?.dma?.largest<4096?'余量很低；启用其他外设前应重新测试':'见实时内存曲线']
 ]);
};
