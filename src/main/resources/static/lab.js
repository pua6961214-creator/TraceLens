"use strict";

// The workbench also reads jobs created by older releases. Rich panels only
// consume recorded events; switching jobs never re-executes a model or a patch.
function createLab(){
 let job=null,pilot=false,repair=false;
 const titles={diagnosis:'',repair:''};
 const fixtures={
  compile:{title:'编译失败 · 调用旧方法名',expected:'OK',code:[
   'public class Main {',
   '    static String clean() {',
   '        return "OK";',
   '    }',
   '    public static void main(String[] args) {',
   '        System.out.println(oldName());',
   '    }',
   '}'
  ].join('\n')},
  assertion:{title:'输出不符 · 两数之和',expected:'5',code:[
   'public class Main {',
   '    static int sum(int a, int b) {',
   '        return a - b;',
   '    }',
   '    public static void main(String[] args) {',
   '        System.out.println(sum(2, 3));',
   '    }',
   '}'
  ].join('\n')}
 };
 function health(h){
  pilot=!!h.pilot;
  for(const mode of ['pilot','repair']){
   const option=$('mode').querySelector('[value="'+mode+'"]');
   option.disabled=!h[mode];
  }
  $('launchRepair').disabled=!h.repair;
  $('launchRepair').title=h.repair?'运行 Java 隔离验证':'启动模型和 Docker 验证服务后刷新';
  const state=$('modelState');
  if(pilot){
   state.replaceChildren(el('span','动态协作在线','ready'));
   for(const model of [...new Set([h.primaryName,h.peerName].filter(Boolean))])state.append(el('span',model));
   if(!h.strong)state.append(el('span','主模型降级运行','warn'));
   state.append(el('span',[h.node,h.storage,h.redis==='OFF'?'':'Redis '+h.redis].filter(Boolean).join(' · ')));
  }
  state.append(el('span',h.embedding?'向量检索在线':'词法检索'),el('span',h.repair?'Docker 验证在线':'Docker 验证离线'));
  $('retrievalState').textContent=h.embedding?'向量服务在线 · 可混合重排':'向量服务离线 · 使用词法检索';
 }
 const count=()=>$('sourceSize').textContent=$('javaSource').value.length+' / 16000';
 function sample(){
  const s=fixtures[$('repairSample').value];
  titles.repair=s?.title||'';
  $('javaSource').value=s?.code||'';
  $('expectedOutput').value=s?.expected||'';
  if(repair)$('name').value=titles.repair;
  $('createError').hidden=true;
  count();
 }
 $('repairSample').onchange=sample;
 $('javaSource').oninput=count;
 function initForm(){
  repair=false;
  titles.diagnosis=$('name').value;
  $('repairSample').value='compile';
  sample();
 }
 function switchMode(mode){
  const next=mode==='repair';
  if(next!==repair){
   titles[repair?'repair':'diagnosis']=$('name').value;
   $('name').value=titles[next?'repair':'diagnosis'];
  }
  repair=next;
  $('createError').hidden=true;
  $('createHeading').textContent=repair?'Java 修复验证':'新建诊断';
  $('sampleLabel').hidden=$('diagnosticFields').hidden=repair;
  $('repairLabel').hidden=$('repairFields').hidden=!repair;
  $('log').required=!repair;$('javaSource').required=repair;
  $('send').textContent=repair?'运行并验证 →':'开始诊断 →';
 }
 function submission(){
  const title=$('name').value.trim();
  if(!title)throw Error('请填写任务名称');
  const log=$(repair?'javaSource':'log').value;
  if(!log.trim())throw Error(repair?'请输入 Main.java 源码':'请填写构建日志');
  return {title,log,diff:repair?'':$('diff').value,tests:$(repair?'expectedOutput':'tests').value};
 }
 function show(j){
  if(j.id!==job?.id){
   $('checks').replaceChildren();$('hits').replaceChildren();
   $('sourcePanel').open=false;
  }
  job=j;
 }
 function section(title,content){
  const row=el('div',null,'finding');
  row.append(el('b',title),el('span',content));return row;
 }
 function renderBoard(log){
  const last=log.findLast(event=>event.name==='blackboard');
  $('blackboard').hidden=!last;
  if(!last)return;
  const state=JSON.parse(last.detail);
  $('stage').textContent='第 '+state.round+' 轮';
  const findings=$('findings');
  findings.replaceChildren();
  for(const [title,items] of [['共识',state.agreed],['待核对',state.issues]]){
   if(items?.length)findings.append(section(title,items.join('\n')));
  }
  if(state.draft)findings.append(section('当前结论',state.draft));
  $('stopReason').hidden=!state.stop;
  $('stopReason').textContent=state.stop?'停止原因　'+state.stop:'';
 }
 function renderRouting(log){
  const events=log.filter(e=>e.name==='route'||e.name==='context');
  const panel=$('routeMetrics');
  panel.hidden=!events.length;
  panel.replaceChildren();
  for(const type of ['route','context']){
   const item=events.findLast(e=>e.name===type);
   if(item)panel.append(section(type==='route'?'模型路由':'上下文',item.detail));
  }
 }
 const outcomes={
  compile_error:'编译失败',runtime_error:'运行失败',mismatch:'输出不符',
  passed:'验证通过',timeout:'运行超时',infra_error:'验证环境异常'
 };
 function drawCheck(c,opened){
  const box=el('details',null,'check');
  const title=el('summary');
  box.dataset.attempt=c.attempt;
  box.open=opened.has(String(c.attempt));
  title.append(el('span',c.attempt?'补丁 '+c.attempt:'原始代码'),
               el('b',outcomes[c.status]||c.status,c.status==='passed'?'ok':'warn'),
               el('small',c.ms+' ms'));
  box.append(title,el('small','预期标准输出'),el('pre',c.expected||'（空）'),
              el('small',c.status==='passed'||c.status==='mismatch'?'实际输出':'验证记录'),el('pre',c.output||'（空）'));
  return box;
 }
 function renderRepair(log){
  $('repairBox').hidden=job.mode!=='repair';
  if($('repairBox').hidden)return;
  const checks=log.filter(e=>e.name==='sandbox').map(e=>JSON.parse(e.detail));
  const patches=log.filter(e=>e.name==='patch').map(e=>JSON.parse(e.detail));
  const progress=active(job.status)?'执行中':states[job.status];
  $('repairStatus').textContent=checks.length?checks.length+' 次运行 · '+progress:progress;
  const rows=$('checks');
  const opened=new Set([...rows.querySelectorAll('details[open]')].map(el=>el.dataset.attempt));
  rows.replaceChildren(...checks.map(c=>drawCheck(c,opened)));
  if(!checks.length)rows.append(el('small',active(job.status)?'等待原始代码编译结果…':'未收到验证结果'));
  $('changes').hidden=!patches.length;
  if(!patches.length)return;
  const latest=patches.at(-1);
  const lastResult=checks.findLast(c=>c.attempt===latest.attempt);
  const passed=lastResult?.status==='passed';
  $('changeHeading').textContent='补丁 '+latest.attempt+' · '+(passed?'已通过':lastResult?'未通过':'尚未验证');
  $('changeHeading').className=passed?'ok':'warn';
  const diff=$('patchView');
  diff.replaceChildren();
  for(const [mark,value,cls] of [['−',latest.before,'before'],['+',latest.after,'after']]){
   for(const line of value.split('\n'))diff.append(el('span',mark+' '+line,cls));
  }
  $('patchReason').textContent=[latest.model,latest.reason].filter(Boolean).join(' · ');
  $('sourceView').textContent=latest.source;
  const untested='此补丁尚未通过验证，请先检查运行结果。';
  $('repairTip').textContent=passed?'仅通过本次输出检查。应用到项目之前，请复核补丁并运行完整测试。':untested;
 }
 $('copySource').onclick=async()=>{
  try{
   await navigator.clipboard.writeText($('sourceView').textContent);
   warn({message:'已复制 Main.java'});
  }catch{
   $('sourcePanel').open=true;
   const range=document.createRange();range.selectNodeContents($('sourceView'));
   const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);
   warn({message:'已选中源码，请手动复制'});
  }
 };
 $('downloadSource').onclick=()=>{
  const file=new Blob([$('sourceView').textContent],{type:'text/plain;charset=utf-8'});
  const link=document.createElement('a');link.href=URL.createObjectURL(file);link.download='Main.java';link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),3000);
 };
 function render(log){
  renderRouting(log);
  renderBoard(log);
  renderRepair(log);
 }
 return {initForm,switchMode,submission,show,render,health,defaultMode(){return pilot?'pilot':''}};
}
