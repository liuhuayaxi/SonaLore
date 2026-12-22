const $ = id => document.getElementById(id);
const channels = ['sonalore-userscript-v1', 'qwenasr-userscript-v1'];
const query = new URLSearchParams(location.search);
let channel = null;
let target = null, bridgeReady = false, running = false, finished = false;
let watchdog, slowNotice;
const timeText = seconds => {
  const total = Math.floor(Number(seconds) || 0);
  return `${String(Math.floor(total / 3600)).padStart(2,'0')}:${String(Math.floor(total / 60) % 60).padStart(2,'0')}:${String(total % 60).padStart(2,'0')}`;
};
function status(text, state = '') {
  $('launchStatus').textContent = text; $('launchStatus').dataset.state = state;
  if (state === 'error') {
    clearTimeout(slowNotice);
    $('launchHeading').textContent = '回放暂时未能打开';
    $('replayNotice').hidden = false;
  }
}
function showProgressLater() {
  clearTimeout(slowNotice);
  slowNotice = setTimeout(() => {
    if (finished) return;
    $('launchHeading').textContent = '正在打开学校回放';
    $('replayNotice').hidden = false;
  }, 2000);
}
function openLessonStart() {
  // Only a start-of-lesson link can be fulfilled without the seek bridge.
  if (target?.seconds !== 0 || target.kind === 'portal') return false;
  const url = new URL(target.url);
  const id = url.searchParams.get('NewID'), segment = url.searchParams.get('SegementID');
  if (url.origin !== 'https://njupt.smartclass.cn' || url.username || url.password
      || url.pathname !== '/PlayPages/Video.aspx' || !/^[a-f0-9]{32}$/i.test(id || '')
      || !/^[1-9][0-9]*$/.test(segment || '') || (query.has('video') && id !== query.get('video'))) return false;
  finished = true;
  location.replace(`${url.origin}${url.pathname}?NewID=${id}&SegementID=${segment}`);
  return true;
}
function watchNavigation(resuming) {
  clearTimeout(watchdog);
  watchdog = setTimeout(() => {
    if (!running || finished) return;
    running = false;
    if (!resuming && openLessonStart()) return;
    status('未收到学校页面的跳转响应，请重新检查并跳转。', 'error');
    $('retryReplay').hidden = false;
  }, resuming ? 95000 : 5000);
}
function launch() {
  if (!target || !bridgeReady || running || finished) return;
  running = true;
  $('replayNotice').hidden = true;
  $('bridgeInstall').hidden = true;
  $('retryReplay').hidden = true;
  status('正在检查浏览器中的南邮 Smart Class 登录…');
  showProgressLater();
  watchNavigation(false);
  window.postMessage({channel, type:'open', target, sameTab:true}, location.origin);
}
window.addEventListener('message', event => {
  if (finished || event.source !== window || event.origin !== location.origin || !channels.includes(event.data?.channel)) return;
  const message = event.data;
  if (channel && message.channel !== channel) return;
  if (message.type === 'ready') {
    // A legacy userscript would open a second tab and leave this one behind.
    if (!message.sameTab || bridgeReady) return;
    channel = message.channel;
    bridgeReady = true;
    if (message.resuming) {
      running = true;
      status('正在登录南邮 Smart Class…');
      showProgressLater();
      watchNavigation(true);
    }
    else launch();
  }
  if (message.type === 'progress' && running) status(message.text);
  if (message.type === 'result' && running) {
    clearTimeout(watchdog);
    running = false;
    if (message.ok) {
      finished = true;
    } else {
      const errorText = String(message.error || '回放未能打开，请重试');
      status(errorText.startsWith('Smart Class 加载超时')
        ? '学校播放器未完成加载。请点击“重新检查并跳转”；若仍失败，再检查校园网络。'
        : errorText, 'error');
      $('retryReplay').hidden = false;
      $('loginReplay').hidden = !message.needs_credentials;
    }
  }
});
$('retryReplay').addEventListener('click', () => { finished = false; if (target) launch(); else initialize(); });

