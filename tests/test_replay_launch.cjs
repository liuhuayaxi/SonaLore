const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname,'../static/js/replay-launch.js'),'utf8')
  .replace('\ninitialize();','\nglobalThis.initializeReplay = initialize;');

const official = 'https://njupt.smartclass.cn/PlayPages/Video.aspx?NewID='+'a'.repeat(32)+'&SegementID=101';
async function environment(search, responseStatus = 200, capability = null, target = {url:official,seconds:0}) {
  const elements = new Map(), requests = [], messages = [], handlers = [];
  const timers = new Map(), navigations = [];
  const element = id => {
    if (!elements.has(id)) elements.set(id,{hidden:true,dataset:{},addEventListener(){}});
    return elements.get(id);
  };
  const ctx = {URL,URLSearchParams,AbortSignal,location:{search,href:'http://localhost:8765/course/replay'+search,origin:'http://localhost:8765',replace:url=>navigations.push(url)},
    document:{getElementById:element},window:{addEventListener(name,handler){if(name==='message')handlers.push(handler)},postMessage(message){messages.push(message)}},
    setTimeout(fn,ms){if(ms<1000)fn();else timers.set(ms,fn);return ms},clearTimeout:id=>timers.delete(id),
    fetch:async url=>{requests.push(url);return {ok:responseStatus===200,status:responseStatus,json:async()=>responseStatus===200 ?
      {...target,source_title:'课堂回放'} : {detail:'请登录'}};}};
  vm.createContext(ctx);vm.runInContext(source,ctx);
  const send=data=>handlers[0]({source:ctx.window,origin:ctx.location.origin,data:{channel:'qwenasr-userscript-v1',...data}});
  if (capability !== null) send({type:'ready',sameTab:!!capability,resuming:capability==='resuming'});
  await ctx.initializeReplay();
  return {element,requests,messages,navigations,send,timers};
}
async function main() {
  const video = await environment('?video='+'a'.repeat(32));
  assert.equal(video.requests[0],'/course/api/replay-video-target?video='+'a'.repeat(32));
  assert.equal(video.element('replayTime').textContent,'从此节课的开头播放');
  assert.equal(video.element('replayBack').href,'/course/');
  assert.deepEqual(video.navigations,[official]);
  video.send({type:'ready',sameTab:true});
  assert.ok(!video.messages.some(m=>m.type==='open'));
  const lower = await environment('?recording=lesson&seconds=2700');
  assert.deepEqual(lower.navigations,[official]);
  const recording = await environment('?recording=lesson&seconds=60',200,null,{url:official,seconds:60});
  assert.equal(recording.requests[0],'/api/recordings/lesson/replay-target?seconds=60');
  assert.deepEqual(recording.navigations,[]);
  assert.equal(recording.element('bridgeInstall').hidden,false);
  for (const url of [official.replace('njupt.smartclass.cn','other.test'),official.replace('101','0'),official.replace('a'.repeat(32),'b'.repeat(32))]) {
    const unsafe = await environment('?video='+'a'.repeat(32),200,null,{url,seconds:0});
    assert.deepEqual(unsafe.navigations,[]);
  }
  const invalid = await environment('?video=invalid');assert.equal(invalid.requests.length,0);
  const portal = await environment('?portal='+encodeURIComponent('https://njupt.smartclass.cn/UserSpace/CourseList.aspx'),200,true);
  assert.equal(portal.requests.length,0);
  assert.equal(portal.messages.find(m=>m.type==='open').target.kind,'portal');
  const wrongPortal = await environment('?portal='+encodeURIComponent('https://evil.test/'),200,true);
  assert.equal(wrongPortal.messages.filter(m=>m.type==='open').length,0);
  const expired = await environment('?video='+'a'.repeat(32),401);
  assert.equal(expired.element('loginReplay').hidden,false);
  assert.equal(expired.element('retryReplay').hidden,false);
  const direct=await environment('?recording=lesson&seconds=60',200,true,{url:official,seconds:60});
  assert.equal(direct.element('replayNotice').hidden,true);
  assert.equal(direct.messages.filter(message=>message.type==='open').length,1);
  assert.equal(direct.messages.find(message=>message.type==='open').sameTab,true);
  const legacy=await environment('?video='+'a'.repeat(32),200,false);
  assert.equal(legacy.messages.filter(message=>message.type==='open').length,0);
  assert.deepEqual(legacy.navigations,[official]);
  const stalled=await environment('?video='+'a'.repeat(32),200,true);
  assert.deepEqual(stalled.navigations,[]);
  stalled.timers.get(2000)();
  assert.equal(stalled.element('replayNotice').hidden,false);
  stalled.timers.get(5000)();
  assert.deepEqual(stalled.navigations,[official]);
  const login=await environment('?video='+'a'.repeat(32),200,'resuming');
  assert.deepEqual(login.requests,[]);
  assert.equal(login.timers.has(5000),false);
  login.send({type:'result',ok:false,needs_credentials:true,error:'登录失败'});
  assert.equal(login.timers.size,0);
  assert.deepEqual(login.navigations,[]);
  assert.equal(login.element('loginReplay').hidden,false);
  const html=fs.readFileSync(require('node:path').join(__dirname,'../static/replay-launch.html'),'utf8');
  assert.match(html,/<main[^>]+id="replayNotice"[^>]+hidden/);
  console.log('Replay launch: hidden redirect, same-tab handshake, legacy-script guard, recording/video targets and errors passed');
}
main().catch(error=>{console.error(error);process.exitCode=1});
