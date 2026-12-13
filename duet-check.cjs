'use strict';
// node duet-check.cjs [8887] [peer-port]
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {setTimeout:sleep}=require('node:timers/promises');

function origin(input){
 const u=new URL(/^\d+$/.test(input)?'http://127.0.0.1:'+input:input);
 assert(['127.0.0.1','localhost','[::1]'].includes(u.hostname),'Use a local test node');
 return u.origin;
}
const A=origin(process.argv[2]||'8887'),B=origin(process.argv[3]||A);
const reports=path.join(__dirname,'reports');
const errors=[];

async function history(host,id){
 const response=await fetch(host+'/api/jobs/'+id+'/history',{signal:AbortSignal.timeout(12000)});
 assert.equal(response.status,200);
 return response.json();
}
async function open(browser,url){
 const page=await browser.newPage({viewport:{width:1440,height:1000}});
 page.on('pageerror',error=>errors.push(error.message));
 await page.goto(url);
 await page.locator('#sample option[value="0"]').waitFor({state:'attached'});
 return page;
}

(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try{
  const p=await open(browser,A);
  await p.click('#new');
  await p.selectOption('#mode','duet');
  await p.selectOption('#sample','0');
  assert.match(await p.inputValue('#log'),/NameError: name 'normalize'/);
  await p.fill('#name','双角色诊断 · Python 函数改名');
  const [response]=await Promise.all([
   p.waitForResponse(r=>r.url()===A+'/api/jobs?mode=duet'&&r.request().method()==='POST'),
   p.click('#send')
  ]);
  assert(response.ok(),'Submit failed: '+response.status());
  const {id}=await response.json();
  assert.match(id,/^[a-f0-9-]{36}$/i);
  console.log('Duet job',id);
  await p.waitForURL(A+'/#'+id);
  await p.locator('.step.read_log').waitFor({timeout:15000});
  const deadline=Date.now()+120000;
  while(true){
   const h=await history(A,id);
   assert(!['failed','cancel','done'].includes(h.at(-1)?.name),'Task ended before pause');
   if(h.some(e=>e.name==='analyst'))break;
   assert(Date.now()<deadline,'Timed out waiting for analyst');
   await sleep(125);
  }
  await p.locator('#controls').getByText('暂停',{exact:true}).click();
  await p.locator('.step.pause').waitFor();
  await p.locator('#controls').getByText('继续',{exact:true}).click();
  await p.locator('.step.done').waitFor({timeout:200000});

  // Always replay in a fresh context, even if both URLs point to one process.
  const peer=await open(browser,B+'/#'+id);
  await peer.locator('.step.done').waitFor();
  await peer.locator('.rolecard').first().waitFor();
  assert.equal(await peer.locator('.step.analyst').count(),1);
  assert.ok(await peer.locator('.step.reviewer').count()>=1);
  const hist=await history(B,id);
  const at=name=>hist.findIndex(e=>e.name===name);
  assert(at('analyst')>=0&&at('pause')>at('analyst')&&at('resume')>at('pause'));
  assert.equal(hist.at(-1).name,'done');
  fs.mkdirSync(reports,{recursive:true});
  await peer.screenshot({path:path.join(reports,'duet-replay.png'),fullPage:true,
                         style:'#jobs, #count { opacity: 0 !important; }'});
  await peer.setViewportSize({width:390,height:844});
  assert(await peer.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),'Mobile horizontal overflow');
  assert.deepEqual(errors,[]);
  console.log('Verified pause, resume and replay',B+'/#'+id);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
