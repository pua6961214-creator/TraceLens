// Node 20+ with a packaged JAR. Uses an isolated SQLite directory and a loopback-only test port.
import {spawn,spawnSync} from 'node:child_process';
import {once} from 'node:events';
import {mkdtempSync,existsSync} from 'node:fs';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {setTimeout as delay} from 'node:timers/promises';
import assert from 'node:assert/strict';
process.chdir(fileURLToPath(new URL('.',import.meta.url)));
const path=mkdtempSync(resolve('target','integration-'));
const java='C:/Program Files/Java/jdk-21/bin/java.exe';
const base='http://127.0.0.1:18789/api/';
const json=async(url,opts)=>{const r=await fetch(base+url,opts);assert.ok(r.ok,url+' '+r.status);return r.json()};
async function until(fn){for(let n=0;n<200;n++){let v=await fn();if(v)return v;await delay(120)}throw Error('timed out')}
let child;
async function start(){
 child=spawn(existsSync(java)?java:'java',['-Xmx384m','-Dtracelens.data='+path,'-jar','target/tracelens.jar','--server.port=18789'],{windowsHide:true,stdio:'ignore'});
 await until(async()=>{assert.equal(child.exitCode,null);try{return (await json('health')).status==='UP'}catch{return false}});
}
async function halt(){
 if(child&&child.exitCode===null&&child.signalCode===null){
   const closed=once(child,'exit');child.kill();await closed;
 }
}
try{
 const existing=await fetch(base+'health').catch(()=>null);
 assert.ok(!existing,'test port already in use');
 await start();
 const sample=(await json('samples'))[0];
 const opts={method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':'parallel-1'},body:JSON.stringify(sample)};
 const jobs=await Promise.all(Array.from({length:20},()=>json('jobs?mode=qwen',opts)));
 assert.equal(new Set(jobs.map(j=>j.id)).size,1);
 const url='jobs/'+jobs[0].id;
 const seen=await until(async()=>{const events=await json(url+'/history');return events.find(e=>e.name==='review')});
 assert.equal((await json(url)).status,'RUNNING');
 await halt();
 await start();
 const done=await until(async()=>{const j=await json(url);return j.status==='SUCCEEDED'&&j});
 assert.equal(done.attempt,2);assert.equal(done.report.finding.label,'compile');
 const history=await json(url+'/history');
 for(const action of ['read_log','read_diff','done'])assert.equal(history.filter(e=>e.name===action).length,1);
 const sse=await (await fetch(base+url+'/events',{headers:{'Last-Event-ID':String(seen.seq)},signal:AbortSignal.timeout(8000)})).text();
 const ids=sse.split(/\r?\n/).filter(l=>l.startsWith('id:')).map(s=>Number(s.slice(3)));
 assert.deepEqual(ids,history.filter(e=>e.seq>seen.seq).map(e=>e.seq));
 assert.equal((await fetch(base+'jobs?mode=qwen',{...opts,body:JSON.stringify({...sample,title:'different'})})).status,409);
 console.log(JSON.stringify({requests:20,jobs:(await json('jobs')).length,attempts:done.attempt,tools:history.map(e=>e.name),SSEReplay:ids,status:done.status}));
}finally{await halt()}
const msgs=[
 {method:'initialize',params:{protocolVersion:'2025-06-18',capabilities:{},clientInfo:{name:'probe',version:'1'}}},
 {method:'tools/list'},
 {method:'tools/call',params:{name:'get_ci_report',arguments:{id:(await (await fetch('http://127.0.0.1:8787/api/jobs')).json())[0].id}}}
].map((msg,i)=>JSON.stringify({...msg,id:i+1,jsonrpc:'2.0'}));
const mcp=spawnSync(process.execPath,['mcp/stdio.mjs'],{input:msgs.join('\n')+'\n',encoding:'utf8',windowsHide:true,timeout:12000});
const replies=mcp.stdout.trim().split('\n').map(s=>JSON.parse(s));
assert.equal(replies[1].result.tools.length,3);
assert.ok(JSON.parse(replies[2].result.content[0].text).id);
console.log('PASS MCP initialize, tools/list, get_ci_report');
