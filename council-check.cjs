'use strict';
// node council-check.cjs [http://127.0.0.1:8791] [http://127.0.0.1:8792]
// For a single disposable instance, supply only its URL or port.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {randomUUID}=require('node:crypto');
const {setTimeout:sleep}=require('node:timers/promises');

function origin(input){
 const u=new URL(/^\d+$/.test(input)?'http://127.0.0.1:'+input:input);
 assert(['127.0.0.1','localhost','[::1]'].includes(u.hostname),'Use a local test node');
 return u.origin;
}
const A=origin(process.argv[2]||process.env.TL_BASE||'8791');
const B=origin(process.argv[3]||process.env.TL_PEER||(process.argv[2]||process.env.TL_BASE?A:'8792'));
const marker='TL'+randomUUID().replaceAll('-','').slice(0,12);
const noteTitle='Parser · normalize 改名后出现 cannot find symbol · '+marker;
const noteBody='Parser.java 报 cannot find symbol，若方法 normalize(String) 已改为 clean(String)，应同步修改 normalize(title) 调用，再编译并运行解析器测试。 '+marker;
const reports=path.join(__dirname,'reports');
const errors=[];
const jobURL=(host,id)=>host+'/api/jobs/'+id;

async function get(url){
 const res=await fetch(url,{signal:AbortSignal.timeout(12000)});
 assert.ok(res.ok,'GET '+new URL(url).pathname+' returned '+res.status);
 return res.json();
}
async function submit(page,selector,url,timeout=90000){
 const response=page.waitForResponse(r=>r.url()===url&&r.request().method()==='POST',{timeout});
 const [r]=await Promise.all([response,page.click(selector)]);
 assert.ok(r.ok(),'POST '+new URL(url).pathname+' returned '+r.status());
 return r.json();
}
async function newPage(browser){
 const p=await browser.newPage({viewport:{width:1440,height:1040}});
 p.setDefaultTimeout(20000);
 p.on('pageerror',e=>{errors.push(e.message)});
 return p;
}
async function pauseAndResume(page,id){
 const url=jobURL(A,id);
 const deadline=Date.now()+120000;
 while(true){
  const h=await get(url+'/history');
  assert(!['failed','cancel','done'].includes(h.at(-1)?.name),'Task ended before pause');
  if(h.some(e=>e.name==='opinion'))break;
  assert(Date.now()<deadline,'Timed out waiting for first opinion');
  await sleep(100);
 }
 assert.equal((await get(url)).status,'RUNNING');
 // Pause only this test job, even if there were prior jobs in the sidebar.
 await submit(page,'#controls button:text-is("暂停")',url+'/pause');
 await page.locator('.step.pause').waitFor();
 assert.equal((await get(url)).status,'PAUSED');
 await submit(page,'#controls button:text-is("继续")',url+'/resume');
 await page.locator('.step.resume').waitFor();
 await page.locator('.step.done,.step.failed').first().waitFor({timeout:220000});
 const job=await get(url);
 assert.equal(job.status,'SUCCEEDED',job.error||'Diagnosis failed');
 console.log('Recovered job',id,'attempt',job.attempt);
}
function checkTrace(history,note){
 const at=name=>history.findIndex(e=>e.name===name);
 assert(at('opinion')>=0&&at('pause')>at('opinion')&&at('resume')>at('pause'));
 const opinions=history.filter(e=>e.name==='opinion').map(e=>JSON.parse(e.detail));
 assert.deepEqual(opinions.map(x=>[x.round,x.role]),[[1,'analyst'],[1,'reviewer'],[2,'analyst'],[2,'reviewer']]);
 assert.equal(new Set(opinions.map(x=>x.model)).size,2);
 assert.deepEqual(opinions.slice(0,2).map(x=>x.model),opinions.slice(2).map(x=>x.model));
 assert.notEqual(opinions[0].model,opinions[1].model);
 assert(history.some(e=>e.name==='opinion'&&e.seq>history[at('resume')].seq));
 assert(history.filter(e=>e.name==='strategy').length>=2);
 const recall=history.find(e=>e.name==='recall');
 assert(recall&&JSON.parse(recall.detail).some(n=>n.id===note.id&&n.title===noteTitle),'Test knowledge was not retrieved');
 assert(['agreed','insufficient','conflict'].includes(history.find(e=>e.name==='consensus')?.detail));
 assert.equal(history.at(-1).name,'done');
 console.log('Models',opinions.slice(0,2).map(x=>x.model),'consensus',history[at('consensus')].detail);
}
async function ask(page,host,id,question,number){
 await page.fill('#question',question);
 const reply=await submit(page,'#askSend',jobURL(host,id)+'/chat',120000);
 assert.equal(reply.number,number);
 assert.equal(reply.question,question);
 assert(reply.answer.trim().length>0);
 const bubble=page.locator('.answer').nth(number-1);
 await bubble.waitFor();
 assert.equal(await bubble.textContent(),reply.answer);
 console.log('Chat turn',number,'saved');
 return reply;
}
async function verifyJob(page,host,id){
 await page.goto(host+'/#'+id);
 await page.locator('.step.done').waitFor();
 assert((await page.locator('#run').textContent()).includes(id.slice(0,8).toUpperCase()));
 assert.equal(await page.locator('#board .rolecard').count(),4);
 assert((await page.locator('#hits').textContent()).includes(marker));
}
async function cleanUp(note){
 // Never delete a note by search rank. Recheck its random marker, contents and exact UUID.
 const match=(await get(A+'/api/notes?q='+marker)).find(n=>n.title===noteTitle&&n.body===noteBody&&!n.builtin);
 if(!match)return;
 if(note)assert.equal(match.id,note.id);
 const res=await fetch(A+'/api/notes/'+encodeURIComponent(match.id),{method:'DELETE',signal:AbortSignal.timeout(10000)});
 assert.equal(res.status,204);
 assert(!(await get(A+'/api/notes?q='+marker)).some(n=>n.id===match.id));
 console.log('Removed temporary note',marker);
}

