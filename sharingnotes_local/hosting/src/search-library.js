// What the search needs of every published note, ready in memory: its text as it
// was written and as it is compared. Making that takes a read from storage and
// some milliseconds of computing per note, so it is made once for each version of
// a note and kept in R2 in one file. A server that starts reads the file; after a
// publish only the notes that are new to it are added. Classroom text has a file
// of its own, which a guest's search never opens.
import {decodeTranscript} from '../../docs/cipher.js';
import {PublishedStore} from './published-data.js';
import {foldWithMap} from './search-text.js';

const FILE={notes:'derived/v1/search-library-notes-1.json.gz',sources:'derived/v1/search-library-sources-1.json.gz'};
const PARALLEL=6;      // a request may wait for six answers from storage at a time
const AT_ONCE=12;      // more notes than this are added after the answer, not before it
const ROUND=60;        // and stored in between, should the server be stopped on the way
const PART=1000;       // characters of classroom text per passage, as in the published index
const memory=new WeakMap();

const shelf=()=>({entries:new Map(),read:false,reading:0,adding:0,changed:false});
function remembered(env){
 let known=memory.get(env.MEDIA);
 if(!known)memory.set(env.MEDIA,known={generation:null,catalog:null,hashes:null,notes:shelf(),sources:shelf()});
 return known;
}

// ---- One note
const ENTRY={
 notes(note){
  const {text,map}=foldWithMap(note.markdown||'');
  return {markdown:note.markdown||'',text,marks:landmarks(note.markdown||'',map),sourceIds:(note.sources||[]).map(source=>source.id)};
 },
 async sources(note){
  const passages=[];
  for(const source of note.sources||[]){
   const section='source-'+source.id;let text;
   if(!/^source-\d+$/.test(section))continue;
   try{text=[...(typeof source.text==='string'?source.text:await decodeTranscript(source.cipher,note.id,section,'note'))];}catch{continue;}
   for(let at=0;at<text.length;at+=PART){const part=text.slice(at,at+PART).join('');passages.push({section,text:part,folded:foldWithMap(part).text});}
  }
  return passages;
 },
};
// Folding starts afresh at every line, so the beginnings of some lines are all it
// takes to trace a place in the folded text back: [folded offset, offset, ...].
function landmarks(markdown,map){
 const marks=[];let i=0,last=0;
 for(let at=markdown.indexOf('\n');at>=0;at=markdown.indexOf('\n',at+1)){
  while(i<map.length&&map[i]<=at)i++;
  if(i-last>=256){marks.push(i,at+1);last=i;}
 }
 return marks;
}
/** Where in the note two characters of its folded text come from, the first before the second. */
export function originsOf({markdown,marks},first,second){
 let low=0,high=marks.length/2;
 while(low<high){const middle=(low+high)>>1;if(marks[middle*2]<=first)low=middle+1;else high=middle;}
 const [folded,start]=low?[marks[low*2-2],marks[low*2-1]]:[0,0];
 for(let length=(second-folded)*2+256;;length*=2){
  const {map}=foldWithMap(markdown.slice(start,start+length));
  // The last few may belong to a command that the slice cut off.
  if(second-folded<map.length-40||start+length>=markdown.length)return [start+map[first-folded],start+map[second-folded]];
 }
}

// ---- The files
const zip=text=>new Response(new Blob([text]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
const unzip=body=>new Response(body.pipeThrough(new DecompressionStream('gzip'))).text();
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));

async function readFile(env,kind,shelf){
 // Someone typing sends several searches to a server that has just started. One
 // reads the file, the others wait for it; for how long, in case it was given up.
 for(let i=0;i<60&&!shelf.read&&Date.now()-shelf.reading<1500;i++)await pause(25);
 if(shelf.read)return;
 shelf.reading=Date.now();
 try{
  const stored=await env.MEDIA.get(FILE[kind]);let entries=[];
  // One that cannot be read is made anew.
  if(stored)try{entries=JSON.parse(await unzip(stored.body));}catch{}
  for(const [sha,entry] of entries)if(!shelf.entries.has(sha))shelf.entries.set(sha,entry);
  shelf.read=true;
 }finally{shelf.reading=0;}
}
async function add(env,kind,shelf,missing){
 const store=new PublishedStore(env);
 for(let i=0;i<missing.length;i+=PARALLEL)await Promise.all(missing.slice(i,i+PARALLEL).map(async sha=>{
  // One that fails is tried again with the next search.
  try{shelf.entries.set(sha,await ENTRY[kind](JSON.parse(await store.noteJson({note_sha256:sha}))));shelf.changed=true;}catch{}
 }));
}
async function writeFile(env,kind,shelf,hashes){
 if(!shelf.changed)return;
 shelf.changed=false;
 const current=new Set(hashes.values());
 for(const sha of shelf.entries.keys())if(!current.has(sha))shelf.entries.delete(sha);
 try{await env.MEDIA.put(FILE[kind],await zip(JSON.stringify([...shelf.entries])),{httpMetadata:{contentType:'application/gzip'}});}
 catch(error){shelf.changed=true;throw error;}
}

/**
 * The catalog with what is needed to search in it: `notes`, a map from a note's id
 * to its entry, and sources(), which gives the same for classroom text. Either is
 * null while many notes are still missing from it. `ctx` keeps the server at work
 * after the answer: without it nothing is stored.
 */
export async function openLibrary(env,ctx){
 const known=remembered(env),store=new PublishedStore(env),{generation}=await store.state();
 if(known.generation!==generation||!known.catalog)Object.assign(known,{generation},await store.catalogWithHashes());
 const {catalog,hashes}=known;
 const open=async kind=>{
  const shelf=known[kind];
  if(!shelf.read)await readFile(env,kind,shelf);
  const missing=[...hashes.values()].filter(sha=>!shelf.entries.has(sha)),many=missing.length>AT_ONCE;
  if(many&&(!ctx||Date.now()-shelf.adding<30000))return null;
  const save=()=>writeFile(env,kind,shelf,hashes);
  if(many){
   ctx.waitUntil((async()=>{
    for(let i=0;i<missing.length;i+=ROUND){shelf.adding=Date.now();await add(env,kind,shelf,missing.slice(i,i+ROUND));await save();}
   })().catch(()=>{}).then(()=>{shelf.adding=0;}));
   return null;
  }
  if(missing.length)await add(env,kind,shelf,missing);
  ctx?.waitUntil(save().catch(()=>{}));
  return new Map([...hashes].flatMap(([id,sha])=>shelf.entries.has(sha)?[[id,shelf.entries.get(sha)]]:[]));
 };
 return {catalog,notes:await open('notes'),sources:()=>open('sources')};
}
