import {decodeTranscript} from '../../docs/cipher.js';
import {chapterResolver,matchesChapter,UNASSIGNED_CHAPTER} from '../../docs/core.js';
import {noteBlocks} from '../../docs/note-anchors.js';
import {fold,foldWithMap} from './search-text.js';

import {ORIGIN,noteUrl,readerUrl} from './origin.js';
import {fetchData,fromD1} from './published-data.js';
import {openLibrary,originsOf} from './search-library.js';
export {ORIGIN,noteUrl};
const short=meta=>({id:meta.id,title:meta.title,course:meta.course,date:meta.date,chapters:meta.chapters||[],abstract:meta.abstract||'',url:noteUrl(meta.id)});
export const MAX_SEARCH_OFFSET = 200;
export function assertSearchOffset(offset) {
 if (!Number.isSafeInteger(offset) || offset < 0 || offset > MAX_SEARCH_OFFSET) throw Error('invalid_pagination');
 return offset;
}

export class NoteReader{
 /** `ctx` lets work that nobody waits for go on after the answer; `library` is one that is on its way already. */
 constructor(env,ctx=null,library=null){this.env=env;this.ctx=ctx?.waitUntil?ctx:null;this.library=library;this.memo=null;}
 async object(path){const r=await fetchData(this.env,ORIGIN,path);if(!r.ok)throw Error('资料暂不可用');return r;}
 async json(path){return (await this.object(path)).json();}
 async catalog(){return this.memo||=await this.json('/data/catalog.json');}
 async note(id){
  if(!/^[a-f0-9]{20}$/.test(id))throw Error('笔记编号无效：请使用 search_notes 或 list_notes 返回的 20 位 id');
  const meta=(await this.catalog()).notes.find(n=>n.id===id);if(!meta||!/^notes\/[a-f0-9]{20}-[a-f0-9]{12}\.json$/.test(meta.file))throw Error('没有找到这篇笔记：目录可能已更新，请重新调用 search_notes 或 list_notes 获取 id');
  const note=await this.json('/data/'+meta.file);if(note.id!==meta.id||note.version!==meta.version)throw Error('目录版本已变化，请重试');return {meta,note};
 }
 async courses(){const c=await this.catalog();return {publishedAt:c.publishedAt,courses:c.courses.map(course=>({course,notes:c.notes.filter(n=>n.course===course).length,chapters:[...new Set(c.notes.filter(n=>n.course===course).flatMap(n=>n.chapters||[]))]}))};}
 async list({course='',chapter='',offset=0,limit=20}={}){const c=await this.catalog();course=await this.resolveCourse(course);chapter=resolveChapter(c,course,chapter);const notes=c.notes.filter(n=>(!course||n.course===course)&&(!chapter||(n.chapters||[]).includes(chapter)));return {publishedAt:c.publishedAt,total:notes.length,notes:notes.slice(offset,offset+limit).map(short),next_offset:offset+limit<notes.length?offset+limit:null};}
 async search(args){await this.env.refreshSearch?.();return searchNotes(this,args);}
 async read({id,offset=0,max_chars=60000}){const {meta,note}=await this.note(id);const total=note.markdown.length;if(offset>0&&offset>=total)throw Error('offset 超出正文长度：这篇笔记共 '+total+' 个字符，请从 0 开始读取');return {...short(meta),markdown:note.markdown.slice(offset,offset+max_chars),offset,total_chars:total,next_offset:offset+max_chars<total?offset+max_chars:null,version:note.version,outline:outline(note.markdown).map(section=>({...section,url:noteUrl(meta.id)+'#'+section.id})),sources:(note.sources||[]).map(s=>({id:s.id,start:s.start,end:s.end,corrected:s.corrected})),images:(note.images||[]).map(i=>({sha256:i.sha256,caption:i.caption||i.alt||''}))};}
 async source({id,source_id,source_ids}){
  const {meta,note}=await this.note(id);
  const normalize=v=>String(v||'').trim().replace(/^(?:#?source-|课堂\s*S?|[Ss])\s*(?=\d)/i,'');
  const decodeOne=async raw=>{
   const sid=normalize(raw);
   const s=(note.sources||[]).find(x=>String(x.id)===sid||String(x.id)===String(raw||'').trim());
   if(!s)throw Error('这篇笔记没有这个课堂原文编号：请使用 read_note 返回的 sources[].id');
   return {source_id:s.id,start:s.start,end:s.end,corrected:s.corrected,text:await decodeTranscript(s.cipher,note.id,'source-'+s.id,'note')};
  };
  if(Array.isArray(source_ids)&&source_ids.length){
   const items=await Promise.all(source_ids.slice(0,20).map(decodeOne));
   return {note:short(meta),sources:items};
  }
  const item=await decodeOne(source_id);
  return {note:short(meta),...item};
 }
 async image({id,sha256}){const {note}=await this.note(id);const entry=(note.images||[]).find(i=>i.sha256===sha256);if(!entry||!/^data\/images\/[a-f0-9]{64}\.png$/.test(entry.src))throw Error('这幅图片未登记在该笔记中：请使用 read_note 返回的 images[].sha256');return this.imageResponse('/'+entry.src,'image/png');}
 async imageResponse(path,mime){const r=await this.object(path);const bytes=await r.arrayBuffer();if(bytes.byteLength>3*1024**2)throw Error('配图超过读取限制');return {type:'image',mimeType:mime,data:base64(bytes)};}
 async materials({note_id='',course=''}={}){course=await this.resolveCourse(course);const r=await this.json('/data/resources.json');if(note_id&&!/^[a-f0-9]{20}$/.test(note_id))throw Error('笔记编号无效：请使用 search_notes 或 list_notes 返回的 20 位 id');const ids=note_id?new Set(r.noteMaterials?.[note_id]||[]):null;return {materials:r.pdfs.filter(p=>(!course||p.course===course)&&(!ids||ids.has(p.id))).map(material)};}
 async materialPage({material_id,page,include_image=true}){
  const resources=await this.json('/data/resources.json');
  const norm=v=>String(v||'').trim().replace(/^[《`]+|[》`]+$/g,'').replace(/\.pdf$/i,'').replace(/\s+/g,' ').toLowerCase();
  const key=norm(material_id);
  const pdf=resources.pdfs.find(p=>p.id===material_id||p.sha256===material_id||(key&&norm(p.title)===key));
  if(!pdf)throw Error('没有这份资料：请使用 list_materials 返回的 id');
  if(pdf.pending)throw Error('该资料尚未同步，暂不可读取');
  if(!Number.isInteger(page)||page<1||page>pdf.pages)throw Error('页码超出范围：该资料共 '+pdf.pages+' 页，页码从 1 开始');
  const result={material_id:pdf.id,title:pdf.title,page,source_page:pdfCoverPages(pdf)?(page===1?null:page-1):null,url:materialViewerUrl(pdf,page)};
  if(pdf.pageImages===false)return result;
  let manifest;try{manifest=await this.json('/data/pages/'+pdf.sha256+'/manifest.json');}catch{throw Error('该资料尚无已发布分页图');}
  if(manifest.pdf_sha256!==pdf.sha256||page>manifest.pages)throw Error('该资料尚无已发布分页图');
  const ext=manifest.format==='webp'?'webp':'png';
  return {...result,source_page:manifest.source_pages?.[page-1]??result.source_page,...(include_image?{image:await this.imageResponse('/data/pages/'+pdf.sha256+'/'+page+'.'+ext,ext==='webp'?'image/webp':'image/png')}: {})};
 }
 async linkedPages({id,heading='',offset=0,limit=15}){
  const {meta}=await this.note(id);
  const [links,resources]=await Promise.all([this.json('/data/page-links.json'),this.json('/data/resources.json')]);
  const entry=links.notes?.[id];
  const rows=links.enabled&&entry?.version===meta.version?(entry.sections||[]):[];
  const all=rows.filter(row=>fold(row.heading).includes(fold(heading)));
  const pdfs=new Map(resources.pdfs.map(pdf=>[pdf.id,pdf]));
  return {note:short(meta),total:all.length,sections:all.slice(offset,offset+limit).map(row=>({
   heading:row.heading,targets:row.targets.flatMap(target=>{
    const pdf=pdfs.get(target.pdf);
    if(!pdf||pdf.pending||pdf.sha256!==target.sha256)return [];
    const start=target.viewer_page_start,end=target.viewer_page_end??start;
    if(!Number.isInteger(start)||!Number.isInteger(end)||start<1||end<start||end>pdf.pages)return [];
    return [{material_id:pdf.id,title:pdf.title,page_start:start,page_end:end,
     source_page_start:target.page_start,source_page_end:target.page_end,url:materialViewerUrl(pdf,start)}];
   }),
  })),next_offset:offset+limit<all.length?offset+limit:null};
 }
 async resolveCourse(course){
  if(!course)return '';const {courses}=await this.catalog();if(courses.includes(course))return course;
  const key=fold(course),found=key?courses.filter(name=>{const k=fold(name);return k.includes(key)||key.includes(k);}):[];
  if(found.length===1)return found[0];
  throw Error((found.length?'课程名“'+course+'”对应多门课程：':'没有课程“'+course+'”。可用课程：')+(found.length?found:courses).join('、'));
 }
}

const pdfCoverPages=p=>Number.isInteger(p?.source_pages)&&p.source_pages>0&&p.pages===p.source_pages+1;
const materialViewerUrl=(p,page)=>{
 const q=new URLSearchParams({pdf:String(p.id)});
 if(Number.isInteger(page))q.set('page',String(page));
 if(typeof p.pageImages==='boolean')q.set('images',p.pageImages?'1':'0');
 if(/^[a-f0-9]{64}$/.test(p.sha256||''))q.set('sha',p.sha256);
 if(Number.isInteger(p.pages)&&p.pages>0)q.set('n',String(p.pages));
 if(!Number.isInteger(page)&&pdfCoverPages(p))q.set('cover','1');
 return readerUrl('/pdf-viewer.html?'+q);
};
const materialDownloadUrl=p=>readerUrl('/media/pdf-'+p.sha256+'.pdf?download=1');
const material=p=>({id:p.id,title:p.title,course:p.course,kind:p.kind||'',pages:p.pages,...(Number.isInteger(p.source_pages)&&p.source_pages>0?{source_pages:p.source_pages}:{}),status:p.pending?'pending':'available',page_images:p.pending?false:p.pageImages!==false,pending:!!p.pending,...(p.pending?{}:{url:materialViewerUrl(p),download_url:materialDownloadUrl(p)})});

function resolveChapter(catalog,course,chapter){
 if(!chapter)return '';
 const chapters=[...new Set(catalog.notes.filter(n=>!course||n.course===course).flatMap(n=>n.chapters||[]))];
 if(chapters.includes(chapter))return chapter;
 const key=fold(chapter),found=key?chapters.filter(name=>fold(name).includes(key)):[];
 if(found.length===1)return found[0];
 throw Error((found.length?'章节“'+chapter+'”对应多个章节：':'没有章节“'+chapter+'”。可用章节：')+(found.length?found:chapters).slice(0,30).join('、'));
}

const LINE_BREAK=/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/g;
const fenceMarker=line=>{const m=/^ {0,3}(`{3,}|~{3,})([^\r\n]*)$/u.exec(line);if(!m||(m[1][0]==='`'&&m[2].includes('`')))return null;return [m[1][0],m[1].length,m[2]];};
/** Parse ATX headings outside fenced code blocks with UTF-16 offsets and 1-based section IDs. */
export function headings(markdown){
 const list=[];let fence=null,pos=0;
 const pushLine=(line,offset)=>{
  const marker=fenceMarker(line);
  if(fence){if(marker&&marker[0]===fence[0]&&marker[1]>=fence[1]&&!marker[2].trim())fence=null;return;}
  if(marker){fence=marker;return;}
  const m=/^ {0,3}(#{1,6})[ \t]+(.+?)[ \t#]*$/u.exec(line);
  if(m)list.push({id:'section-'+(list.length+1),offset,level:m[1].length,title:m[2]});
 };
 for(const br of markdown.matchAll(LINE_BREAK)){pushLine(markdown.slice(pos,br.index),pos);pos=br.index+br[0].length;}
 if(pos<markdown.length)pushLine(markdown.slice(pos),pos);
 return list;
}
const outline=markdown=>headings(markdown).filter(h=>h.level<=3);

// ---- Search -------------------------------------------------------------
// Matching uses the folded D1 index; ranking combines catalog fields and body
// hit counts; snippets come from the original Markdown so formulas stay intact.
const QUESTION=/什么是|是什么|为什么|为何|怎么样|怎么|如何|哪些|哪个|是否|请问|有关|关于/g;
const CJK=/[\u3400-\u9fff\uf900-\ufaff]/u;
const MAX_FEATURES=24;

export function parseQuery(query){
 const terms=[],seen=new Set();
 for(const word of String(query).replace(/[“”"‘’《》「」【】]/g,' ').split(/[\s,，、;；|]+/u)){
  const cleaned=word.replace(QUESTION,'').replace(/^的+|的+$/gu,'');const key=fold(cleaned);
  if(!key||seen.has(key))continue;seen.add(key);
  const parts=key.split(/[的与和及]/u).filter(part=>[...part].length>1);
  terms.push({label:cleaned,key,parts:parts.length>1?parts:[],grams:grams(key),weight:[...key].length>1?1:.5});
  if(terms.length===8)break;
 }
 // Several short tokens (typical for formulas such as “2nh cos θ”) also count as one phrase.
 const phrase=terms.length>1?terms.map(t=>t.key).join(''):'';
 return Object.assign(terms,{phrase:phrase&&!seen.has(phrase)?phrase:''});
}
// CJK bigrams let “傅里叶变换性质” still find “傅里叶变换的性质” when no exact hit exists.
function grams(key){
 const chars=[...key];if(chars.filter(c=>CJK.test(c)).length<3)return [];
 const out=new Set();let run=[];
 const flush=()=>{for(let i=0;i+1<run.length;i++)out.add(run[i]+run[i+1]);run=[];};
 for(const c of chars){if(CJK.test(c)&&!/[的了吗呢与和及]/u.test(c))run.push(c);else flush();}
 flush();return [...out].slice(0,10);
}
const count=(text,key)=>{if(!key)return 0;let n=0,at=text.indexOf(key);while(at>=0&&n<400){n++;at=text.indexOf(key,at+key.length);}return n;};

function matchClassroomText(note,section,text,folded,terms,features){
 const counts=features.map(key=>count(folded,key));
 if(!counts.some(Boolean))return null;
 const exact=terms.filter(t=>folded.includes(t.key));
 const partial=terms.filter(t=>!exact.includes(t)&&[...t.parts,...t.grams].some(key=>folded.includes(key)));
 const score=exact.length*4+partial.length;
 return score?{note,section,text,counts,exact,partial,score}:null;
}

function recordClassroomHit(found,chunk,featureCount){
 const record=found.get(chunk.note)||{counts:Array(featureCount).fill(0),hits:[]};
 chunk.counts.forEach((value,j)=>record.counts[j]+=value);
 const existing=record.hits.findIndex(hit=>hit.section===chunk.section);
 if(existing<0)record.hits.push(chunk);
 else if(record.hits[existing].score<chunk.score)record.hits[existing]=chunk;
 record.hits.sort((a,b)=>b.score-a.score);
 record.hits.length=Math.min(2,record.hits.length);
 found.set(chunk.note,record);
}

// The counts of every note for every feature, from the texts in memory.
function countNotes(notes,features,allowed){
 return [...allowed].map(id=>({id,counts:features.map(key=>count(notes.get(id)?.text||'',key))}));
}
function countPassages(sources,terms,features,allowed){
 const found=new Map();
 for(const [note,passages] of sources)if(allowed.has(note))for(const {section,text,folded} of passages){
  const hit=matchClassroomText(note,section,text,folded,terms,features);
  if(hit)recordClassroomHit(found,hit,features.length);
 }
 return found;
}
// The same from the database: for the static snapshot, and while the library is being made.
async function countNotesInDatabase(reader,features,course){
 const sums=features.map((_,i)=>`SUM(CASE WHEN instr(c.text,?)>0 THEN length(c.text)-length(replace(c.text,?,'')) ELSE 0 END) AS f${i}`).join(',');
 const bindings=features.flatMap(f=>[f,f]);
 if(course)bindings.push(course);
 const {results}=await reader.env.DB.prepare('SELECT n.id,n.version,'+sums+' FROM mcp_notes n LEFT JOIN mcp_chunks c ON c.note_id=n.id'+(course?' WHERE n.course=?':'')+' GROUP BY n.id').bind(...bindings).all();
 return results.map(row=>({id:row.id,version:row.version,counts:features.map((f,i)=>Math.round((row['f'+i]||0)/[...f].length))}));
}
async function classroomMatches(reader,terms,features,allowed){
 const found=new Map();let index;
 try{index=await reader.json('/data/search-sources.json');}catch{return found;}
 if(!Array.isArray(index))return found;
 for(let i=0;i<index.length;i+=16){
  const batch=await Promise.all(index.slice(i,i+16).map(async chunk=>{
   if(!allowed.has(chunk.note)||chunk.kind!=='source'||!/^source-\d+$/.test(chunk.section))return null;
   let text;
   try{text=await decodeTranscript(chunk.cipher,chunk.note,chunk.section,chunk.part);}catch{return null;}
   return matchClassroomText(chunk.note,chunk.section,text,fold(text),terms,features);
  }));
  for(const chunk of batch.filter(Boolean))recordClassroomHit(found,chunk,features.length);
 }
 return found;
}

/** `blocks`: name the paragraph of each hit for a link to it, which means parsing the whole note. */
async function searchNotes(reader,{query,course='',chapter='',limit=8,offset=0,includeSources=true,blocks=true}){
 assertSearchOffset(offset);
 const terms=parseQuery(query);if(!terms.length)throw Error('请输入要检索的关键词，例如知识点名称、英文术语或公式写法');
 const live=fromD1(reader.env),library=live?await (reader.library||openLibrary(reader.env,reader.ctx)).catch(()=>null):null;
 if(library)reader.memo=library.catalog;
 course=await reader.resolveCourse(course);
 const catalog=await reader.catalog();
 const resolve=chapter?chapterResolver(catalog.notes,course):undefined;
 const filteredNotes=catalog.notes.filter(n=>(!course||n.course===course)&&matchesChapter(n,chapter,resolve));
 if(!filteredNotes.length){
  return {query_terms:terms.map(t=>t.label),total:0,results:[],next_offset:null,
   hint:'没有命中。可以换成更短或更通用的词、补充同义词或英文术语'+(course?'、去掉课程限定':'')+'，或用 list_notes 浏览目录。'};
 }
 const byId=new Map(filteredNotes.map(n=>[n.id,n]));
 const allowed=new Set(byId.keys());
 const features=[...new Set([...terms.flatMap(t=>[t.key,...t.parts]),...(terms.phrase?[terms.phrase]:[]),...terms.flatMap(t=>t.grams)])].slice(0,MAX_FEATURES);
 const [rows,sources]=await Promise.all([
  library?.notes?countNotes(library.notes,features,allowed):countNotesInDatabase(reader,features,course),
  !includeSources?new Map():live?library?.sources().then(texts=>texts&&countPassages(texts,terms,features,allowed)).catch(()=>null):classroomMatches(reader,terms,features,allowed),
 ]);
 const ranked=[];
 for(const row of rows){
  const meta=byId.get(row.id);if(!meta||(row.version&&meta.version!==row.version))continue;
  const source=sources?.get(row.id);
  const noteBodyHits=row.counts.reduce((sum,n)=>sum+n,0);
  const body=new Map(features.map((f,i)=>[f,row.counts[i]+(source?.counts[i]||0)]));
  const chapterText=(meta.chapters?.length?meta.chapters:meta.chapter?[meta.chapter]:[]).join('|');
  const fields={title:fold(meta.title),chapter:fold(chapterText),abstract:fold(meta.abstract||''),course:fold(meta.course)};
  const anywhere=key=>(body.get(key)||0)>0||fields.title.includes(key)||fields.chapter.includes(key)||fields.abstract.includes(key);
  let covered=0,weights=0,points=0;const matched=[],partial=[],missing=[];
  for(const t of terms){
   weights+=t.weight;const hits=body.get(t.key)||0;
   const inTitle=fields.title.includes(t.key),inChapter=fields.chapter.includes(t.key),inAbstract=fields.abstract.includes(t.key),inCourse=!course&&fields.course.includes(t.key);
   if(inTitle||inChapter||inAbstract||inCourse||hits){covered+=t.weight;matched.push(t.label);points+=10*inTitle+6*inChapter+4*inAbstract+1.5*inCourse+Math.min(8,2.5*Math.log2(1+hits));continue;}
   // Fallbacks: the pieces around 的/与/和, then CJK bigrams, both worth less than an exact hit.
   const parts=t.parts.filter(anywhere),share=t.grams.length?t.grams.filter(anywhere).length/t.grams.length:0;
   if(t.parts.length&&parts.length){const ratio=parts.length/t.parts.length;covered+=.7*ratio*t.weight;points+=parts.reduce((sum,part)=>sum+Math.min(4,1.5*Math.log2(1+(body.get(part)||0))),0);partial.push(t.label);}
   else if(share>=.8){covered+=.5*share*t.weight;points+=2*share;partial.push(t.label);}else missing.push(t.label);
  }
  if(!covered)continue;const coverage=covered/weights;const phrase=terms.phrase&&(body.get(terms.phrase)||fields.title.includes(terms.phrase))?15:0;
  ranked.push({meta,score:100*coverage*coverage+points+phrase,phrase:Boolean(phrase),matched,partial,missing,source,noteBodyHits});
 }
 ranked.sort((a,b)=>b.score-a.score||String(b.meta.date).localeCompare(String(a.meta.date))||a.meta.id.localeCompare(b.meta.id));
 const page=ranked.slice(offset,offset+limit);
 const results=await Promise.all(page.map(async entry=>{
  let hits=[];
  if(entry.noteBodyHits>0){
   try{
    const words=[terms.filter(t=>entry.matched.includes(t.label)),terms.filter(t=>entry.partial.includes(t.label)),entry.phrase?terms.phrase:'',2];
    const ready=library?.notes?.get(entry.meta.id),{note}=ready?{}:await reader.note(entry.meta.id);
    hits=(ready?hitsIn({...ready,origins:(from,to)=>originsOf(ready,from,to),paragraphs:blocks?paragraphsOf(ready):[]},...words)
     :findHits(note.markdown,...words,blocks?(note.sources||[]).map(s=>s.id):undefined))
     .map(hit=>{const anchor=hit.block_id?'block-'+hit.block_id:hit.section_id;return {...hit,url:noteUrl(entry.meta.id)+(anchor?'#'+anchor:'')};});
   }catch{}
  }
  for(const chunk of entry.source?.hits||[]){
   const [hit]=findHits(chunk.text,chunk.exact,chunk.partial,'',1);
   if(hit){
    const source_id=chunk.section.slice(7);
    hits.push({kind:'source',section:'课堂原文 S'+source_id,source_id,url:noteUrl(entry.meta.id)+'#'+chunk.section,text:hit.text});
   }
  }
  return {...short(entry.meta),url:hits[0]?.url||noteUrl(entry.meta.id),matched:entry.matched,...(entry.partial.length?{partial:entry.partial}:{}),...(entry.missing.length?{missing:entry.missing}:{}),excerpt:hits[0]?.text||entry.meta.abstract||'',hits};
 }));
 const next=offset+limit<ranked.length&&offset+limit<=MAX_SEARCH_OFFSET?offset+limit:null;
 return {query_terms:terms.map(t=>t.label),total:ranked.length,results,next_offset:next,
  ...(sources?{}:{sources_pending:true}),
  ...(ranked.length?{}:{hint:'没有命中。可以换成更短或更通用的词、补充同义词或英文术语'+(course?'、去掉课程限定':'')+'，或用 list_notes 浏览目录。'})};
}

function blockRanges(markdown,text,sourceIds){
 const {units}=noteBlocks(markdown,{sourceIds,listMarkdown:true});
 const ranges=[];
 const add=(raw,cursor,limit,shape)=>{
  const part=fold(raw);
  if(!part)return cursor;
  const start=text.indexOf(part,cursor),end=start+part.length;
  if(start<0||end>limit)return cursor;
  if(shape?.id)ranges.push({start,end,id:shape.id});
  let childStart=start;
  for(const [i,list] of (shape?.children||[]).entries()){
   const prefix=fold(shape.childPrefixes[i]);
   if(!part.startsWith(prefix))continue;
   childStart=Math.max(childStart,start+prefix.length);
   for(const item of list)childStart=add(item.raw,childStart,end,item);
  }
  for(const item of shape?.list||[])childStart=add(item.raw,childStart,end,item);
  return end;
 };
 let cursor=0;
 for(const unit of units)cursor=add(unit.raw,cursor,text.length,unit.shape);
 return ranges;
}

export function findHits(markdown,exact,partial,phrase='',max=2,sourceIds){
 const {text,map}=foldWithMap(markdown);
 return hitsIn({markdown,text,origins:(from,to)=>[map[from],map[to]],paragraphs:sourceIds?blockRanges(markdown,text,sourceIds):[]},exact,partial,phrase,max);
}
const paragraphs=new WeakMap();
function paragraphsOf(entry){
 let ranges=paragraphs.get(entry);
 if(!ranges)paragraphs.set(entry,ranges=blockRanges(entry.markdown,entry.text,entry.sourceIds));
 return ranges;
}
// `origins` gives the offsets in the note of two characters of the folded text.
function hitsIn({markdown,text,origins,paragraphs},exact,partial,phrase,max){
 const occ=[];
 const add=(key,term,weight)=>{let at=text.indexOf(key),n=0;while(at>=0&&n<300){occ.push({at,len:key.length,term,weight});n++;at=text.indexOf(key,at+key.length);}return n;};
 // Rarer terms identify a passage better than ones repeated on every line.
 exact.forEach((t,i)=>{const start=occ.length,n=add(t.key,i,1);for(let k=start;k<occ.length;k++)occ[k].weight=1/(1+Math.log2(1+n)/3);});
 partial.forEach((t,i)=>(t.parts.length?t.parts:t.grams).forEach(g=>add(g,exact.length+i,t.parts.length?.6:.3)));
 if(phrase)add(phrase,-1,3);
 if(!occ.length)return [];
 occ.sort((a,b)=>a.at-b.at);const RADIUS=160;
 // Score each occurrence by the distinct terms around it; remember their span so the snippet shows all of them.
 const scored=occ.map((o,i)=>{const best=new Map();const take=x=>{const seen=best.get(x.term);if(!seen||x.weight>seen.weight||(x.weight===seen.weight&&Math.abs(x.at-o.at)<Math.abs(seen.at-o.at)))best.set(x.term,x);};for(let j=i;j>=0&&o.at-occ[j].at<=RADIUS;j--)take(occ[j]);for(let j=i+1;j<occ.length&&occ[j].at-o.at<=RADIUS;j++)take(occ[j]);let score=0,from=o.at,to=o.at+o.len;for(const x of best.values()){score+=x.weight;from=Math.min(from,x.at);to=Math.max(to,x.at+x.len);}return {o,score,from,to};});
 scored.sort((a,b)=>b.score-a.score||b.o.weight-a.o.weight||a.o.at-b.o.at);
 const chosen=[];
 for(const s of scored){if(chosen.length===max)break;if(chosen.length&&s.score<chosen[0].score*.6)break;if(chosen.some(c=>Math.abs(c.o.at-s.o.at)<500))continue;chosen.push(s);}
 const heads=headings(markdown);
 return chosen.map(hit=>{
  const [from,last]=origins(hit.from,hit.to-1),to=last+1;const section=heads.filter(h=>h.offset<=from).at(-1);
  const read=section&&from-section.offset<=8000?section.offset:Math.max(0,from-1000);
  const block=paragraphs.findLast(({start,end})=>start<=hit.o.at&&hit.o.at<end);
  return {section:section?section.title:'',section_id:section?section.id:'',...(block?{block_id:block.id}:{}),read_offset:read,text:snippet(markdown,from,to)};
 });
}

const dollars=(s,a,b)=>{let n=0;for(let i=a;i<b;i++)if(s[i]==='$'&&s[i-1]!=='\\')n++;return n;};
export function snippet(md,from,to){
 let start=Math.max(0,from-100),end=Math.min(md.length,to+220);
 const line=md.lastIndexOf('\n',from-1);
 if(line>=0&&from-line<=160)start=line+1;else if(line<0&&from<=160)start=0;else{const cut=Math.max(...['。','！','？','；'].map(p=>md.lastIndexOf(p,from-1)));if(cut>=start)start=cut+1;}
 const stop=md.indexOf('\n',to);
 if(stop>=0&&stop-to<=260)end=stop;else{const cuts=['。','！','？','；'].map(p=>md.indexOf(p,to)).filter(i=>i>=0&&i-to<=260);if(cuts.length)end=Math.min(...cuts)+1;}
 // A heading or short label line alone says little; include what follows it.
 while(end-start<140&&end<md.length){const next=md.indexOf('\n',end+1);if(next<0||next-end>300)break;end=next;}
 if(dollars(md,0,start)%2){const open=md.lastIndexOf('$',start-1);if(open>=0&&start-open<=240){start=open;if(md[start-1]==='$')start--;}}
 if(dollars(md,start,end)%2){const close=md.indexOf('$',end);if(close>=0&&close-end<=240){end=close+1;if(md[end]==='$')end++;}}
 if(end-start>640)end=start+640;
 const body=md.slice(start,end).replace(/\n{2,}/g,'\n').trim();
 return (start>0&&md[start-1]!=='\n'?'…':'')+body+(end<md.length&&md[end]!=='\n'?'…':'');
}
function base64(bytes){const view=new Uint8Array(bytes);let out='';for(let i=0;i<view.length;i+=0x8000)out+=String.fromCharCode(...view.subarray(i,i+0x8000));return btoa(out);}
