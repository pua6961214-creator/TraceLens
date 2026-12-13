"use strict";

// Model trace and per-diagnosis conversation share the current job, never a global prompt.
function createWorkspace(){
 let job=null,online=false,turns=[],loading=false,epoch=0,loaded=false;
 const drafts=new Map(),pending=new Map(),failures=new Map();
 const post=(url,data)=>api(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
 function message(id,msg=''){
  $(id).textContent=msg;$(id).hidden=!msg;
 }
 function describeMode(){
  const mode=$('mode').value;
  lab.switchMode(mode);
  message('modeInfo',({
   pilot:'模型独立初判，根据证据决定是否补查和交叉审查。共享黑板会记录共识、分歧和停止原因。',
   repair:'用禁网的 Docker 容器检查 main.py 的语法并运行。程序需使用内置测试输入，不能交互读取。每份补丁都会重新验证输出，只改临时副本。',
   council:'两套本地模型独立判断，按需比对变更或测试。第二轮交换证据，再汇总意见。任务会检索排障知识库。',
   duet:'分析员和审查员共用同一套 Qwen 模型，依次分析、核对证据。',
   agent:'模型根据日志选择可用的只读工具，最终报告由程序校验证据。'
  })[mode]);
 }
 $('mode').onchange=describeMode;
 function method(source){
  return ({hybrid:'向量 + 词法',lexical:'词法'})[source]||source;
 }
 function plan(log){
  const steps=log.filter(e=>e.name==='strategy');
  const recall=log.findLast(e=>e.name==='recall');
  const live=active(job.status);
  $('planBox').hidden=!['council','pilot'].includes(job.mode)&&!steps.length&&!recall&&!log.some(e=>['route','context'].includes(e.name));
  if($('planBox').hidden)return;
  $('planRows').replaceChildren();
  $('planStatus').textContent=live?'执行中':states[job.status];
  for(const [i,e] of steps.entries()){
   const row=el('div',null,'planitem');
   row.append(el('b',i+1),el('span',e.detail),el('time',time(e.time)));
   $('planRows').append(row);
  }
  if(!steps.length)$('planRows').append(el('small',live?'正在读取材料，等待模型规划…':'暂无计划记录'));
  $('hits').hidden=!recall;
  if(recall){
   const list=JSON.parse(recall.detail);
   const opened=new Set([...$('hits').querySelectorAll('details[open]')].map(n=>n.dataset.key));
   $('hits').replaceChildren(el('small',list.length?'匹配到 '+list.length+' 条知识 · 点击查看':'本次未匹配到相关知识'));
   for(const n of list){
    const row=el('details',null,'hit');
    row.dataset.key=job.id+'/'+n.id;row.open=opened.has(row.dataset.key);
    const summary=el('summary',n.title);
    if(n.source || Number.isFinite(n.score)){
     const info=[method(n.source),Number.isFinite(n.score)?'重排分 '+n.score.toFixed(3):''].filter(Boolean);
     summary.append(el('small',info.join(' · '),'rank'));
    }
    row.append(summary,el('p',n.body));$('hits').append(row);
   }
  }
 }
 function rounds(opinions,final){
  $('board').hidden=false;
  $('roles').replaceChildren();
  let tokens=0,ms=0,last=0;
  for(const event of opinions){
   const r=JSON.parse(event.detail);
   if(last!==r.round){
    last=r.round;
    $('roles').append(el('div','第 '+last+' 轮 · '+(last===1?'独立判断':'交叉审查'),'round'));
   }
   const block=el('div',null,'rolecard '+(r.role==='analyst'?'primaryrole':'peer'));
   const head=el('div',null,'row');
   head.append(el('b',(r.role==='analyst'?'分析员':'审查员')+' · '+(labels[r.label]||r.label)),el('small',r.model));
   if(r.fallback)head.append(el('small','已切换备用模型','fallback'));
   block.append(head,el('p',r.reason));
   if(r.next)block.append(el('div','建议　'+r.next,'next'));
   const probe=({read_tests:'请求测试报告',read_diff:'请求代码差异',finish:'提交意见'})[r.probe];
   block.append(el('small',[(r.evidence?.length?'证据 '+r.evidence.join(' / '):'无引用'),probe].filter(Boolean).join('　·　')));
   $('roles').append(block);
   tokens+=(r.usage?.input||0)+(r.usage?.output||0);ms+=r.usage?.ms||0;
  }
  $('cost').textContent='共 '+last+' 轮 · '+tokens+' tokens · 累计推理 '+(ms/1000).toFixed(1)+' 秒';
  $('verdict').textContent=final?(verdict[final.detail]||final.detail):'已收到 '+opinions.length+' 份意见';
 }
 const chatURL=id=>'jobs/'+id+'/chat';
 function displayTurns(){
  const list=$('messages'),id=job.id;
  const waiting=pending.get(id);
  list.replaceChildren();
  $('turnCount').textContent=loading?'读取对话中…':turns.length?'最近 '+turns.length+' 轮':'基于本次报告';
  for(const t of turns){
   const item=el('div',null,'exchange');
   const bar=el('div',null,'row');
   const pin=el('button','存为知识','textbutton');
   pin.type='button';pin.onclick=()=>editNote(t.question,t.answer,id);
   bar.append(el('b','TraceLens · 第 '+t.number+' 轮'),pin);
   item.append(el('p',t.question,'question'),bar,el('p',t.answer,'answer'));
   if(t.sources?.length)item.append(el('small','参考　'+t.sources.join(' · '),'sources'));
   list.append(item);
  }
  if(waiting)list.append(el('p',waiting,'question'),el('small','正在查找相关知识并生成回答，请稍候…','pending'));
  const disabled=!!waiting||!online||loading||!loaded;
  $('question').disabled=disabled;
  $('askSend').disabled=disabled;
  $('askSend').textContent=waiting?'回答中…':'发送 ↑';
  $('suggestions').hidden=disabled||turns.length>0;
  $('chatTip').textContent=!online?'模型或 Python 服务离线，请刷新重试。':waiting?'切换任务后可回来查看':'Ctrl + Enter 发送';
  message('chatError',failures.get(id));
  list.scrollTop=list.scrollHeight;
 }
 async function history(id){
  const gen=++epoch;
  loading=true;loaded=false;
  displayTurns();
  try{
   const data=await api(chatURL(id));
   if(gen!==epoch||job.id!==id)return;
   turns=data;loaded=true;
  }catch(err){
   if(gen===epoch)failures.set(id,'读取对话失败，请刷新。'+err.message);
  }finally{
   if(gen===epoch&&job.id===id){loading=false;displayTurns()}
  }
 }
 function show(next){
  const changed=job?.id!==next.id;
  job=next;
  const ready=job.status==='SUCCEEDED'&&!!job.report;
  $('resultTools').hidden=!ready;
  $('jumpChat').hidden=$('chat').hidden=!ready||job.mode==='repair';
  if(changed){
   ++epoch;turns=[];loading=false;loaded=false;
   $('question').value=drafts.get(job.id)||'';
  }
  if(!ready||job.mode==='repair')return;
  if(pending.has(job.id))displayTurns();
  else{failures.delete(job.id);history(job.id)}
 }
 $('jumpChat').onclick=()=>{
  $('chat').scrollIntoView({block:'center'});
  $('question').focus({preventScroll:true});
 };
 $('question').oninput=()=>drafts.set(job.id,$('question').value);
 $('question').onkeydown=e=>{
  if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)&&!e.isComposing){e.preventDefault();$('ask').requestSubmit()}
 };
 for(const b of $('suggestions').children)b.onclick=()=>{
  $('question').value=b.textContent;$('question').oninput();$('question').focus();
 };
 $('ask').onsubmit=async e=>{
  e.preventDefault();
  const id=job.id,question=$('question').value.trim();
  if(id!==current||loading||!loaded||pending.has(id)||!online)return;
  if(!question){$('question').focus();return}
  const expectedCount=turns.at(-1)?.number||0;
  pending.set(id,question);drafts.set(id,question);failures.delete(id);
  $('question').value='';displayTurns();
  let reload=false;
  try{
   const turn=await post(chatURL(id),{question,expectedCount});
   drafts.delete(id);
   if(job.id===id){
    if((turns.at(-1)?.number||0)!==expectedCount)reload=true;
    else turns=[...turns,turn].slice(-30);
   }
  }catch(err){
   reload=err.status===409||!loaded;
   failures.set(id,err.status===409?'这段对话已更新，请核对后再发送。':err.message);
  }finally{
   pending.delete(id);
   if(job.id===id){
    $('question').value=drafts.get(id)||'';
    if(reload||!loaded)history(id);
    else displayTurns();
   }
  }
 };
 $('pinReport').onclick=()=>{
  const f=job.report.finding;
  editNote(job.title,f.diagnosis+'\n\n复验建议\n'+f.next,job.id);
 };
 // Knowledge is shared only when the user reviews and saves a note.
 let searchEpoch=0,debounce,origin=null;
 function editNote(title='',body='',id=null){
  origin=id;
  $('noteName').value=title.slice(0,$('noteName').maxLength);
  $('noteBody').value=body;
  $('noteHint').textContent=(id?'关联任务 '+id.slice(0,8).toUpperCase()+'。':'')+'请核对内容并移除密钥、个人信息和私有路径。保存后其他任务可以检索。';
  message('noteError');
  $('noteDialog').showModal();
 }
 async function loadNotes(){
  const gen=++searchEpoch;
  const panel=$('notes');
  message('libraryError');
  try{
   const term=$('lookup').value.trim();
   const hybrid=!!term&&$('hybrid').checked;
   const notes=await api((hybrid?'retrieval':'notes')+'?q='+encodeURIComponent(term));
   if(gen!==searchEpoch)return;
   panel.replaceChildren();
   if(!notes.length)panel.append(el('p','未找到相关知识，请尝试其他关键词。','hint'));
   if(!term&&$('hybrid').checked)panel.append(el('small','输入具体问题后可查看混合检索的排名和分数。'));
   for(const hit of notes){
    const n=hybrid?hit.note:hit;
    const item=el('details',null,'knowledge');
    const summary=el('summary');
    summary.append(el('b',n.title),el('small',n.builtin?'内置':'已保存',n.builtin?'tag builtin':'tag'));
    if(hybrid){
     const scores=[method(hit.source),'重排分 '+Number(hit.score).toFixed(3)];
     if(Number.isFinite(hit.lexical))scores.push('词法 '+hit.lexical.toFixed(2));
     if(hit.source==='hybrid'&&Number.isFinite(hit.cosine))scores.push('余弦 '+hit.cosine.toFixed(3));
     summary.firstChild.append(el('small',scores.filter(Boolean).join(' · '),'rank'));
    }
    item.append(summary,el('p',n.body));
    if(!n.builtin){
     const bar=el('div',null,'row');
     const del=el('button','删除','textbutton remove');
     const src=(n.jobId?'任务 '+n.jobId.slice(0,8).toUpperCase()+' · ':'')+new Date(n.time).toLocaleDateString('zh-CN');
     bar.append(el('small',src),del);
     del.onclick=async()=>{
      if(!confirm('确定删除知识《'+n.title+'》？此操作不会删除原诊断记录。'))return;
      del.disabled=true;
      try{
       await api('notes/'+encodeURIComponent(n.id),{method:'DELETE'});
       await loadNotes();
      }catch(err){message('libraryError',err.message);del.disabled=false}
     };
     item.append(bar);
    }
    panel.append(item);
   }
  }catch(err){if(gen===searchEpoch)message('libraryError',err.message)}
 }
 $('library').onclick=()=>{
  $('lookup').value='';
  $('notes').replaceChildren(el('p','正在读取知识库…','hint'));
  $('libraryDialog').showModal();loadNotes();
 };
 $('hybrid').onchange=()=>{clearTimeout(debounce);loadNotes()};
 $('lookup').oninput=()=>{++searchEpoch;clearTimeout(debounce);debounce=setTimeout(loadNotes,220)};
 $('libraryClose').onclick=()=>$('libraryDialog').close();
 $('addNote').onclick=()=>editNote();
 $('noteClose').onclick=()=>$('noteDialog').close();
 $('noteDialog').oncancel=e=>{if($('saveNote').disabled)e.preventDefault()};
 $('noteForm').onsubmit=async e=>{
  e.preventDefault();
  const title=$('noteName').value.trim(),body=$('noteBody').value.trim();
  if(!title||!body){message('noteError','请填写标题和排障经验。');return}
  if(body.length>$('noteBody').maxLength){message('noteError','请将正文缩短至 4000 字以内。');return}
  $('saveNote').disabled=$('noteClose').disabled=true;
  try{
   await post('notes',{title,body,jobId:origin});
   $('noteDialog').close();
   if($('libraryDialog').open){$('lookup').value='';await loadNotes()}
   else warn({message:'已保存到排障知识库'});
  }catch(err){message('noteError',err.message)}
  finally{$('saveNote').disabled=$('noteClose').disabled=false}
 };
 return {show,plan,rounds,describeMode,health(h){online=h.duet&&h.pilot}};
}
