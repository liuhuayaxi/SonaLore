// Serves the published /data/* views from D1 (metadata) and R2 (content-addressed
// blobs) when NOTES_SOURCE is "d1"; otherwise from the Static Assets snapshot.
// URLs and JSON shapes match the snapshot that scripts/build_site.py produces.
import {decodeTranscript,encodeTranscript} from '../../docs/cipher.js';
import {SQL} from './published-schema.js';
import {blobKey} from './publish-keys.js';
import {archivePath,ARCHIVE_SOURCE,PUBLISHED_SOURCE} from './published-archive.js';
import {fold} from './search-text.js';

const SHA=/^[a-f0-9]{64}$/;
const JSON_TYPE='application/json; charset=utf-8';
const DERIVED='derived/v1/';
const SEARCH_BUILD_BATCH=6;
const FOLDED_SOURCES_CACHE=new WeakMap();
const KEYS={note:s=>blobKey('note',s),image:s=>blobKey('image',s),page:s=>blobKey('page',s),manifest:s=>blobKey('manifest',s)};

export const fromD1=env=>env.NOTES_SOURCE==='d1';

const headers=(type,etag,extra={})=>new Headers({'Content-Type':type,'Cache-Control':'private, max-age=0, must-revalidate','X-Content-Type-Options':'nosniff',...(etag?{ETag:etag}:{}),...extra});
const notFound=()=>new Response('Not found',{status:404,headers:headers('text/plain; charset=utf-8')});
function conditional(request,etag,type,extra){
 const tags=request?.headers.get('If-None-Match');
 if(tags&&tags.split(',').some(t=>t.trim()==='*'||t.trim().replace(/^W\//,'')===etag))return new Response(null,{status:304,headers:headers(type,etag,extra)});
 return null;
}
function jsonResponse(request,value,etag){
 const hit=conditional(request,etag,JSON_TYPE);if(hit)return hit;
 const body=typeof value==='string'?value:JSON.stringify(value);
 return new Response(request?.method==='HEAD'?null:body,{headers:headers(JSON_TYPE,etag)});
}
async function blobResponse(request,env,key,type,etag,extra={}){
 const hit=conditional(request,etag,type,extra);if(hit)return hit;
 if(request?.method==='HEAD'){const meta=await env.MEDIA.head(key);return meta?new Response(null,{headers:headers(type,etag,{...extra,'Content-Length':String(meta.size)})}):notFound();}
 const object=await env.MEDIA.get(key);
 return object?new Response(object.body,{headers:headers(type,etag,extra)}):notFound();
}
const parse=(text,fallback)=>{try{return text?JSON.parse(text):fallback;}catch{return fallback;}};

export class PublishedStore{
 constructor(env){this.env=env;this.db=env.DB;}
 async state(){return this.memoState||=await this.db.prepare(SQL.state).first()||{published_at:'',generation:''};}
 async catalog(){
  const [state,{results:courses},{results:notes},{results:materialCourses}]=await Promise.all([this.state(),this.db.prepare(SQL.courses).all(),this.db.prepare(SQL.catalogNotes).all(),this.db.prepare(SQL.materialCourses).all()]);
  const entries=notes.map(catalogEntry);
  // Like the static snapshot: courses with notes, then courses that only have materials.
  const used=new Set([...entries.map(n=>n.course),...materialCourses.map(c=>c.course)]);
  const ordered=[...new Set([...courses.map(c=>c.name),...entries.map(n=>n.course),...materialCourses.map(c=>c.course)])].filter(c=>used.has(c));
  return {version:1,publishedAt:shanghaiTime(state.published_at),courses:ordered,notes:entries,textOnly:false,includesImages:true,authentication:'njupt'};
 }
 async manifest(){
  const state=await this.state();const key=DERIVED+'publish-manifest-'+encodeURIComponent(String(state.generation))+'.json';
  const cached=state.generation&&await this.env.MEDIA.get(key);if(cached)return cached.text();
  const [{results:notes},{results:blobs},{results:rows}]=await Promise.all([this.db.prepare(SQL.manifestNotes).all(),this.db.prepare(SQL.manifestImages).all(),this.db.prepare(SQL.catalogNotes).all()]);
  // Image dimensions are only kept in the note JSON, as in the snapshot's image list.
  const sizes=new Map();
  for(const row of rows){
   if(!SHA.test(row.note_sha256||''))continue;
   for(const i of parse(await this.noteJson(row).catch(()=>null),{})?.images||[])if(i?.sha256&&!sizes.has(i.sha256))sizes.set(i.sha256,{width:i.width,height:i.height});
  }
  const body=JSON.stringify({publishedAt:shanghaiTime(state.published_at),notes:notes.map(n=>({id:n.id,file:n.file,sha256:n.sha256,bytes:n.bytes})),
   images:blobs.map(i=>({file:'images/'+i.sha256+'.png',sha256:i.sha256,bytes:i.bytes,...sizes.get(i.sha256)})),sourceCount:rows.reduce((a,n)=>a+(n.source_count||0),0)});
  if(state.generation)await this.env.MEDIA.put(key,body,{httpMetadata:{contentType:JSON_TYPE}});
  return body;
 }
 async noteRow(id,prefix){
  const row=await this.db.prepare(SQL.noteById).bind(id).first();
  return row&&SHA.test(row.note_sha256)&&(!prefix||row.version.slice(0,12)===prefix)?row:null;
 }
 async noteJson(row){const object=await this.env.MEDIA.get(KEYS.note(row.note_sha256));if(!object)throw Error('笔记内容缺失');return object.text();}
 async resources(){
  const [{results:pdfs},{results:links}]=await Promise.all([this.db.prepare(SQL.materials).all(),this.db.prepare(SQL.noteMaterials).all()]);
  const noteMaterials={};
  for(const l of links){const list=noteMaterials[l.note_id]||=[];if(l.material_id)list.push(l.material_id);}
  return {version:2,pdfs:pdfs.map(materialEntry),noteMaterials};
 }
 async pageLinks(){
  const [{results},{results:materials}]=await Promise.all([this.db.prepare(SQL.pageLinks).all(),this.db.prepare(SQL.materialHashes).all()]);
  const current=new Map(materials.map(m=>[m.id,m.pdf_sha256]));const notes={};
  for(const row of results){const value=parse(row.payload_json,null);if(value)notes[row.note_id]=currentTargets(value,current);}
  return {version:1,enabled:true,notes};
 }
 // Search indexes are derived from the note blobs, cached in R2 per publish generation.
 async searchIndex(request,kind){
  const state=await this.state(),{generation}=state,etag=generationTag(state,'search-'+kind);
  const hit=conditional(request,etag,JSON_TYPE);if(hit)return hit;
  const key=DERIVED+'search-'+kind+'-'+encodeURIComponent(String(generation))+'.json';
  const cached=request?.method==='HEAD'?await this.env.MEDIA.head(key):await this.env.MEDIA.get(key);
  if(cached)return new Response(cached.body??null,{headers:headers(JSON_TYPE,etag)});
  const {results}=await this.db.prepare(SQL.catalogNotes).all();const out=[];
  for(let i=0;i<results.length;i+=SEARCH_BUILD_BATCH){
   const batch=await Promise.all(results.slice(i,i+SEARCH_BUILD_BATCH).map(async row=>{
    if(!SHA.test(row.note_sha256||''))return [];
    const note=parse(await this.noteJson(row),null);if(!note)return [];
    const chunks=[];
    if(kind!=='sources')for(const chunk of searchChunks(note.markdown||''))chunks.push({note:note.id,kind:'note',...chunk});
    if(kind!=='notes')for(const chunk of await sourceChunks(note))chunks.push(chunk);
    return chunks;
   }));
   for(const chunks of batch)for(const chunk of chunks)out.push(chunk);
  }
  const body=JSON.stringify(out);
  if(generation)await this.env.MEDIA.put(key,body,{httpMetadata:{contentType:JSON_TYPE}});
  return jsonResponse(request,body,etag);
 }
 async imageVisible(sha){return !!await this.db.prepare(SQL.image).bind(sha).first();}
 async pageSet(pdf){return this.db.prepare(SQL.pageSet).bind(pdf).first();}
 async pageFile(pdf,page){return this.db.prepare(SQL.pageFile).bind(pdf,page).first();}
}

const catalogEntry=r=>({id:r.id,course:r.course,title:r.title,chapter:r.chapter,chapters:parse(r.chapters_json,[]),date:r.date,abstract:r.abstract,version:r.version,wordCount:r.word_count,imageCount:r.image_count,file:r.file,sourceCount:r.source_count,lessonAt:r.lesson_at});
function materialEntry(r){
 const pdf={id:r.id,course:r.course,title:r.title,kind:r.kind,pages:r.pages,updatedAt:r.updated_at,sha256:r.pdf_sha256,bytes:r.bytes,...parse(r.extra_json,{}),url:r.pending?'':'/media/pdf-'+r.pdf_sha256+'.pdf'};
 if(r.source_pages)pdf.source_pages=r.source_pages;
 if(r.pending)pdf.pending=true;
 pdf.pageImages=!!r.has_pages;
 return pdf;
}
// A shared material can be replaced before every note using it is republished:
// drop page targets that still point at the material's previous PDF.
function currentTargets(entry,current){
 if(!Array.isArray(entry.sections))return entry;
 const sections=entry.sections.map(s=>({...s,targets:(s.targets||[]).filter(t=>current.get(t.pdf)===t.sha256)})).filter(s=>s.targets.length);
 return {...entry,sections};
}
// Snapshot timestamps are Asia/Shanghai ISO seconds; the publish API stores UTC ISO.
function shanghaiTime(value){
 const t=Date.parse(value||'');
 return Number.isNaN(t)?value:new Date(t+8*3600e3).toISOString().slice(0,19)+'+08:00';
}
const generationTag=(state,name)=>'"'+name+'-'+String(state.generation||state.published_at||'0').replace(/[^\w.-]/g,'_')+'"';

/**
 * Which stored file a note, figure or page address means. Only the published
 * tables are consulted; the file itself is not read. Null when there is none.
 */
export async function locate(env,path){
 const address=archivePath(path);
 if(!address)return null;
 const store=new PublishedStore(env),{kind}=address;
 let sha;
 if(kind==='note' && address.noteId)sha=(await store.noteRow(address.noteId,address.versionPrefix))?.note_sha256;
 if(kind==='image' && await store.imageVisible(address.sha256))sha=address.sha256;
 if(kind==='manifest')sha=(await store.pageSet(path.split('/')[1]))?.manifest_sha256;
 if(kind==='page'){
  const [,pdf,name]=path.split('/');
  const thumb=name.startsWith('t'), file=await store.pageFile(pdf,Number(name.slice(thumb?1:0,-5)));
  sha=thumb?file?.thumb_sha256:file?.full_sha256;
 }
 if(SHA.test(sha||''))return {kind,sha,source:PUBLISHED_SOURCE};
 const archived=await env.DB.prepare(SQL.archive).bind(path).first();
 return archived?{kind,sha:archived.sha256,source:ARCHIVE_SOURCE}:null;
}
/**
 * Serve one /data/<path> request from D1/R2. A caller that already started
 * locate() for the path passes its promise.
 */
export async function serveData(request,env,path,located){
 const store=new PublishedStore(env);
 if(!['GET','HEAD'].includes(request?.method||'GET'))return new Response('Method not allowed',{status:405,headers:{Allow:'GET, HEAD'}});
 let m;
 if(path==='catalog.json')return jsonResponse(request,await store.catalog(),generationTag(await store.state(),'catalog'));
 if(path==='resources.json'){
  const etag=generationTag(await store.state(),'resources');
  return jsonResponse(request,await store.resources(),etag);
 }
 if(path==='publish-manifest.json')return jsonResponse(request,await store.manifest(),generationTag(await store.state(),'manifest'));
 if(path==='page-links.json'){
  const etag=generationTag(await store.state(),'page-links');
  return jsonResponse(request,await store.pageLinks(),etag);
 }
 if((m=/^search-(notes|sources|index)\.json$/.exec(path)))return store.searchIndex(request,m[1]==='index'?'all':m[1]);
 const file=await(located??locate(env,path));
 if(!file)return notFound();
 const {kind,sha,source}=file,type=kind==='image'?'image/png':kind==='page'?'image/webp':JSON_TYPE;
 return blobResponse(request,env,KEYS[kind](sha),type,'"'+sha+'"',{'X-Notes-Source':source});
}

/**
 * Return pre-decoded, pre-folded classroom source entries for the current D1
 * publish generation using isolate memory (WeakMap keyed by env.MEDIA) backed
 * by an internal R2 derived object. Returns null when D1/R2/generation are
 * unavailable so callers fall back to live decoding.
 */
export async function foldedSourceIndex(env,loadSources){
 if(!fromD1(env)||!env.MEDIA||!env.DB)return null;
 let generation='';
 try{
  const state=await env.DB.prepare(SQL.state).first();
  generation=state?.generation||'';
 }catch{return null;}
 if(!generation)return null;
 const cached=FOLDED_SOURCES_CACHE.get(env.MEDIA);
 if(cached&&cached.generation===generation)return cached.entries;
 const key=DERIVED+'search-sources-folded-'+encodeURIComponent(String(generation))+'.json';
 try{
  const stored=await env.MEDIA.get(key);
  if(stored){
   const entries=parse(await stored.text(),null);
   if(Array.isArray(entries)){
    FOLDED_SOURCES_CACHE.set(env.MEDIA,{generation,entries});
    return entries;
   }
  }
 }catch{}
 const index=await loadSources();
 if(!Array.isArray(index))return [];
 const entries=[];
 for(let i=0;i<index.length;i+=16){
  const batch=await Promise.all(index.slice(i,i+16).map(async chunk=>{
   if(chunk?.kind!=='source'||!/^source-\d+$/.test(chunk.section))return null;
   try{
    const text=await decodeTranscript(chunk.cipher,chunk.note,chunk.section,chunk.part);
    return {note:chunk.note,section:chunk.section,text,folded:fold(text)};
   }catch{return null;}
  }));
  for(const entry of batch)if(entry)entries.push(entry);
 }
 try{await env.MEDIA.put(key,JSON.stringify(entries),{httpMetadata:{contentType:JSON_TYPE}});}catch{}
 FOLDED_SOURCES_CACHE.set(env.MEDIA,{generation,entries});
 return entries;
}

/** Fetch a published data file by site path ("/data/..."), from whichever backend is active. */
export async function fetchData(env,origin,path,init){
 if(fromD1(env)&&path.startsWith('/data/'))return serveData(new Request(origin+path,init),env,path.slice(6));
 return env.SITE_ASSETS.fetch(new Request(origin+path,init));
}

// Port of scripts/export_courses.py:search_chunks (pinned by tests/helpers/search-chunk-cases.json).
const PY_SPACE=/^[\s\x1c-\x1f\x85]+|[\s\x1c-\x1f\x85]+$/gu;
const strip=s=>s.replace(PY_SPACE,'');
const LINES=/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/;
export function* searchChunks(markdown){
 let heading='',number=0,fence=null,block=[];
 const fenceMarker=line=>{const m=/^ {0,3}(`{3,}|~{3,})([^\r\n]*)$/u.exec(line);if(!m||(m[1][0]==='`'&&m[2].includes('`')))return null;return [m[1][0],m[1].length,m[2]];};
 function* emit(){const text=[...strip(block.join('\n'))];for(let i=0;i<text.length;i+=1000){const part=text.slice(i,i+1000).join('');if(strip(part))yield {section:'section-'+number,heading,text:part};}}
 const lines=markdown.split(LINES);if(lines.length&&lines.at(-1)==='')lines.pop();
 for(const line of lines){
  const marker=fenceMarker(line);
  if(fence){if(marker&&marker[0]===fence[0]&&marker[1]>=fence[1]&&!marker[2].trim())fence=null;}
  else if(marker)fence=marker;
  const match=fence?null:/^ {0,3}(#{1,6})\s+(.+)/u.exec(line);
  if(match){yield* emit();block=[];number++;heading=strip(match[2].replace(/[*`]/g,''));}
  if(!strip(line)&&block.length){yield* emit();block=[];}else block.push(line);
 }
 yield* emit();
}
// Same entries as export_courses.py:source_index_chunks, re-keyed per 1000-character part.
export async function sourceChunks(note){
 const out=[];
 for(const source of note.sources||[]){
  const section='source-'+source.id;
  const text=[...(typeof source.text==='string'?source.text:await decodeTranscript(source.cipher,note.id,section,'note'))];
  for(let part=0,at=0;at<text.length;part++,at+=1000)
   out.push({note:note.id,kind:'source',section,heading:'课堂原文 S'+source.id,part,cipher:await encodeTranscript(text.slice(at,at+1000).join(''),note.id,section,part)});
 }
 return out;
}
