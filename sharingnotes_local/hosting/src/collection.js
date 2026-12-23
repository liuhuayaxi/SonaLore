import {isTestReader} from './auth.js';
import {takeSlot,clientAddress} from './rate-limit.js';

// Batches per 10 minutes. Anonymous readers share their address, so a class
// behind one school NAT still fits; one browser or script cannot flood D1.
const COLLECT_WINDOW=10*60000,COLLECT_PER_READER=300,COLLECT_PER_ADDRESS=1500;

const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

// Browsers driven by scripts, and crawlers that run page scripts. Only names that
// identify themselves count: a bare "bot" would also match phones such as CUBOT.
const AUTOMATED=/headless|phantomjs|puppeteer|playwright|selenium|lighthouse|googlebot|google-inspectiontool|bingbot|baiduspider|yandexbot|applebot|bytespider|petalbot|gptbot|claudebot/i;
export const isAutomatedBrowser=value=>typeof value==='string'&&AUTOMATED.test(value);

// `user` is null for an anonymous reader: their events keep the browser's
// tracking ID (visitor) and this page load's session, and are attributed to an
// account later, when that browser signs in (see linkVisitor in auth.js).
export async function collectForReader(request,env,user,origin){
 if(!['POST','OPTIONS'].includes(request.method))return new Response('Method not allowed',{status:405});
 if(request.headers.get('Origin')!==origin)return new Response('Invalid origin',{status:403});
 // Discarded batches are acknowledged, so the browser empties its queue, but
 // nothing is stored.
 let discard=Boolean(user)&&isTestReader(user)||isAutomatedBrowser(request.headers.get('User-Agent'));
 if(!discard&&!env.ANALYTICS)return new Response('Statistics temporarily unavailable',{status:503});
 const headers=new Headers(request.headers);headers.delete('Cookie');headers.delete('Authorization');headers.delete('Content-Length');headers.delete('X-SN-Collect-Key');
 if(env.PUBLISH_SECRET)headers.set('X-SN-Collect-Key',env.PUBLISH_SECRET);
 if(request.cf?.country)headers.set('CF-IPCountry',request.cf.country);
 let body;
 if(request.method==='POST'&&!discard){
  let slot={};
  try{slot=await takeSlot(env,user?'collect:reader:'+user.id:'collect:ip:'+clientAddress(request),user?COLLECT_PER_READER:COLLECT_PER_ADDRESS,COLLECT_WINDOW);}
  catch{/* Statistics stay available if the counter cannot be read. */}
  if(slot.limited)return Response.json({error:'limited'},{status:429,headers:{'Retry-After':String(slot.retryAfter)}});
 }
 if(request.method==='POST'){
  if(Number(request.headers.get('Content-Length')||0)>16000)return new Response('Request too large',{status:413});
  try{
   const reader=request.body?.getReader();if(!reader)throw Error();const chunks=[];let size=0;
   while(true){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>16000){await reader.cancel();return new Response('Request too large',{status:413});}chunks.push(value);}
   const bytes=new Uint8Array(size);let at=0;for(const chunk of chunks){bytes.set(chunk,at);at+=chunk.length;}body=JSON.parse(new TextDecoder().decode(bytes));
  }catch{return Response.json({error:'invalid'},{status:400});}
  if(!body||typeof body!=='object'||Array.isArray(body)||!Array.isArray(body.events)||body.events.length<1||body.events.length>20||body.events.some(e=>!e||typeof e!=='object'||Array.isArray(e)))return Response.json({error:'invalid'},{status:400});
  if(body.reader_id&&body.reader_id!==user?.id)return Response.json({error:'account_changed'},{status:409});
  discard||=isAutomatedBrowser(body.environment?.browser);
  if(discard)return Response.json({accepted:body.events.map(e=>e.id)});
  // Bind only a batch created for the current authenticated reader. Older
  // anonymous batches remain anonymous rather than being assigned by guesswork.
  let named=false;
  if(!user&&body.linkVisits===true){
   body.events=body.events.map(e=>UUID.test(e?.visitor||'')&&UUID.test(e?.session||'')?e:(({visitor,session,...rest})=>rest)(e));
   // An account's statistics identity is never handed to a browser; one sent
   // anonymously is forged and must not reach that reader's study report.
   const ids=[...new Set(body.events.map(e=>e.visitor).filter(Boolean))];
   if(ids.length&&await env.DB.prepare(`SELECT 1 AS hit FROM reader_users WHERE stats_visitor COLLATE NOCASE IN (${ids.map(()=>'?').join(',')}) LIMIT 1`).bind(...ids).first())
    return Response.json({error:'invalid'},{status:400});
   named=body.events.some(e=>e.visitor);
  }else if(user&&body.linkVisits===true&&body.reader_id===user.id&&Array.isArray(body.events)&&body.events.some(e=>UUID.test(e?.visitor||'')&&UUID.test(e?.session||''))){
   const row=await env.DB.prepare('UPDATE reader_users SET stats_visitor=COALESCE(stats_visitor,?) WHERE id=? RETURNING stats_visitor').bind(crypto.randomUUID(),user.id).first();
   if(!row?.stats_visitor)return Response.json({error:'identity_unavailable'},{status:503});
   for(const event of body.events)if(UUID.test(event?.visitor||'')&&UUID.test(event?.session||''))event.visitor=row.stats_visitor;
   named=true;
  }
  if(!named){body.linkVisits=false;for(const event of body.events||[]){delete event.visitor;delete event.session;}}
  delete body.reader_id;
 }
 if(discard)return new Response(null,{status:204});
 return env.ANALYTICS.fetch(new Request('https://analytics.internal/collect',{method:request.method,headers,body:body?JSON.stringify(body):undefined}));
}
