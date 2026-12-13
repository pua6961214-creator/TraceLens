// Fault injection on the dedicated local Compose stack. Use only when idle.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {setTimeout as delay} from 'node:timers/promises';
import {randomUUID} from 'node:crypto';
import {writeFileSync,mkdirSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
process.chdir(fileURLToPath(new URL('.',import.meta.url)));
if(!process.argv.includes('--inject'))throw Error('Pass --inject only on the idle demo stack');
const nodes=['app-a','app-b'];
const base=n=>'http://127.0.0.1:'+(n==='app-a'?8791:8792)+'/api/';
function dc(...args){
 const cli=['docker','compose','--env-file','cluster.env',...args];
 execFileSync('wsl.exe',['-d','TraceLensLab','-u','root','--exec',...cli],{windowsHide:true,stdio:['ignore','pipe','pipe'],timeout:25000});
}
async function json(n,route,opts={}){
 const r=await fetch(base(n)+route,{...opts,signal:AbortSignal.timeout(8000)});
 if(!r.ok)throw Error(n+' '+route+' '+r.status+' '+await r.text());
 return r.json();
}
async function until(fn,timeout=75000){
 const deadline=Date.now()+timeout;
 while(Date.now()<deadline){const value=await fn();if(value)return value;await delay(140)}
 throw Error('Timed out: '+fn.toString());
}
for(const n of nodes){
 const h=await json(n,'health');assert.equal(h.storage,'MySQL');assert.equal(h.redis,'UP');assert.equal(h.node,n);assert.equal(h.qwen,true);
}
const existing=await json('app-a','jobs');
assert.ok(!existing.some(j=>['QUEUED','RUNNING'].includes(j.status)),'Stack has active work');
const samples=await json('app-a','samples');
const post=(n,data,key,mode='rules')=>json(n,'jobs?mode='+mode,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':key},body:JSON.stringify(data)});
const key=randomUUID(),case1={...samples[0],title:'跨节点接管 · Parser / javac'};
const jobs=await Promise.all(Array.from({length:20},(_,i)=>post(nodes[i%2],case1,key,'agent')));
const id=jobs[0].id;
assert.equal(new Set(jobs.map(j=>j.id)).size,1);
const path='jobs/'+id;
const before=await until(async()=>{
 const h=await json('app-b',path+'/history');
 return h.some(e=>e.name==='read_log')&&h;
});
const owner=before.find(e=>e.name==='start').detail.split(' ')[0],other=nodes.find(n=>n!==owner);
assert.ok(nodes.includes(owner));console.log({owner,other,id});
let success;
try{
 dc('pause',owner);
 const job=await json(other,path);
 assert.equal(job.status,'RUNNING');
 success=await until(async()=>{const j=await json(other,path);return j.status==='SUCCEEDED'&&j});
 assert.equal(success.attempt,2);assert.equal(success.report.finding.label,'compile');
}finally{dc('unpause',owner)}
await delay(1400);
const trace=await json(other,path+'/history');
const starts=trace.filter(e=>e.name==='start').map(e=>e.detail.split(' ')[0]);
assert.deepEqual(starts,[owner,other]);
for(const name of ['read_log','done'])assert.equal(trace.filter(e=>e.name===name).length,1);
assert.deepEqual(await json(owner,path),success);
const same=await post(owner,case1,key,'agent');
assert.equal(same.id,id);
const conflict=await fetch(base(other)+'jobs?mode=agent',{method:'POST',headers:{'Idempotency-Key':key,'Content-Type':'application/json'},body:JSON.stringify(samples[7])});
assert.equal(conflict.status,409);
let degraded,backup;
try{
 dc('stop','redis');
 degraded=await until(async()=>{const r=await json(other,'health');return r.redis==='DEGRADED'&&r.redis});
 const j=await post(owner,{...samples[4],title:'Redis 中断 · MySQL 兜底'},randomUUID());
 backup=await until(async()=>{const result=await json(other,'jobs/'+j.id);return result.status==='SUCCEEDED'&&result});
 assert.equal(backup.report.finding.label,'test');
}finally{dc('start','redis')}
for(const n of nodes)await until(async()=>(await json(n,'health')).redis==='UP');
const report={requests:20,uniqueTaskIds:new Set(jobs.map(j=>j.id)).size,nodes:starts,attempts:success.attempt,
 report:success,conflictingRetry:conflict.status,redisDuringFault:degraded,mysqlFallback:backup.status,redisRecovery:'UP',trace};
mkdirSync('reports',{recursive:true});
writeFileSync('reports/cluster-proof.json',JSON.stringify(report,null,2));
console.log('PASS',starts,trace.map(e=>e.name),degraded,backup.status,'Redis restored');
