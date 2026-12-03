'use strict';
let otaAvailable=false;
async function refreshOta(){
 try {
  const r=await fetch('/api/ota/status');
  if(!r.ok)throw Error('状态接口 '+r.status);
  const value=await r.json(),d=value.device;
  otaAvailable=Boolean(value.available);
  document.getElementById('otaConnection').textContent=otaAvailable?'Wi-Fi 开发组件在线':'开发组件尚未连接';
  rows('otaInfo',otaAvailable?[
   ['运行版本',d.running_version||'尚无用户应用'],['运行状态',d.healthy?'健康':d.pending?'试运行中':'开发服务运行中'],
   ['应用槽',d.active_slot||'—'],['上一版本',d.previous_version||'—'],['更新状态',d.pending?'等待健康确认':'已确认 / 无待确认程序'],
   ['应用行为',JSON.stringify(d.application)],['最近恢复原因',d.last_error||'无']
  ]:[['状态',value.automation?.message||'等待板子连接并安装常驻开发组件'],['实板验收',value.automation?.state==='complete'?'已完成':'尚未完成']]);
  document.getElementById('otaDetails').textContent=JSON.stringify(otaAvailable?{core_sha256:d.core_sha256,boot_id:d.boot_id,limits:d.limits,automation:value.automation}:{error:value.error,automation:value.automation},null,2);
 }catch(e){document.getElementById('otaConnection').textContent='无法取得无线更新状态';otaAvailable=false;}
 document.getElementById('otaUpload').disabled=!otaAvailable||Boolean(state?.busy);
 setTimeout(refreshOta,5000);
}
document.getElementById('otaUpload').addEventListener('click',async()=>{
 const button=document.getElementById('otaUpload');button.disabled=true;
 try {
  const file=document.getElementById('otaFile').files[0];
  if(!file)throw Error('请先选择 .k10.json 程序包');
  if(file.size>100000)throw Error('程序包超过 100 KB 上限');
  const packageData=JSON.parse(await file.text());
  const r=await fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json','X-K10-Token':state?.token||''},body:JSON.stringify({action:'ota_update',package:packageData})});
  const result=await r.json();if(!r.ok)throw Error(result.error);
  set('actionMessage','已开始通过 Wi-Fi 上传并试运行 '+packageData.manifest.version);
  document.getElementById('operations').scrollIntoView({behavior:'smooth'});
 }catch(e){set('actionMessage',e.message);button.disabled=!otaAvailable;}
});
refreshOta();
