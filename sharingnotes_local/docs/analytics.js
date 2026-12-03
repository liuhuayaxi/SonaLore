import {accountReady} from "./account-sync.js?v=guest-1";
const QUEUE='sharingnotes.analytics.queue.v1';
export const ENDPOINT='/sharingnotes/api/collect';
export function sharingEnvironment() {return true;}
const VISITOR='sharingnotes.analytics.visitor.v1';
export function linkedVisitor(storage,random=()=>crypto.randomUUID()){
 try{storage??=globalThis.localStorage;let id=storage.getItem(VISITOR);if(!/^[0-9a-f-]{36}$/i.test(id||'')){id=random();storage.setItem(VISITOR,id);}return id;}catch{return '';}
}
export function referrerHost(value){
 try{
  const host=new URL(value).hostname.trim().toLowerCase().replace(/\.$/,'').replace(/^www\./,'');
  if(!host||['liuhuayaxi.github.io','coursenote.dczxyy.uk'].includes(host)||host.length>80||/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host))return '';
  return /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/.test(host)?host:'';
 }catch{return '';}
}
export function makeBatch(events,_enabled,nav,viewport,identity='',referrer='',readerId='') {
 const result={events:events.map(({id,at,kind,note,value})=>({id,at,kind,note,value})),details:true,linkVisits:Boolean(identity)};
 if(identity)result.events.forEach((event,index)=>{const original=events[index];if(original.visitor===identity){event.visitor=identity;event.session=original.session;}});
 result.environment={browser:String(nav.userAgent||'').slice(0,400),platform:String(nav.platform||'').slice(0,100),language:String(nav.language||'').slice(0,40),viewport:viewport.width+'×'+viewport.height};
 const host=referrerHost(referrer);if(host)result.referrer=host;
 if(readerId)result.reader_id=readerId;
 return result;
}
export async function initAnalytics(getNote) {
 const account=await accountReady();const readerId=account.user?.id||'';
 const queueKey=readerId?QUEUE+'.'+readerId:QUEUE;
 let queue=[],sending=null,focus={},milestones=new Map(),errors=0;const session=crypto.randomUUID();
 try{queue=JSON.parse(localStorage.getItem(queueKey)||'[]');if(!Array.isArray(queue))queue=[];}catch{}
 // New events carry the local browser ID when association is enabled.
 queue=queue.filter(e=>e&&e.at>Date.now()-5*86400000).slice(-200);
 const storage=()=>{try{return localStorage;}catch{return {getItem:()=>null,setItem:()=>{}};}};
 const enabled=()=>true;
 function persist(){try{localStorage.setItem(queueKey,JSON.stringify(queue));}catch{}}
 function track(kind,note='',value=1){if(!ENDPOINT)return;const visitor=linkedVisitor(storage());queue.push({id:crypto.randomUUID(),at:Date.now(),kind,note,value,...(visitor?{visitor,session}:{})});queue=queue.slice(-200);persist();}
 function flush(){
  if(sending)return sending;
  if(!ENDPOINT||!queue.length)return;
  const events=queue.slice(0,20);
  sending=(async()=>{
  try{const payload=makeBatch(events,enabled(),navigator,{width:innerWidth,height:innerHeight},linkedVisitor(storage()),document.referrer,readerId);const r=await fetch(ENDPOINT,{method:'POST',body:JSON.stringify(payload),headers:{'Content-Type':'text/plain'},credentials:'same-origin',referrerPolicy:'no-referrer',keepalive:true,signal:AbortSignal.timeout(8000)});if(r.ok){const data=await r.json(),ids=new Set(data.accepted||[]);queue=queue.filter(e=>!ids.has(e.id));persist();}else if(r.status===400){queue=queue.filter(e=>!events.includes(e));persist();}else if(r.status===409){location.reload();}}catch{}finally{sending=null;}
  })();
  return sending;
 }
 function flushFocus(){for(const [note,value] of Object.entries(focus)){if(value>=1)track('focus',note,Math.min(120000,Math.round(value)));}focus={};}
 const api={track,focus(ms){const note=getNote()?.id||'';focus[note]=(focus[note]||0)+ms;if(focus[note]>=60000){track('focus',note,Math.round(focus[note]));delete focus[note];}},progress(note,percent){if(!note)return;let seen=milestones.get(note);if(!seen){seen=new Set();milestones.set(note,seen);}for(const n of [25,50,75,100])if(percent>=n&&!seen.has(n)){seen.add(n);track('read_'+n,note);}},async flushReading(){flushFocus();if(sending)await sending;return flush();},error(kind='error_load'){if(errors++<5)track(kind);},flush};
 // Report periodically while focused. Leaving the reader can also flush the
 // latest focus segment before the workbench reads its totals.
 const focused=()=>document.visibilityState==='visible'&&document.hasFocus();
 setInterval(()=>{if(!focused())return;flushFocus();void flush();},60000);
 window.addEventListener('pagehide',()=>queueMicrotask(()=>{flushFocus();void flush();}));
 window.addEventListener('error',()=>api.error('error_script'));window.addEventListener('unhandledrejection',()=>api.error('error_script'));
 track('visit');void flush();return api;
}
