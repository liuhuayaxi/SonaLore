import {accountReady,accountSync} from './account-sync.js?v=qa-1';
const $=id=>document.getElementById(id),sync=accountSync();
$('mcp-address').textContent = new URL('./mcp', location.href).href;
$('connections-theme').disabled = false;
function applyTheme(theme){window.sharingNotesTheme?.adopt(theme);}
const refreshTheme=()=>applyTheme(sync.get('preference','reading')?.theme);
refreshTheme();
window.addEventListener('account-sync',refreshTheme);
void accountReady().then(refreshTheme);
$('connections-theme').onclick=()=>{const appearance=window.sharingNotesTheme;if(!appearance)return;const theme=appearance.choose(appearance.next());try{sync.put('preference','reading',{...(sync.get('preference','reading')||{}),theme});}catch{$('status').textContent='配色保存失败';}};
for(const button of document.querySelectorAll('[data-copy]'))button.onclick=async()=>{try{await navigator.clipboard.writeText($(button.dataset.copy).textContent);button.textContent='已复制';setTimeout(()=>button.textContent='复制',1600);}catch{$('status').textContent='复制失败';}};
function icon(){const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),use=document.createElementNS(svg.namespaceURI,'use');svg.setAttribute('class','ui-icon notion-icon');svg.setAttribute('aria-hidden','true');svg.setAttribute('focusable','false');use.setAttribute('href','./vendor/notion-icons/sprite.svg#link');svg.append(use);return svg;}
const active=c=>!c.revoked_at&&(!c.expires_at||c.expires_at>Date.now());
let generation=0;
async function load(){
  const epoch=++generation,root=$('connections'),reload=$('reload-connections');reload.disabled=true;root.setAttribute('aria-busy','true');$('status').textContent='';
  try{
    const response=await fetch('./api/connections',{cache:'no-store',signal:AbortSignal.timeout(15000)});
    if(!response.ok)throw Error('load');
    const [data]=await Promise.all([response.json(),accountReady()]);if(epoch!==generation)return;
    const archive=$('archive-connections'),restore=$('restore-connections');
    const archived=new Set(sync.get('preference','connections-archive')?.ids||[]);
    const visible=data.connections.filter(c=>!c.revoked_at||!archived.has(c.id));
    const revoked=data.connections.filter(c=>c.revoked_at);
    archive.hidden=!visible.some(c=>c.revoked_at);
    restore.hidden=!revoked.some(c=>archived.has(c.id));
    const setArchive=async ids=>{try{sync.put('preference','connections-archive',{ids});await load();}catch{$('status').textContent='无法保存列表，请重试';}};
    archive.onclick=()=>void setArchive(revoked.map(c=>c.id));
    restore.onclick=()=>void setArchive([]);
    root.replaceChildren();$('connection-count').textContent=data.connections.filter(active).length+' 个已连接';
    if(!visible.length){const empty=document.createElement('div');empty.className='connection-empty';empty.append(icon(),document.createTextNode('暂无连接'));root.append(empty);}
    for(const c of visible){
      const card=document.createElement('article'),mark=document.createElement('span'),body=document.createElement('div'),title=document.createElement('h3'),description=document.createElement('p'),state=document.createElement('span');
      card.className='connection-card';mark.className='connection-client-icon';mark.append(icon());body.className='connection-card-body';title.textContent=c.client_name;const scopes=String(c.scopes||'notes:read').split(/\s+/),access=scopes.includes('annotations:write')?'可读写我的批注':scopes.includes('annotations:read')?'可读取我的批注':'只读笔记';description.textContent=(active(c)?(c.expires_at?'有效至 '+new Date(c.expires_at).toLocaleDateString():'长期有效'):'连接于 '+new Date(c.created_at).toLocaleDateString())+' · '+access+(scopes.includes('ai_history:read')?' · 可读取我的 AI 历史':'');card.dataset.access=scopes.includes('annotations:write')?'write':scopes.includes('annotations:read')?'read':'notes';state.className='connection-state';state.dataset.state=active(c)?'active':'inactive';state.textContent=active(c)?'已连接':c.revoked_at?'已撤销':'已过期';body.append(title,description);card.append(mark,body,state);
      if(active(c)){
        const button=document.createElement('button');button.type='button';button.className='quiet-button connection-revoke';button.textContent='撤销授权';
        button.onclick=async()=>{button.disabled=true;button.textContent='撤销中…';try{const r=await fetch('./api/connections',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:c.id}),signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error('revoke');await load();}catch{button.disabled=false;button.textContent='撤销授权';$('status').textContent='撤销失败，请重试';}};
        card.append(button);
      }
      root.append(card);
    }
  }catch{if(epoch===generation){$('status').textContent='加载失败，请重试';if(root.querySelector('.loading-spinner'))root.querySelector('.connection-empty').textContent='暂时无法读取';}}
  finally{if(epoch===generation){root.setAttribute('aria-busy','false');reload.disabled=false;}}
}
$('reload-connections').onclick=()=>void load();
void load();

$('new-connection').onsubmit = async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const input = new FormData(form);
  event.submitter.disabled = true;
  try {
    const response = await fetch('./api/connections', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: input.get('name'), scopes: input.getAll('scope') }),
      signal: AbortSignal.timeout(15000),
    });
    if (!response.ok) throw Error();
    const { token } = await response.json();
    $('connection-token').textContent = token;
    $('token-result').hidden = false;
    form.reset();
    await load();
  } catch {
    $('status').textContent = '创建连接失败，请重试';
  } finally {
    event.submitter.disabled = false;
  }
};
