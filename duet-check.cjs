const {chromium}=require('playwright-core'),assert=require('node:assert/strict'),fs=require('fs');
(async()=>{
const browser=await chromium.launch({channel:'chrome',headless:true});
try{
const p=await browser.newPage({viewport:{width:1440,height:1000}});
p.on('pageerror',e=>{console.error(e.message);process.exitCode=1});
const base='http://127.0.0.1:8791/';
await p.goto(base);
await p.locator('#new').waitFor({timeout:10000});
await p.click('#new');
await p.selectOption('#mode','duet');
const fixture=JSON.parse(fs.readFileSync('reports/duet-final.json')).cases[4].input;
await p.fill('#name','双角色诊断 · 方法改名后的编译失败');
for (const k of ['log','diff','tests'])await p.fill('#'+k,fixture[k]);
const submitted=p.waitForResponse(r=>r.url().includes('jobs?mode=duet')&&r.request().method()==='POST');
await p.click('#send');
const id=(await (await submitted).json()).id;console.log('id',id);
await p.waitForURL('**/#'+id);
await p.locator('.step.read_log').waitFor({timeout:15000});
const start=Date.now();
while(!(await (await fetch(base+'api/jobs/'+id+'/history')).json()).some(e=>e.name==='analyst')){
 assert.ok(Date.now()-start<55000);await new Promise(r=>setTimeout(r,125));
}
{
 await p.getByText('暂停',{exact:true}).click();
 await p.locator('.step.pause').waitFor({timeout:6000});
 await p.getByText('继续',{exact:true}).click();
}
await p.locator('.step.done').waitFor({timeout:95000});
await p.goto('http://127.0.0.1:8792/#'+id);
await p.locator('.step.done').waitFor({timeout:10000});
await p.locator('.rolecard').first().waitFor({timeout:5000});
assert.equal(await p.locator('.step.analyst').count(),1);
assert.ok(await p.locator('.step.reviewer').count()>=1);
console.log(await p.locator('#board').innerText());
const res=await fetch(base+'api/jobs/'+id+'/history');const hist=await res.json();
console.log(hist.map(e=>e.name));fs.writeFileSync('reports/duet-replay.json',JSON.stringify({id,history:hist},null,2));
assert.ok(hist.some(x=>x.name==='pause') && hist.some(x=>x.name==='resume'));
assert.ok(hist.findIndex(x=>x.name==='analyst')<hist.findIndex(x=>x.name==='pause'));
await p.screenshot({path:'reports/duet-replay.png',fullPage:true});
await p.setViewportSize({width:390,height:844});
assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
