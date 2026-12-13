"use strict";
const $=id=>document.getElementById(id);
const labels={fixed:'验证通过',unresolved:'未通过验证',compile:'语法 / 名称 / 编译错误',test:'测试断言',dependency:'依赖解析',jdk:'JDK 版本',unknown:'待确认'};
const states={QUEUED:'排队中',RUNNING:'执行中',SUCCEEDED:'已完成',FAILED:'执行失败',PAUSED:'已暂停',CANCELLED:'已取消'};
const modes={pilot:'动态协作',repair:'修复验证',council:"双模型协作",duet:"Python 双角色协作",qwen:'规则取证 + Qwen 复核',rules:'规则基线',ollama:'Ollama 工具调用',agent:'Qwen 自主取证'};
const names={blackboard:'更新共享黑板',route:'选择推理模型',context:'整理上下文',sandbox:'运行 Docker 验证',patch:'生成修复补丁',strategy:"制定执行计划",opinion:"提交模型意见",recall:"检索排障知识",analyst:"分析员初判",reviewer:"审查员核对",consensus:"汇总角色意见",queue:'接收材料',start:'启动任务',read_log:'读取构建日志',read_diff:'比对代码变更',read_tests:'读取测试报告',verify:'校验证据',retrieve:'检索排障手册',review:'调用本地模型',model:'收到复核建议',done:'保存报告',pause:'暂停',resume:'恢复',retry:'重试',cancel:'取消',failed:'执行失败',invalid:'校验未通过',duplicate:'忽略重复操作',plan:'模型选择工具'};
names.guard='证据交叉核对';
names.rejected='拒绝无效补丁';
let jobs=[],samples=[],current='',events=[],source=null,generation=0,model=false,council=false,timer;
const active=s=>s==='RUNNING'||s==='QUEUED';
function el(tag,txt,cl){const n=document.createElement(tag);if(txt!=null)n.textContent=txt;if(cl)n.className=cl;return n}
const time=(v)=>new Date(v).toLocaleTimeString('zh-CN',{hour12:false});
const lab=createLab(),desk=createWorkspace();
async function api(url,opts){
 const res=await fetch('/api/'+url,opts);
 if(!res.ok){
   const msg=({400:'请检查输入内容和长度',404:'记录不存在，请刷新',409:'任务状态已变化，请刷新',413:'输入材料过大，请缩短日志',429:'模型繁忙，请稍后重试',502:'模型服务异常，请检查连接',503:'协作服务暂不可用，请稍后重试',504:'推理超时，请稍后重试'})[res.status];
   throw Object.assign(new Error(msg||'请求失败，状态码 '+res.status),{status:res.status});
 }
 return res.status===204?null:res.json();
}
function warn(err){$('toast').textContent=err.message;$('toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('toast').hidden=true,5000)}
function sidebar(){
 $('count').textContent=jobs.length;$('jobs').replaceChildren();
 for(const j of jobs.filter(x=>x.title.toLowerCase().includes($('filter').value.toLowerCase()))){
  const item=el('button',null,'job'+(j.id===current?' active':''));item.title=j.title;
  const meta=el('small',((j.mode==='repair'&&j.status==='SUCCEEDED'&&labels[j.report?.finding?.label])||states[j.status])+'  ·  '+new Date(j.created).toLocaleDateString('zh-CN')+'  '+time(j.created));
  meta.prepend(el('i',null,j.report?.finding?.label==='unresolved'?'FAILED':j.status));item.append(el('span',j.title),meta);item.onclick=()=>openJob(j.id).catch(warn);$('jobs').append(item);
 }
}
function draw(j){
 $('current').hidden=false;$('empty').hidden=true;$('export').disabled=false;
 $('title').textContent=j.title;$('run').textContent='RUN / '+j.id.slice(0,8).toUpperCase()+'    ·    '+states[j.status];
 const rep=j.report;
 $('resultHeading').textContent=j.mode==='repair'?'修复结论':'诊断结论';
 $('label').classList.toggle('untested',rep?.finding.label==='unresolved');
 $('meta').textContent=[modes[j.mode],new Date(j.created).toLocaleString('zh-CN',{hour12:false}),'第 '+j.attempt+' 次执行',rep?rep.millis+' ms':''].filter(Boolean).join('　 · 　');
 $('label').textContent=rep?(labels[rep.finding.label]||rep.finding.label):states[j.status];
 $('reason').textContent=rep?rep.finding.diagnosis:j.error||(active(j.status)?(j.mode==='repair'?'正在准备隔离验证，请稍候…':'正在处理构建材料，请稍候…'):states[j.status]);
 $('verify').textContent=rep?'复验建议　'+rep.finding.next:'';
 if(['agent','duet','council','pilot'].includes(j.mode)&&rep){
   const note=events.some(e=>e.name==='guard')?'最终报告经过规则补证或修正，详见执行轨迹。':'引用已校验，模型意见需复核。';
   $('verify').append(el('small',note,'notice'));
 }
 $('review').hidden=!rep?.review;$('guideBox').hidden=!rep||!rep.guide||j.mode==='repair';
 if(rep?.review){
   $('suggestion').textContent=rep.review.text;
   $('tokens').textContent='输入 '+rep.review.inputTokens+' tokens　/　输出 '+rep.review.outputTokens+' tokens　·　'+rep.review.millis+' ms　·　模型建议需复核';
 }
 $('guide').textContent=rep?.guide||'';
 $('refs').textContent=rep?'已核对 '+Object.keys(rep.evidence).length+' 条引用':'等待诊断结果';
 $('evidence').replaceChildren();
 for(const [ref,line] of Object.entries(rep?.evidence||{})){
   const proof=el('div',null,'proof');proof.append(el('b',ref),el('span',line));$('evidence').append(proof);
 }
 lab.show(j);desk.show(j);
 $('controls').replaceChildren();
 function button(label,fn){const b=el('button',label);b.onclick=()=>fn().catch(warn);$('controls').append(b)}
 async function control(action){await api('jobs/'+j.id+'/'+action,{method:'POST'});if(current===j.id)await openJob(j.id)}
 if(active(j.status))button('暂停',()=>control('pause'));
 if(j.status==='PAUSED')button('继续',()=>control('resume'));
 if(active(j.status)||j.status==='PAUSED')button('取消',()=>control('cancel'));
 if(j.status==='FAILED')button('重试',()=>control('retry'));
}
const verdict={agreed:'类别一致',insufficient:'证据不足',conflict:'意见不一致'};
function board(){
 desk.plan(events);lab.render(events);
 const opinions=events.filter(e=>e.name==='opinion');
 if(opinions.length){desk.rounds(opinions,events.findLast(e=>e.name==='consensus'));return}
 const turns=events.filter(e=>['analyst','reviewer'].includes(e.name));
 $('board').hidden=!turns.length;
 $('roles').replaceChildren();
 if(!turns.length)return;
 let tokens=0,ms=0;
 for(const e of turns){
  const r=JSON.parse(e.detail),block=el('div',null,'rolecard');
  const header=el('div',null,'row');
  const who=e.name==='analyst'?'分析员':'审查员';
  header.append(el('b',who+' · '+labels[r.label]), el('small','第 '+r.turn+' 轮'));
  block.append(header,el('p',r.reason),el('small','证据 '+r.evidence.join(' / ')+'　·　'+({read_tests:'请求测试报告',read_diff:'请求代码差异',finish:'提交意见'})[r.probe]));
  $('roles').append(block);tokens+=r.usage.input+r.usage.output;ms+=r.usage.ms;
 }
 $('cost').textContent='共享 Qwen 1.5B　·　'+tokens+' tokens　·　推理 '+(ms/1000).toFixed(1)+' 秒';
 const final=events.findLast(e=>e.name==='consensus');
 $('verdict').textContent=final?verdict[final.detail]:'已记录 '+turns.length+' 轮';
}
function renderEvents(){
 board();
 const expanded=new Set([...$('events').querySelectorAll('details[open]')].map(el=>el.dataset.seq));
 $('events').replaceChildren();$('total').textContent=events.length+' 条记录';
 for(const e of events){
  const box=el('details',null,'step '+e.name),head=el('summary',names[e.name]||e.name);
  box.dataset.seq=e.seq;box.open=expanded.has(String(e.seq));
  if(e.name==='opinion'){
    const r=JSON.parse(e.detail);
    head.textContent='第 '+r.round+' 轮 · '+(r.role==='analyst'?'分析员':'审查员');
  }
  head.append(el('time',time(e.time)));box.append(head,el('code',e.name+(e.attempt?' · #'+e.attempt:'')),el('pre',e.name==='consensus'?(verdict[e.detail]||e.detail):['analyst','reviewer','opinion','recall','blackboard','patch','sandbox'].includes(e.name)?JSON.stringify(JSON.parse(e.detail),null,2):e.detail));$('events').append(box);
 }
}
async function openJob(id){
 const gen=++generation;
 source?.close();source=null;
 if(!id)return;
 if(current!==id)$('events').replaceChildren();
 current=id;location.hash=id;
 const [j,list,data]=await Promise.all([api('jobs/'+id),api('jobs'),api('jobs/'+id+'/history')]);
 if(gen!==generation)return;
 jobs=list;events=data;draw(j);sidebar();renderEvents();
 if(active(j.status)){
   if(['done','failed','pause','cancel'].includes(events.at(-1)?.name))return openJob(id);
   const stream=source=new EventSource('/api/jobs/'+id+'/events?after='+(events.at(-1)?.seq||0));
   stream.onmessage=ev=>{
     if(gen!==generation)return;
     const e=JSON.parse(ev.data);
     if(e.seq>(events.at(-1)?.seq||0)){events.push(e);renderEvents()}
     if(['done','failed','cancel','pause','start'].includes(e.name)){stream.close();openJob(id).catch(warn)}
   };
   stream.onerror=()=>{stream.close();setTimeout(()=>{if(gen===generation)openJob(id).catch(warn)},1500)};
 }
}
function fill(){
 const s=samples[Number($('sample').value)]||{};
 $('name').value=s.title||'';for(const k of ['log','diff','tests'])$(k).value=s[k]||'';
}
function create(forceMode){
 $('sample').value='0';
 $('mode').value=forceMode||lab.defaultMode()||(council?'council':model?'qwen':'rules');
 fill();lab.initForm();desk.describeMode();$('dialog').showModal();
 $('dialog').scrollTop=0;
}
async function refresh(){
 const [health,list,s]=await Promise.all([api('health'),api('jobs'),api('samples')]);model=health.qwen;council=health.council&&health.duet&&model;
 desk.health(health);
 $('mode').querySelector('[value="council"]').disabled=!council;
 $('modelState').textContent=council?'双模型协作在线':model?'Qwen 1.5B 在线':'规则模式可用';
 $('modelState').append(el('br'),document.createTextNode(health.node+' · '+health.storage+(health.redis==='OFF'?'':' · Redis '+health.redis)));
 jobs=list;samples=s;
 $('sample').replaceChildren(new Option('自定义构建材料','-1'),...s.map((item,i)=>new Option(item.title,i)));
 for(const o of $('mode').options)if(['qwen','agent','duet'].includes(o.value))o.disabled=!model||(o.value==='duet'&&!health.duet);
 $('modelState').append(el('br'),document.createTextNode(health.duet?'Python 协作服务在线':'Python 协作服务离线'));
 lab.health(health);
 sidebar();
 const preferred=current||location.hash.slice(1);
 if(jobs.length)await openJob(jobs.find(j=>j.id===preferred)?.id||jobs[0].id);
}
$('launchRepair').onclick=()=>create('repair');
$('new').onclick=$('example').onclick=()=>create();$('close').onclick=()=>$('dialog').close();
$('filter').oninput=sidebar;$('refresh').onclick=()=>refresh().catch(warn);$('sample').onchange=fill;
$('create').onsubmit=async e=>{
 e.preventDefault();$('send').disabled=true;
 try{
  const data=lab.submission();
  const j=await api('jobs?mode='+$('mode').value,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(data)});
  $('dialog').close();$('filter').value='';await openJob(j.id);
 }catch(err){$('createError').textContent=err.message;$('createError').hidden=false}finally{$('send').disabled=false}
};
$('export').onclick=async()=>{
 try{
 const id=current;
 const [job,history,chat]=await Promise.all([api('jobs/'+id),api('jobs/'+id+'/history'),api('jobs/'+id+'/chat')]);
 const blob=new Blob([JSON.stringify({job,history,chat},null,2)],{type:'application/json'});
 const a=el('a');a.download='TraceLens-'+id.slice(0,8)+'.json';a.href=URL.createObjectURL(blob);a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000);
 }catch(err){warn(err)}
};
refresh().catch(warn);
setInterval(async()=>{
 if(document.hidden||!jobs.some(j=>active(j.status)))return;
 try{
   const latest=await api('jobs');
   const stateOf=list=>list.find(j=>j.id===current)?.status;
   const changed=stateOf(jobs)!==stateOf(latest);
   jobs=latest;sidebar();
   if(changed&&current)await openJob(current);
 }catch(e){warn(e)}
},3500);