async function initialize() {
  const portal = query.get('portal');
  const recording = query.get('recording');
  const video = query.get('video');
  const seconds = Number(query.get('seconds') || 0);
  if ((!recording && !video && !portal) || (video && !/^[a-f0-9]{32}$/i.test(video)) || !Number.isFinite(seconds) || seconds < 0 || seconds > 7200) {
    status('录音或时间无效，请从录音库重新跳转。', 'error'); return;
  }
  $('loginReplay').href = `/course/?returnTo=${encodeURIComponent(location.href)}`;
  if (video) { $('replayBack').href = '/course/'; $('replayBack').textContent = '‹ 返回课程回放'; }
  try {
    // A returning tab already has its target. Avoid queuing another school
    // lookup on the same platform lock needed by browser-login.
    if (!bridgeReady) {
      for (const supported of channels) window.postMessage({channel:supported, type:'probe'}, location.origin);
      await new Promise(resolve => setTimeout(resolve, 150));
    }
    if (running || finished) return;
    $('retryReplay').hidden = true;
    $('replayNotice').hidden = true;
    status('正在读取对应回放…');
    showProgressLater();
    if (portal) {
      const url = new URL(portal);
      if (url.origin !== 'https://njupt.smartclass.cn' || url.username || url.password
          || /(?:logout|signout|redirect|login)\.aspx$/i.test(url.pathname)
          || [...url.searchParams.keys()].some(key => /^(?:ticket|token|password|authKey)$/i.test(key))) {
        throw new Error('学校页面地址无效');
      }
      target = {kind:'portal', url:url.href};
      $('replayTitle').textContent = 'Smart Class 自动登录';
      $('replayBack').href = '/course/'; $('replayBack').textContent = '‹ 返回课程回放';
      $('officialReplay').href = url.href; $('officialReplay').hidden = false;
      launch();
    } else {
      const path = video ? `/course/api/replay-video-target?video=${encodeURIComponent(video)}`
        : `/api/recordings/${encodeURIComponent(recording)}/replay-target?seconds=${seconds}`;
      const response = await fetch(path, {cache:'no-store', signal:AbortSignal.timeout(45000)});
      const data = await response.json();
      if (running || finished) return;
      if (!response.ok) { $('loginReplay').hidden = response.status !== 401; $('retryReplay').hidden = false; }
      if (!response.ok) throw new Error(data.detail || '没有找到对应回放');
      target = data;
      $('replayTitle').textContent = target.source_title || target.recording_title;
      $('replayTime').textContent = video ? '从此节课的开头播放' : `录音 ${timeText(seconds)} → 此节回放 ${timeText(target.seconds)}`;
      $('officialReplay').href = target.url;
      $('officialReplay').hidden = false;
      launch();
    }
    for (let attempt = 0; attempt < 5 && !bridgeReady; attempt += 1) {
      for (const supported of channels) window.postMessage({channel:supported, type:'probe'}, location.origin);
      await new Promise(resolve => setTimeout(resolve, 300));
    }
    if (!bridgeReady && !openLessonStart()) {
      status('请安装或更新油猴跳转脚本，完成后刷新本页即可直接打开回放。', 'error');
      $('bridgeInstall').hidden = false;
    }
  } catch (error) {
    if (running || finished) return;
    $('retryReplay').hidden = false;
    status(error.name === 'TimeoutError' ? '读取学校回放超时，请重试。' : error.message, 'error');
  }
}
initialize();

$('copyReplayScript').addEventListener('click', async event => {
  const button = event.currentTarget;
  try {
    const response = await fetch('/course/replay-script.user.js', {cache:'no-store'});
    if (!response.ok) throw new Error('脚本暂时无法读取');
    await navigator.clipboard.writeText(await response.text());
    button.textContent = '已复制脚本';
  } catch (_) { status('请点击“安装油猴脚本”，或打开脚本源文件后手动复制。', 'error'); }
});