(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 let note,submittedNote=false;
 try{
  const p=await newPage(browser);
  await p.goto(A);
  await p.locator('#sample option[value="1"]').waitFor({state:'attached'});
  await p.click('#library');
  await p.click('#addNote');
  await p.fill('#noteName',noteTitle);
  await p.fill('#noteBody',noteBody);
  submittedNote=true;
  note=await submit(p,'#saveNote',A+'/api/notes');
  assert.equal(note.title,noteTitle);
  await p.locator('#noteDialog').waitFor({state:'hidden'});
  await p.fill('#lookup',marker);
  await p.locator('#notes summary').filter({hasText:marker}).first().waitFor();
  await p.click('#libraryClose');
  await p.click('#new');
  await p.selectOption('#mode','council');
  await p.selectOption('#sample','1');
  assert.match(await p.inputValue('#name'),/解析器方法改名/);
  assert.match(await p.inputValue('#log'),/normalize/);
  await p.fill('#name','双模型复核 · 解析器方法改名');
  const task=await submit(p,'#send',A+'/api/jobs?mode=council');
  const id=task.id;
  assert.match(id,/^[a-f0-9-]{36}$/i);
  console.log('Job',id);
  await p.waitForURL(A+'/#'+id);
  await p.locator('#run').filter({hasText:id.slice(0,8).toUpperCase()}).waitFor();
  await pauseAndResume(p,id);

  const other=await newPage(browser);
  await verifyJob(other,B,id);
  const history=await get(jobURL(B,id)+'/history');
  checkTrace(history,note);
  const one=await ask(other,B,id,'无法解析的方法叫什么？请简短回答。',1);
  await p.reload();
  await p.locator('.answer').first().waitFor();
  assert.equal(await p.locator('.answer').first().textContent(),one.answer);
  const two=await ask(p,A,id,'怎么验证刚才提到的问题修复了？',2);
  await other.reload();
  await other.locator('.answer').nth(1).waitFor();
  assert.deepEqual(await other.locator('.answer').allTextContents(),[one.answer,two.answer]);
  const chat=await get(jobURL(B,id)+'/chat');
  assert.deepEqual(chat.map(t=>t.question),[one.question,two.question]);
  const recall=JSON.parse(history.find(e=>e.name==='recall').detail);
  // Don't export a screenshot or a model transcript based on other user-authored knowledge.
  const privateNotes=recall.filter(n=>n.id!==note.id&&!n.id.startsWith('builtin-'));
  assert(!privateNotes.length,'Another personal note matched. Use an isolated test database for exporting.');
  fs.mkdirSync(reports,{recursive:true});
  await other.evaluate(()=>window.scrollTo(0,0));
  await other.screenshot({path:path.join(reports,'council-live.png'),fullPage:true,mask:[other.locator('#jobs')],maskColor:'#122334'});
  await other.setViewportSize({width:390,height:844});
  assert(await other.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),'Mobile horizontal overflow');
  assert.deepEqual(errors,[]);
  const job=await get(jobURL(B,id));
  fs.writeFileSync(path.join(reports,'council-live.json'),JSON.stringify({id,job,history,chat},null,2)+'\n');
  console.log('Verified',A+'/#'+id,'→',B+'/#'+id);
 }finally{
  try{if(submittedNote)await cleanUp(note)}finally{await browser.close()}
 }
})().catch(e=>{console.error(e);process.exitCode=1});
