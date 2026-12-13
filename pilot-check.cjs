'use strict';
// Real browser checks against local FastAPI nodes. node pilot-check.cjs [--smoke] [8887] [peer-port]
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');

function origin(input){
 const url=new URL(/^\d+$/.test(input)?'http://127.0.0.1:'+input:input);
 assert(['127.0.0.1','localhost','[::1]'].includes(url.hostname),'Only local nodes are supported');
 return url.origin;
}
const quick=process.argv.includes('--smoke');
const args=process.argv.slice(2).filter(value=>value!=='--smoke');
const A=origin(args[0]||'8887'),B=origin(args[1]||A);
const reports=path.join(__dirname,quick?'data':'reports');
const privateUI='#jobs, #count {opacity:0 !important}';
const errors=[];
const jobs={};
const timeout=400000;
const code=id=>id.slice(0,8).toUpperCase();
const jobUrl=(node,id)=>node+'/api/jobs/'+id;

async function get(url){
 const response=await fetch(url,{signal:AbortSignal.timeout(30000)});
 assert.ok(response.ok,'GET '+new URL(url).pathname+' returned '+response.status);
 return response.json();
}
async function post(page,selector,url){
 const waiting=page.waitForResponse(r=>r.url()===url&&r.request().method()==='POST',{timeout:45000});
 const [response]=await Promise.all([waiting,page.click(selector)]);
 assert.ok(response.ok(),'POST '+new URL(url).pathname+' returned '+response.status());
 return response.json();
}
async function open(browser,node,id){
 const page=await browser.newPage({viewport:{width:1440,height:1050}});
 page.setDefaultTimeout(25000);
 page.on('pageerror',error=>errors.push(error.message));
 await page.goto(node+(id?'/#'+id:'/'));
 await page.locator('#sample option[value="0"]').waitFor({state:'attached'});
 if(id)await page.locator('#run').filter({hasText:code(id)}).waitFor();
 return page;
}
async function run(page,node,mode){
 const job=await post(page,'#send',node+'/api/jobs?mode='+mode);
 assert.match(job.id,/^[a-f0-9-]{36}$/i);
 jobs[mode]={id:job.id,node};
 console.log(mode,'submitted',node+'/#'+job.id);
 await page.waitForURL('**/#'+job.id);
 await page.locator('#run').filter({hasText:code(job.id)}).waitFor();
 await page.locator('.step.done,.step.failed,.step.cancel').first().waitFor({timeout});
 const final=await get(jobUrl(node,job.id));
 assert.equal(final.status,'SUCCEEDED',job.id+' '+(final.error||final.status));
 assert.equal(final.mode,mode);
 assert.ok(final.report?.finding,'No report for '+job.id);
 console.log(mode,'completed',job.id,'label',final.report.finding.label);
 return final;
}
async function screenshot(page,history,name){
 const masks=[];
 if(history.some(e=>e.name==='recall'&&JSON.parse(e.detail).some(n=>!n.id?.startsWith('builtin-')))){
  for(const selector of ['#hits','#roles','#findings','#reason','#verify','#messages'])masks.push(page.locator(selector));
 }
 await page.evaluate(()=>window.scrollTo(0,0));
 await page.screenshot({path:path.join(reports,name+'-ui.png'),fullPage:true,style:privateUI,mask:masks,maskColor:'#122334'});
 await page.setViewportSize({width:390,height:844});
 assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),name+' mobile overflow');
 await page.setViewportSize({width:1440,height:1050});
}
async function blackboard(page,id){
 await page.locator('#blackboard').waitFor();
 await page.locator('#stopReason').waitFor();
 const stopped=await page.locator('#stopReason').innerText();
 assert(stopped.replace(/^停止原因\s*/,'').trim(),'Missing stop reason for '+id);
 assert(await page.locator('#planRows .planitem').count()>0,'No plan for '+id);
 assert(await page.locator('#board .rolecard').count()>=2,'Missing independent opinions for '+id);
}
async function smoke(browser,page){
 await page.click('#new');
 await page.selectOption('#mode','rules');
 await page.selectOption('#sample','0');
 assert.match(await page.inputValue('#log'),/NameError: name 'normalize'/);
 const job=await run(page,A,'rules');
 assert.equal(job.report.finding.label,'compile');
 for(const ref of ['L4','D2'])assert.ok(job.report.evidence[ref],'Missing evidence '+ref);
 const peer=await open(browser,B,job.id);
 await peer.locator('.step.done').waitFor();
 assert.equal(await peer.locator('#reason').textContent(),job.report.finding.diagnosis);
 const history=await get(jobUrl(B,job.id)+'/history');
 assert.equal(history.at(-1).name,'done');
 await screenshot(peer,history,'rules');
 if(await peer.isEnabled('#launchRepair')){
  await peer.click('#launchRepair');
  assert.equal(await peer.inputValue('#repairSample'),'mixed');
  const sample=fs.readFileSync(path.join(__dirname,'examples','repair','main.py'),'utf8');
  assert.equal((await peer.inputValue('#pythonSource')).trim(),sample.trim().replaceAll('\r\n','\n'));
  assert.equal(await peer.inputValue('#expectedOutput'),'5');
  await peer.screenshot({path:path.join(reports,'repair-form.png'),style:privateUI});
 }
 console.log('Verified rules, replay and mobile layout without model inference');
}
async function pilot(browser,page){
 await page.click('#new');
 assert.equal(await page.inputValue('#mode'),'pilot','Dynamic investigation should be the default');
 await page.selectOption('#sample','0');
 assert.match(await page.inputValue('#log'),/normalize/);
 await page.fill('#name','动态协作 · Python 函数改名');
 const job=await run(page,A,'pilot');
 await blackboard(page,job.id);
 const peer=await open(browser,B,job.id);
 await peer.locator('.step.done').waitFor();
 await blackboard(peer,job.id);
 const history=await get(jobUrl(B,job.id)+'/history');
 const board=history.filter(e=>e.name==='blackboard').map(e=>JSON.parse(e.detail)).at(-1);
 assert.ok(board?.round>0&&board.stop?.trim(),'Missing final blackboard');
 assert.ok((await peer.locator('#stopReason').innerText()).includes(board.stop));
 console.log('Peer node confirmed',B+'/#'+job.id,'round',board.round,'stop',board.stop);
 await screenshot(peer,history,'pilot');
 return peer;
}
async function repair(page){
 await page.click('#launchRepair');
 assert.equal(await page.inputValue('#mode'),'repair');
 await page.selectOption('#repairSample','mixed');
 assert.match(await page.inputValue('#pythonSource'),/old_sum\(2, 3\)/);
 assert.equal(await page.inputValue('#expectedOutput'),'5');
 await page.fill('#name','Docker 修复验证 · Python 调用与计算错误');
 const job=await run(page,B,'repair');
 const history=await get(jobUrl(B,job.id)+'/history');
 await page.locator('#checks .check').first().waitFor();
 await screenshot(page,history,'repair');
 const runs=history.filter(e=>e.name==='sandbox').map(e=>JSON.parse(e.detail));
 const patches=history.filter(e=>e.name==='patch').map(e=>JSON.parse(e.detail));
 console.log('Docker checks',job.id,runs.map(r=>r.status),'patch count',patches.length);
 assert.equal(job.report.finding.label,'fixed','Repair was not verified');
 assert.equal(runs[0]?.status,'runtime_error');
 assert.equal(runs.at(-1)?.status,'passed');
 assert.equal(runs.at(-1).output.trim(),'5');
 assert.ok(patches.length>0,'No patch generated');
 assert.equal(runs.at(-1).attempt,patches.at(-1).attempt);
 assert.equal((await page.locator('#sourceView').textContent()),patches.at(-1).source);
 assert.ok(patches.some(edit=>/old_sum|sum_values/.test(edit.before)),'No edit to function name or call');
 assert.ok((await page.locator('#patchView').innerText()).includes(patches.at(-1).after.trim()));
 for(const id of ['copySource','downloadSource']){
  assert(await page.locator('#'+id).isVisible(),id+' hidden');
  assert(await page.locator('#'+id).isEnabled(),id+' disabled');
 }
 const [download]=await Promise.all([page.waitForEvent('download'),page.click('#downloadSource')]);
 assert.equal(download.suggestedFilename(),'main.py');
 assert.equal(fs.readFileSync(await download.path(),'utf8'),patches.at(-1).source);
}
async function retrieval(page){
 const title='数据库连接池耗尽';
 const body='排查长事务、连接泄漏和慢查询，监控活跃连接并设置合理超时。';
 const listUrl=A+'/api/notes?q='+encodeURIComponent(title);
 const previous=new Set((await get(listUrl)).map(n=>n.id));
 await page.click('#library');
 await page.click('#addNote');
 await page.fill('#noteName',title);
 await page.fill('#noteBody',body);
 const note=await post(page,'#saveNote',A+'/api/notes');
 assert.ok(note.id&&!previous.has(note.id)&&!note.builtin&&note.title===title&&note.body===body,'Not a new temporary note');
 try{
  await page.locator('#noteDialog').waitFor({state:'hidden'});
  await page.check('#hybrid');
  const query='connection pool timeout';
  const incoming=page.waitForResponse(r=>{
   const u=new URL(r.url());
   return u.pathname==='/api/retrieval'&&u.searchParams.get('q')===query;
  },{timeout:90000});
  const [response]=await Promise.all([incoming,page.fill('#lookup',query)]);
  assert(response.ok(),'Hybrid search returned '+response.status());
  const rows=await response.json();
  const match=rows.find(h=>h.note.id===note.id);
  assert.equal(match?.source,'hybrid','Cross-language search did not retrieve the new note via hybrid search');
  assert(Number.isFinite(match.cosine)&&Number.isFinite(match.score),'Missing vector scores');
  await page.locator('#notes .knowledge summary').filter({hasText:title}).locator('.rank').first().waitFor();
  console.log('Cross-language retrieval',query,'rank',rows.indexOf(match)+1,'cosine',match.cosine,'score',match.score);
 }finally{
  // The temporary item must match the ID returned by this POST, even if another
  // user already has a note with exactly the same title and content.
  const target=(await get(listUrl)).find(n=>n.id===note.id);
  assert.ok(target&&!target.builtin&&target.title===title&&target.body===body,'Temporary note changed; refusing deletion');
  const deleted=await fetch(A+'/api/notes/'+encodeURIComponent(note.id),{method:'DELETE',signal:AbortSignal.timeout(15000)});
  assert.equal(deleted.status,204);
  assert(!(await get(listUrl)).some(n=>n.id===note.id),'Temporary note still present');
  console.log('Removed temporary note',note.id);
 }
}
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try{
  fs.mkdirSync(reports,{recursive:true});
  const page=await open(browser,A);
  if(quick){
   await smoke(browser,page);
   assert.deepEqual(errors,[]);
   return;
  }
  const peer=await pilot(browser,page);
  await repair(peer);
  await retrieval(page);
  assert.deepEqual(errors,[]);
  console.log('Verified pilot, repair and hybrid retrieval');
 }catch(error){
  for(const [name,{id,node}] of Object.entries(jobs)){
   const j=await get(jobUrl(node,id)).catch(()=>null);
   console.error(name,'job',id,j?.status||'unavailable',j?.error||'');
  }
  if(errors.length)console.error('Browser errors',errors);
  throw error;
 }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
