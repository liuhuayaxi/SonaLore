// 雨课堂习题 panel on the course page: bind via dropdown, one-click sync,
// optional question browser. Talks only to /api/yuketang.
import {notifier} from './notifications.js?v=sonalore-rename-1';
import {createVisiblePoll} from './visible-poll.js';
import {esc, countsText, questionHtml, headerLine, bindView, currentCategory, hydrateImages, releaseImages} from './yuketang-render.js?v=sonalore-rename-1';

const $ = id => document.getElementById(id);
const STATUS = {running: '进行中', completed: '已完成', failed: '失败', login_required: '需要登录', interrupted: '已中断', partial: '部分完成'};
const KIND = {sync: '同步', login: '登录', transcribe: '图片转写', courses: '读取课程列表'};
const state = {category: '', status: null, courses: {courses: []}, rebinding: false, searchTimer: null, loaded: '', questionRequest: 0};
let bindRender = {category: '', mode: '', markup: ''};

async function api(path, body) {
  const options = body === undefined ? {cache: 'no-store', headers: {'X-SonaLore-Client': 'course-files'}} : {method: 'POST', headers: {'Content-Type': 'application/json', 'X-SonaLore-Client': 'course-files'}, body: JSON.stringify(body)};
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `请求失败（${response.status}）`);
  return data;
}

function setNotice(text, {error = false, login = false, loginLabel = '登录雨课堂'} = {}) {
  const node = $('ykt-notice');
  node.hidden = !text; node.classList.toggle('error', error);
  node.innerHTML = text ? `${esc(text)}${login ? ` <button class="ghost-button mini-button" type="button" data-ykt="login">${esc(loginLabel)}</button>` : ''}` : '';
}

function renderBind() {
  const view = bindView(state.status || {}, state.courses, state.rebinding);
  const area = $('ykt-bind');
  area.hidden = view.mode === 'hidden';
  let markup = '';
  if (view.mode === 'login') {
    markup = `<span class="muted">登录雨课堂后即可从课程列表中选择要绑定的课程。</span><button class="ui-button primary mini-button" type="button" data-ykt="login">登录雨课堂</button>${state.rebinding ? '<button class="ghost-button mini-button" type="button" data-ykt="cancel">取消</button>' : ''}`;
  } else if (view.mode === 'select') {
    markup = `<label class="sr-only" for="ykt-course">雨课堂课程</label><select id="ykt-course" class="ui-field">${view.options.map(option => `<option value="${esc(option.value)}" data-university="${esc(option.university)}"${option.value === view.selected ? ' selected' : ''}>${esc(option.label)}</option>`).join('')}</select><button class="ui-button primary mini-button" type="button" data-ykt="bind">绑定</button>${state.rebinding ? '<button class="ghost-button mini-button" type="button" data-ykt="cancel">取消</button>' : ''}<button class="ghost-button mini-button" type="button" data-ykt="courses" title="重新读取雨课堂课程列表">刷新列表</button>`;
  }
  // Status polling must not replace an unchanged, possibly focused binding
  // form. Preserve its draft even when the available course list is refreshed.
  if (bindRender.category === state.category && bindRender.mode === view.mode && bindRender.markup === markup) return;
  const previous = $('ykt-course');
  const keepDraft = bindRender.category === state.category && bindRender.mode === 'select' && view.mode === 'select';
  const selected = keepDraft ? previous?.value : null;
  const focused = keepDraft && document.activeElement === previous;
  area.innerHTML = markup;
  bindRender = {category: state.category, mode: view.mode, markup};
  const next = $('ykt-course');
  if (next && selected !== null && [...next.options].some(option => option.value === selected)) next.value = selected;
  if (focused) next?.focus({preventScroll: true});
}

function render() {
  const status = state.status || {};
  const job = status.job || {};
  const running = Boolean(status.running);
  const bound = (status.classrooms || []).length > 0;
  $('ykt-line').textContent = headerLine(status);
  $('ykt-rebind').hidden = !bound || state.rebinding;
  $('ykt-sync').hidden = !bound || running;
  $('ykt-stop').hidden = !running;
  $('ykt-more').hidden = !bound;
  for (const node of $('ykt-menu').querySelectorAll('button')) node.disabled = running;
  $('ykt-job').textContent = running ? `${KIND[job.kind] || '任务'}${job.message ? `：${job.message}` : '中…'}` : '';
  renderBind();
  const pending = (status.classrooms || []).flatMap(room => room.pending_activities || []);
  const log = job.log || [];
  $('ykt-details').hidden = !bound || (!pending.length && !log.length && !job.error);
  $('ykt-detailsSummary').textContent = `同步详情${pending.length ? ` · ${pending.length} 个活动待更新` : ''}`;
  $('ykt-pending').innerHTML = pending.map(item => `<li>${esc(item.title)}：${esc(item.reason || item.status)}</li>`).join('');
  $('ykt-log').textContent = log.join('\n');
  $('ykt-log').hidden = !log.length;
  $('ykt-browse').hidden = !bound || !(status.counts || {}).total;
  $('ykt-browseSummary').textContent = `浏览题目 · ${countsText(status.counts)}`;
  const needsLogin = job.status === 'login_required';
  if (!status.playwright) setNotice(`需要先安装 Playwright：${/Windows/.test(navigator.userAgent) ? 'uv pip install --python .venv\\Scripts\\python.exe' : '.venv/bin/pip install'} playwright`, {error: true});
  else if (!running && (status.auto_sync?.login_pending || []).includes(state.category)) setNotice('雨课堂登录已过期，登录后会自动同步新课次的习题。', {error: true, login: true, loginLabel: '扫码登录后自动同步'});
  else if (needsLogin) setNotice('雨课堂登录已过期或尚未登录。', {error: true, login: true});
  else if (!running && job.status === 'partial') setNotice('同步部分完成，有题目或图片读取失败，请查看同步详情后重试。', {error: true});
  else if (!running && job.status === 'failed' && job.error) setNotice(`${KIND[job.kind] || '任务'}失败：${job.error}`, {error: true});
  else setNotice('');
}

