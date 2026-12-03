const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const TYPES=new Set(['visit','note_open','read_25','read_50','read_75','read_100','focus','error_load','error_script','copy','transcript','search','page_library','page_workspace']);
const DAY_MS=86400000;
function headers(extra={}) {return {'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'same-origin',...extra};}
function response(value,status=200,extra={}) {return Response.json(value,{status,headers:headers(extra)});}
function safeText(value,max){return typeof value==='string'?value.replace(/[\u0000-\u001f\u007f]/g,'').slice(0,max):'';}
export function referrerHost(value){
 if(typeof value!=='string')return '';
 const host=value.trim().toLowerCase().replace(/\.$/,'').replace(/^www\./,'');
 if(!host||['liuhuayaxi.github.io','coursenote.dczxyy.uk'].includes(host)||host.length>80||/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host))return '';
 return /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/.test(host)?host:'';
}
function countryCode(request){
 const code=String(request.headers.get('CF-IPCountry')||'').toUpperCase();
 return /^[A-Z]{2}$/.test(code)&&code!=='XX'&&code!=='T1'?code:'';
}
export function validateBatch(body,now=Date.now()) {
 if(!body||!Array.isArray(body.events)||body.events.length<1||body.events.length>20)throw Error('batch');
 const events=body.events.map(e=>{
  if(!e||!UUID.test(e.id)||!TYPES.has(e.kind)||!Number.isFinite(e.at)||e.at>now+300000||e.at<now-6*DAY_MS)throw Error('event');
  const note=e.note||'';if(note!==''&&!/^[a-f0-9]{20}$/.test(note))throw Error('note');
  if((e.kind==='note_open'||e.kind.startsWith('read_'))&&!note)throw Error('note');
  const value=e.kind==='focus'?e.value:1;if(!Number.isInteger(value)||value<1||value>120000)throw Error('value');
  const identity=body.linkVisits===true&&UUID.test(e.visitor||'')&&UUID.test(e.session||'')?{visitor:e.visitor,session:e.session}:{};
  return {...identity,id:e.id,at:e.at,day:new Date(e.at+8*3600000).toISOString().slice(0,10),kind:e.kind,note,value};
 });
 // Missing/false option always disables environment persistence.
 const details=body.details===true&&body.environment&&typeof body.environment==='object';
 const environment=details?{browser:safeText(body.environment.browser,400),platform:safeText(body.environment.platform,100),language:safeText(body.environment.language,40),viewport:safeText(body.environment.viewport,30)}:null;
 return {events,environment,referrer:referrerHost(body.referrer)};
}
// Best-effort instance limit, not a global quota. No IP rate-limit identifier.
let windowStart=0,requestCount=0;
function overloaded(){const now=Date.now();if(now-windowStart>60000){windowStart=now;requestCount=0;}return ++requestCount>600;}
export async function collect(request,env) {
 const origin=request.headers.get('Origin');const allowed=String(env.ALLOWED_ORIGINS||env.ALLOWED_ORIGIN||'').split(',').map(x=>x.trim());if(!origin||!allowed.includes(origin))return response({error:'origin'},403);
 const cors={'Access-Control-Allow-Origin':origin,'Vary':'Origin'};
 if(request.method==='OPTIONS')return new Response(null,{status:204,headers:headers({...cors,'Access-Control-Allow-Methods':'POST, OPTIONS','Access-Control-Allow-Headers':'Content-Type','Access-Control-Max-Age':'86400'})});
 if(request.method!=='POST')return response({error:'method'},405,cors);
 if(overloaded())return response({error:'busy'},429,cors);
 if(Number(request.headers.get('Content-Length')||0)>16000)return response({error:'size'},413,cors);
 let batch;
 try {
  const reader=request.body?.getReader();if(!reader)throw Error('body');const chunks=[];let bytes=0;
  while(true){const {done,value}=await reader.read();if(done)break;bytes+=value.length;if(bytes>16000){await reader.cancel();return response({error:'size'},413,cors);}chunks.push(value);}
  const joined=new Uint8Array(bytes);let offset=0;for(const chunk of chunks){joined.set(chunk,offset);offset+=chunk.length;}
  batch=validateBatch(JSON.parse(new TextDecoder().decode(joined)));
 }catch{return response({error:'invalid'},400,cors);}
 const now=Date.now();
 const dayCutoff=new Date(now+8*3600000-30*DAY_MS).toISOString().slice(0,10);
 await env.DB.batch([env.DB.prepare('DELETE FROM diagnostics WHERE received_at<?').bind(now-30*DAY_MS),env.DB.prepare('DELETE FROM receipts WHERE received_at<?').bind(now-30*DAY_MS),env.DB.prepare('DELETE FROM daily WHERE day<?').bind(dayCutoff),env.DB.prepare('DELETE FROM traffic WHERE day<?').bind(dayCutoff)]);
 const country=batch.environment?countryCode(request):'';
 const writes=batch.events.map(e=>env.DB.prepare('INSERT OR IGNORE INTO receipts(id,received_at,day,kind,note,value,referrer,country) VALUES(?,?,?,?,?,?,?,?)').bind(
  e.id,now,e.day,e.kind,e.note,e.value,e.kind==='visit'?(batch.referrer||'direct'):'',e.kind==='visit'?country:''));
 // Event association requires the client to send its enabled preference.
 if(batch.environment){const d=batch.environment;writes.push(env.DB.prepare('INSERT INTO diagnostics(received_at,ip,browser,platform,language,viewport,country) VALUES(?,?,?,?,?,?,?)').bind(now,safeText(request.headers.get('CF-Connecting-IP'),64),d.browser,d.platform,d.language,d.viewport,country));}
 for(const e of batch.events){
  if(e.visitor){const d=batch.environment;writes.push(env.DB.prepare('INSERT OR IGNORE INTO visitor_events(id,visitor,session,received_at,at,kind,note,value,ip,browser,country,referrer) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)').bind(e.id,e.visitor,e.session,now,e.at,e.kind,e.note,e.value,d?safeText(request.headers.get('CF-Connecting-IP'),64):'',d?.browser||'',country,e.kind==='visit'?batch.referrer:''));}
 }
 await env.DB.batch(writes);return response({accepted:batch.events.map(e=>e.id)},200,cors);
}
