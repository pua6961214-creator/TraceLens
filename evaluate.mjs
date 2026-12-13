// Run the actual Qwen tool routing + validation flow on the 12 labelled cases; keep demo history separate.
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdtempSync,existsSync,readFileSync,writeFileSync,mkdirSync} from 'node:fs';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {setTimeout as delay} from 'node:timers/promises';
process.chdir(fileURLToPath(new URL('.',import.meta.url)));
const path=mkdtempSync(resolve('target','evaluation-'));
const java='C:/Program Files/Java/jdk-21/bin/java.exe';
const base='http://127.0.0.1:18790/api/';
if(await fetch(base+'health').catch(()=>null))throw Error('Test port occupied');
const child=spawn(existsSync(java)?java:'java',['-Xmx384m','-Dtracelens.data='+path,'-jar','target/tracelens.jar','--server.port=18790'],{windowsHide:true,stdio:'ignore'});
const json=async(url,opts)=>{let r=await fetch(base+url,opts);if(!r.ok)throw Error(url+' '+r.status);return r.json()};
const items=[];
try{
 mkdirSync('reports',{recursive:true});
 let online=false;
 for(let i=0;i<100;i++){try{online=(await json('health')).qwen;break}catch{await delay(200)}}
 if(!online)throw Error('Need local Qwen service on port 18788');
 const fixtures=await json('samples');
 for(const label of JSON.parse(readFileSync('src/main/resources/labels.json','utf8'))){
  const data=fixtures[parseInt(label.file,10)];
  const job=await json('jobs?mode=agent',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  let j=job;
  for(let i=0;i<500&&['QUEUED','RUNNING'].includes(j.status);i++){await delay(300);j=await json('jobs/'+job.id)}
  const events=await json('jobs/'+job.id+'/history');
  const f=j.report?.finding;
  const row={input:label.file,status:j.status,expected:label.label,actual:f?.label??null,labelMatch:f?.label===label.label,
     requiredCitations:label.required.every(x=>f?.evidence.includes(x)),guardUsed:events.some(e=>e.name==='guard'),
     ms:j.report?.millis,events:events.map(e=>e.name),report:j.report,error:j.error};
  items.push(row);
  const summary={total:items.length,complete:items.filter(x=>x.status==='SUCCEEDED').length,
   correctLabel:items.filter(x=>x.labelMatch).length,requiredCitations:items.filter(x=>x.requiredCitations).length,
   guardUsed:items.filter(x=>x.guardUsed).length};
  console.log(label.file,JSON.stringify(summary));
  writeFileSync('reports/evaluation.json',JSON.stringify({mode:'agent + deterministic guards',summary,items},null,2));
 }
}finally{
 if(child.exitCode===null&&child.signalCode===null){const done=once(child,'exit');child.kill();await done}
}