async function loadQuestions(force = false) {
  if (!state.category || $('ykt-browse').hidden || !$('ykt-browse').open) return;
  const category = state.category;
  const params = new URLSearchParams({category, q: $('ykt-search').value.trim(), source: $('ykt-source').value, limit: '300'});
  const key = params.toString();
  if (!force && state.loaded === key) return;
  const request = ++state.questionRequest;
  const current = () => request === state.questionRequest && category === state.category && category === currentCategory();
  try {
    const data = await api(`/api/yuketang/questions?${params}`);
    if (!current()) return;
    releaseImages($('ykt-questions'));
    $('ykt-questions').innerHTML = (data.questions || []).map(q => questionHtml(q)).join('') || '<p class="muted">没有符合条件的题目。</p>';
    state.loaded = key;
    await hydrateImages($('ykt-questions'));
  } catch (error) {
    if (!current()) return;
    state.loaded = '';
    releaseImages($('ykt-questions'));
    $('ykt-questions').innerHTML = `<p class="notice error">${esc(error.message)}</p>`;
  }
}

async function refresh() {
  const category = currentCategory();
  const section = $('yuketangSection');
  if (!category || category === '未分类') { state.questionRequest++; releaseImages($('ykt-questions')); state.loaded = ''; section.hidden = true; return; }
  section.hidden = false;
  if (category !== state.category) { state.questionRequest++; releaseImages($('ykt-questions')); $('ykt-questions').replaceChildren(); state.category = category; state.rebinding = false; state.loaded = ''; }
  const wasRunning = state.status?.running;
  const [status, courses] = await Promise.all([
    api(`/api/yuketang/status?category=${encodeURIComponent(category)}`),
    api(`/api/yuketang/courses?category=${encodeURIComponent(category)}`).catch(() => ({courses: []})),
  ]);
  if (category !== currentCategory()) return;
  state.status = status; state.courses = courses;
  notifier?.observeYuketang(status);
  render();
  await loadQuestions(Boolean(wasRunning && !status.running));
}

async function action(path, body = {}) {
  try { setNotice(''); await api(path, {category: state.category, ...body}); }
  catch (error) { setNotice(error.message, {error: true}); }
  await poll.refresh();
}

const poll = createVisiblePoll({run: refresh, delay: () => state.status?.running ? 2000 : 30000});

function init() {
  const section = $('yuketangSection');
  if (!section) return;
  section.addEventListener('click', event => {
    const button = event.target.closest('[data-ykt]');
    if (!button) return;
    const kind = button.dataset.ykt;
    if (button.closest('#ykt-menu')) $('ykt-more').open = false;
    if (kind === 'login') void action('/api/yuketang/login');
    else if (kind === 'courses') void action('/api/yuketang/courses/refresh');
    else if (kind === 'rebind') { state.rebinding = true; render(); }
    else if (kind === 'cancel') { state.rebinding = false; render(); }
    else if (kind === 'bind') {
      const select = $('ykt-course');
      const option = select?.selectedOptions[0];
      if (!option) return;
      state.rebinding = false;
      void action('/api/yuketang/bind', {classroom_id: option.value, university_id: option.dataset.university || null, name: option.textContent, replace: true});
    }
    else if (kind === 'sync') void action('/api/yuketang/sync', {transcribe: true});
    else if (kind === 'refresh-all') void action('/api/yuketang/sync', {refresh: true, transcribe: true});
    else if (kind === 'transcribe') void action('/api/yuketang/transcribe');
    else if (kind === 'stop') void action('/api/yuketang/stop');
    else if (kind === 'unbind') {
      const room = state.status?.classrooms?.[0];
      if (room && confirm('解除绑定不会删除已下载的题目，确定吗？')) void action('/api/yuketang/unbind', {classroom_id: room.classroom_id});
    }
  });
  $('ykt-search').addEventListener('input', () => { clearTimeout(state.searchTimer); state.searchTimer = setTimeout(() => loadQuestions(), 250); });
  $('ykt-source').addEventListener('change', () => loadQuestions());
  $('ykt-browse').addEventListener('toggle', () => loadQuestions());
  const courses = $('courses');
  if (courses) new MutationObserver(() => { if (currentCategory() !== state.category) void poll.refresh(); }).observe(courses, {subtree: true, attributes: true, attributeFilter: ['class'], childList: true});
  void poll.refresh().catch(error => setNotice(error.message, {error: true}));
}

if (typeof document !== 'undefined' && document.getElementById) {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
}
