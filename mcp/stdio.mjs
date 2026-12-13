// Minimal, local-only MCP stdio bridge. Requires Node 20+. Never reads files or accepts arbitrary URLs.
import {createInterface} from 'node:readline';
const port=Number(process.env.TL_PORT ?? '8887');
if(!Number.isInteger(port)||port<1||port>65535)throw Error('Invalid TL_PORT');
const root='http://127.0.0.1:'+port+'/api/jobs';
const str={type:'string'};
const schema=(properties,required)=>({type:'object',properties,required,additionalProperties:false});
const tools=[
 {name:'submit_ci',description:'Queue a local CI diagnosis for supplied plain text. Returns a job id.',
 inputSchema:schema({title:str,log:str,diff:str,tests:str,mode:{type:'string',enum:['rules','qwen','agent','duet','council','pilot']},delivery:str},['title','log'])},
 {name:'get_ci_report',description:'Read status and evidence for a previously submitted TraceLens job.',inputSchema:schema({id:str},['id'])},
 {name:'get_ci_trace',description:'Read diagnostic tool events. May contain original submitted material.',inputSchema:schema({id:str},['id'])}
];
const send=o=>process.stdout.write(JSON.stringify({jsonrpc:'2.0',...o})+'\n');
async function invoke({name,arguments:a={}}){
 const def=tools.find(t=>t.name===name);
 if(!def)throw Error('Unknown tool');
 const keys=Object.keys(def.inputSchema.properties);
 if(Object.keys(a).some(k=>!keys.includes(k)||typeof a[k]!=='string')||
    def.inputSchema.required.some(k=>!a[k]?.trim()))throw Error('Invalid arguments');
 let url=root,opts={signal:AbortSignal.timeout(6000)};
 if(name==='submit_ci'){
  const {delivery,mode='rules',...sample}=a;
  if(!['rules','qwen','agent','duet','council','pilot'].includes(mode))throw Error('Invalid mode');
  url+='?mode='+mode;
  opts.method='POST';opts.headers={'Content-Type':'application/json'};
  if(delivery)opts.headers['Idempotency-Key']=delivery;
  opts.body=JSON.stringify(sample);
 }else{
  if(!/^[a-f0-9-]{36}$/.test(a.id))throw Error('Invalid job ID');
  url+='/'+a.id+(name==='get_ci_trace'?'/history':'');
 }
 const r=await fetch(url,opts);
 if(!r.ok)throw Error('TraceLens HTTP '+r.status);
 return r.text();
}
for await(const line of createInterface({input:process.stdin,crlfDelay:Infinity})){
 let req;
 try{req=JSON.parse(line)}catch{send({id:null,error:{code:-32700,message:'Parse error'}});continue}
 if(!req||typeof req.method!=='string'||req.jsonrpc!=='2.0'){send({id:null,error:{code:-32600,message:'Invalid Request'}});continue}
 if(!('id' in req))continue;
 const {id,method,params}=req;
 if(method==='initialize'){
   const supported=['2025-06-18','2025-03-26','2024-11-05'];
   send({id,result:{protocolVersion:supported.includes(params?.protocolVersion)?params.protocolVersion:supported[0],capabilities:{tools:{}},serverInfo:{name:'tracelens',version:'1.0.0'}}});
 }else if(method==='ping')send({id,result:{}});
 else if(method==='tools/list')send({id,result:{tools}});
 else if(method==='tools/call'){
   try{send({id,result:{content:[{type:'text',text:await invoke(params)}]}})}
   catch(e){send({id,result:{isError:true,content:[{type:'text',text:e.message}]}})}
 }else send({id,error:{code:-32601,message:'Method not found'}});
}
