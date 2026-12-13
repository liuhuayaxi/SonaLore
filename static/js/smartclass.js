const $ = id => document.getElementById(id);
let currentGroups = [], courseVersion = '', catalogRevision = null, optionsLoaded = false;
let vgaEdited = false, importModeEdited = false;
const selectedLessonIds = new Set();
let busy = false, submitting = false, loadingCourse = '', loadSerial = 0;
let replayLoginSubmitted = false;
let sessionCheckInFlight = false, lastSessionCheck = 0;
let autoSessionPaused = false, cancellingConnection = false;
let refreshInFlight = null, refreshQueued = false, statusSignature = '', importsSignature = '', refreshFailed = false;
const DEFAULT_PROVIDERS = [
  {
    id: 'njupt_smartclass',
    name: '南邮智课 (SmartClass)',
    short_label: '南邮 SmartClass',
    kind: 'catalog',
    capabilities: {
      auth_type: 'password_saved_accounts',
      discovery_mode: 'semester_courses',
      import_modes: ['audio_asr_plus_vga', 'video_direct_no_asr', 'slides_only'],
      default_import_mode: 'audio_asr_plus_vga',
      supports_pending: true,
      supports_replay_jump: true,
    },
  },
  {
    id: 'bilibili',
    name: 'Bilibili 课程视频',
    short_label: 'Bilibili',
    kind: 'url_input',
    capabilities: {
      auth_type: 'optional_cookie',
      discovery_mode: 'url_or_id',
      import_modes: ['video_direct_no_asr', 'slides_only', 'audio_asr_plus_vga'],
      default_import_mode: 'video_direct_no_asr',
      supports_pending: false,
      supports_replay_jump: true,
    },
    url_input: {
      placeholder: '输入 BV 号、B 站视频链接或分 P 链接（如 BV1xx... 或 https://www.bilibili.com/video/BV...）',
      button_label: '解析视频与分 P',
    },
  },
];
const IMPORT_MODE_HINTS = {
  audio_asr_plus_vga: '先下载课堂音频并语音转写，课件覆盖不足时自动提取 VGA 画面补充。',
  video_direct_no_asr: '直接从视频采样稳定课件画面（类 VGA 模式）、运行 MinerU 识别并生成图文笔记，无需下载音频与语音转写。',
  slides_only: '仅从视频提取并过滤稳定课件画面，保存为 PDF 课件到课程资料库。',
};
let availableProviders = DEFAULT_PROVIDERS.map(p => ({...p}));
let activeProviderId = 'njupt_smartclass';
let providersLoaded = false, providersLoading = false;
try {
  const initialProvider = new URLSearchParams(location.search || '').get('provider');
  if (initialProvider) activeProviderId = initialProvider;
} catch (_) {}
function getActiveProvider() {
  return availableProviders.find(p => p.id === activeProviderId) || availableProviders[0] || DEFAULT_PROVIDERS[0];
}
function isUrlInputProvider(provider = getActiveProvider()) {
  return provider?.kind === 'url_input';
}
function isNjuptGroup(g) {
  const pid = g?.provider_id || activeProviderId;
  return pid === 'njupt_smartclass' && Boolean(g?.start && g.start.length >= 16);
}
function updateImportModeHint() {
  const mode = $('import-mode-select').value || 'audio_asr_plus_vga';
  $('import-mode-hint').textContent = IMPORT_MODE_HINTS[mode] || IMPORT_MODE_HINTS.audio_asr_plus_vga;
}
function renderProviderSwitcher() {
  const container = $('providerSwitcher');
  if (!container || typeof container.replaceChildren !== 'function') return;
  const buttons = availableProviders.map(p => {
    const btn = document.createElement('button');
    const active = p.id === activeProviderId;
    btn.type = 'button';
    btn.id = 'provider-tab-' + p.id;
    btn.className = 'provider-tab' + (active ? ' active' : '');
    btn.dataset.providerId = p.id;
    btn.setAttribute?.('aria-pressed', String(active));
    btn.textContent = p.name || p.short_label || p.id;
    btn.onclick = () => selectProvider(p.id);
    return btn;
  });
  container.replaceChildren(...buttons);
}
function applyProviderUI(provider = getActiveProvider()) {
  const urlMode = isUrlInputProvider(provider);
  const isBilibili = provider.id === 'bilibili';
  const authField = Array.isArray(provider.auth_fields) ? (provider.auth_fields[0] || {}) : {};
  $('catalogCourseControls').hidden = urlMode;
  $('urlInputControls').hidden = !urlMode;
  $('allowSingleRow').hidden = urlMode;
  $('discoveryHeading').textContent = urlMode ? (isBilibili ? '解析课程视频与分 P' : '解析课程视频链接') : '选择课程与课次';
  if (urlMode) {
    $('pendingPanel').hidden = true;
    const urlLabel = $('providerUrlLabel');
    if (urlLabel) urlLabel.textContent = provider.url_input?.label || (isBilibili ? '视频链接或 BV 号' : '视频链接或本地路径');
    $('provider-url-input').placeholder = provider.url_input?.placeholder
      || (isBilibili ? '输入 BV 号、B 站视频链接或分 P 链接（如 BV1xx... 或 https://www.bilibili.com/video/BV...）'
                     : '输入视频直链 (.mp4/.m3u8)、JSON 清单地址或本地视频路径');
    $('resolveProviderUrl').textContent = provider.url_input?.button_label || (isBilibili ? '解析视频与分 P' : '解析视频');
    const cookieHint = $('providerCookieHint');
    if (cookieHint) {
      cookieHint.textContent = isBilibili
        ? '公开课程视频可直接免登录解析与提取；配置 SESSDATA Cookie 可解锁 1080P 高清画质与 B 站 AI 字幕。'
        : '支持免登录直连解析；如站点需要登录态，可在下方填写访问 Cookie（可选）。';
    }
    const cookieLabel = $('providerCookieLabel');
    if (cookieLabel) {
      cookieLabel.textContent = isBilibili
        ? 'SESSDATA Cookie（可选，用于高清画质与 AI 字幕）'
        : (authField.label || '访问 Cookie（可选）');
    }
    $('provider-sessdata-input').placeholder = isBilibili
      ? '粘贴浏览器 bilibili.com 下的 SESSDATA 值（可选）'
      : (authField.placeholder || '粘贴站点 Cookie（如 SESSION=...; token=...）');
    $('saveProviderAuth').textContent = isBilibili ? '保存 SESSDATA' : '保存凭证';
  }
  renderProviderSwitcher();
  if (window.courseStatus || urlMode) {
    renderAccounts(window.courseStatus || {});
    renderStatusBanner(window.courseStatus || {});
  }
  updateSelection();
}
function renderStatusBanner(s = {}) {
  const provider = getActiveProvider();
  if (isUrlInputProvider(provider)) {
    $('identity').textContent = '';
    if (s.state === 'running') {
      $('state').textContent = s.message || '正在处理导入队列…';
      return;
    }
    const rawMsg = String(s.message || '');
    const isNjuptMsg = /南邮|统一身份认证/.test(rawMsg);
    if (s.queue?.remaining) {
      $('state').textContent = (!rawMsg || isNjuptMsg)
        ? `队列中有 ${s.queue.remaining} 项待处理，可点击继续队列或在下方查看原因`
        : rawMsg;
      return;
    }
    const pAuth = s.provider_auth?.[activeProviderId] || provider.auth || {};
    $('state').textContent = pAuth.message
      || `${provider.name || provider.short_label || '当前来源'}已就绪，粘贴视频链接即可解析导入`;
    return;
  }
  if (s.message) $('state').textContent = s.message;
  $('identity').textContent = s.identity?.name && s.authenticated ? '已连接：' + s.identity.name + ' · ' + s.term + ' 学期' : '';
}
function selectProvider(providerId, opts = {}) {
  const target = availableProviders.find(p => p.id === providerId)
    || (!providersLoaded ? DEFAULT_PROVIDERS.find(p => p.id === providerId) : null)
    || availableProviders[0];
  if (!target) {
    renderProviderSwitcher();
    return null;
  }
  const changed = target.id !== activeProviderId;
  activeProviderId = target.id;
  const defaultMode = target.capabilities?.default_import_mode || (target.id === 'bilibili' ? 'video_direct_no_asr' : 'audio_asr_plus_vga');
  if (target.id === 'bilibili' || target.kind === 'url_input') {
    $('import-mode-select').value = defaultMode;
  } else if (changed && !importModeEdited) {
    $('import-mode-select').value = defaultMode;
  } else if (!$('import-mode-select').value) {
    $('import-mode-select').value = defaultMode;
  }
  updateImportModeHint();
  if (changed && !opts.preserveLessons) {
    clearLessons();
    notice();
  }
  applyProviderUI(target);
  try {
    if (globalThis.history?.replaceState && location?.href) {
      const u = new URL(location.href, location.origin);
      if (activeProviderId === 'njupt_smartclass') u.searchParams.delete('provider');
      else u.searchParams.set('provider', activeProviderId);
      globalThis.history.replaceState(null, '', u);
    }
  } catch (_) {}
  if (changed && !isUrlInputProvider(target) && $('courses').value && !loadingCourse) {
    void loadLessons();
  }
  return target;
}
const switchProvider = selectProvider;
function mergeProviders(remoteList) {
  if (!Array.isArray(remoteList)) return availableProviders;
  const defaultsById = new Map(DEFAULT_PROVIDERS.map(def => [def.id, def]));
  const next = [];
  const seen = new Set();
  for (const item of remoteList) {
    if (!item || typeof item.id !== 'string' || !item.id || seen.has(item.id)) continue;
    seen.add(item.id);
    const def = defaultsById.get(item.id) || {};
    next.push({
      ...def,
      ...item,
      capabilities: {...(def.capabilities || {}), ...(item.capabilities || {})},
    });
  }
  availableProviders = next;
  return availableProviders;
}
async function loadProviders() {
  if (providersLoading) return availableProviders;
  providersLoading = true;
  try {
    const r = await fetch('/api/providers', {cache: 'no-store', signal: globalThis.AbortSignal?.timeout?.(10000)});
    if (r?.ok) {
      const data = await r.json().catch(() => null);
      const list = Array.isArray(data) ? data : (Array.isArray(data?.providers) ? data.providers : null);
      if (Array.isArray(list)) mergeProviders(list);
      providersLoaded = true;
    }
  } catch (_) {
    // Graceful fallback to DEFAULT_PROVIDERS when endpoint is not ready.
  } finally {
    providersLoading = false;
    selectProvider(activeProviderId, {preserveLessons: true});
  }
  return availableProviders;
}
function notice(message = '', kind = 'error') { $('notice').textContent = message; $('notice').dataset.kind = kind; }
function courseTimingText(metrics) {
  const seconds = key => {
    const value = metrics[key];
    const observedZero = key === 'first_text_seconds' || metrics.asr_timing_observations?.[key] > 0;
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 && (value > 0 || observedZero)
      ? value.toFixed(1) + ' 秒' : '未记录';
  };
  return '首段文字 ' + seconds('first_text_seconds') + ' · 已完成片段累计：ASR 排队 '
    + seconds('asr_queue_seconds') + ' · 纯推理 ' + seconds('asr_inference_seconds')
    + ' · 模型加载 ' + seconds('asr_load_seconds');
}
function pendingReplayURL() {
  const value = new URLSearchParams(location.search).get('returnTo');
  if (!value) return null;
  try {
    const target = new URL(value, location.origin);
    if (target.origin === location.origin && target.pathname === '/course/replay'
        && !target.username && !target.password) return target;
  } catch (_) {}
  return null;
}
function continuePendingReplay(status) {
  const target = pendingReplayURL();
  if (!target || !replayLoginSubmitted || !status.identity || !status.authenticated
      || (loginTarget && status.active_account !== loginTarget)
      || ['checking','error'].includes(status.session_check)) return;
  location.replace(target.href);
  return true;
}
async function post(path, body) {
  const r = await fetch(path, {
    method: 'POST', headers: {'Content-Type':'application/json','X-SonaLore-Client':'smartclass'},
    body: JSON.stringify(body || {}), signal: globalThis.AbortSignal?.timeout?.(15000)
  });
  const value = await r.json().catch(() => null);
  if (!value) throw Error('回放导入服务暂时无法响应，请重试。');
  if (!r.ok) throw Error(typeof value.detail === 'string' ? value.detail : '提交失败');
  return value;
}
function updateSelection() {
  const count = selectedLessonIds.size;
  const urlMode = isUrlInputProvider();
  $('import').disabled = busy || submitting || !!loadingCourse || !count;
  $('import').textContent = urlMode
    ? (count ? `导入 ${count} 个选中课次` : '导入选中课次')
    : (count ? `将 ${count} 个选中课次加入队列` : '将选中课次加入队列');
  $('loadLessons').disabled = busy || !!loadingCourse || !$('courses').value;
  $('resolveProviderUrl').disabled = busy || submitting || !!loadingCourse;
  const message = count ? `已选择 ${count} 个课次` : (urlMode ? '勾选分 P 后即可导入；右侧按钮可打开原视频。' : '勾选课次后加入队列；右侧按钮可直接打开回放。');
  if ($('selectionStatus').textContent !== message) $('selectionStatus').textContent = message;
}
function clearLessons() {
  loadSerial++;
  loadingCourse = '';
  currentGroups = [];
  selectedLessonIds.clear();
  $('lessons').replaceChildren();
  $('lessonsStatus').hidden = true;
  updateSelection();
}
function renderLessonStatus(row, state) {
  const badge = row.querySelector('.lesson-badge');
  badge.textContent = state?.label || '';
  badge.hidden = !state?.label;
  badge.dataset.state = state?.state || 'new';
  badge.title = state?.detail || '';
  const detail = row.querySelector('.lesson-import-detail');
  detail.textContent = state?.detail || '';
  detail.hidden = !state?.label || (state.state === 'completed' && !state.vga_ready && !state.warnings?.length);
}
function updateLessonStatuses(statuses) {
  for (const group of currentGroups) {
    if (statuses[group.id]) group.import_status = statuses[group.id];
  }
  for (const row of $('lessons').querySelectorAll('.lesson')) {
    renderLessonStatus(row, currentGroups.find(group => group.id === row.dataset.group)?.import_status);
  }
}
function renderLessons() {
  const available = new Set(currentGroups.filter(g => !isNjuptGroup(g) || g.videos.length !== 1 || $('allowSingle').checked).map(g => g.id));
  for (const id of selectedLessonIds) if (!available.has(id)) selectedLessonIds.delete(id);
  $('lessons').replaceChildren();
  for (const g of currentGroups) {
    const njupt = isNjuptGroup(g);
    const videos = Array.isArray(g.videos) ? g.videos : [];
    const periods = (g.periods || []).filter(Boolean);
    const row = document.createElement('div'), choice = document.createElement('label');
    row.className = 'lesson'; row.dataset.group = g.id;
    choice.className = 'lesson-choice';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox'; checkbox.value = g.id;
    checkbox.disabled = njupt && videos.length === 1 && !$('allowSingle').checked;
    checkbox.checked = selectedLessonIds.has(g.id);
    checkbox.onchange = () => {
      if (checkbox.checked) selectedLessonIds.add(g.id);
      else selectedLessonIds.delete(g.id);
      updateSelection();
    };
    const text = document.createElement('div'), title = document.createElement('strong'), detail = document.createElement('small');
    if (njupt) {
      title.textContent = g.course_name + ' · ' + g.date + ' ' + g.start.slice(11,16) + '–' + g.stop.slice(11,16);
      detail.textContent = videos.length === 2
        ? `${periods.length === 2 ? '第 ' + periods.join('、') + ' 节' : '两节回放'} · 合计约 ${Math.round(g.duration / 60)} 分钟 → 一份笔记`
        : `${periods[0] ? '第 ' + periods[0] + ' 节' : '单节回放'} · 暂无相邻回放配对`;
    } else {
      title.textContent = g.title || (g.course_name + (g.part ? ' · ' + g.part : '')) || g.id;
      const mins = g.duration ? `约 ${Math.max(1, Math.round(g.duration / 60))} 分钟` : '';
      const ep = g.page ? `P${g.page}${g.part ? ' ' + g.part : ''}` : periods.join('、');
      detail.textContent = [ep, mins, g.teacher ? `UP主：${g.teacher}` : '', g.date || '', g.bvid || ''].filter(Boolean).join(' · ') || '课程视频';
    }
    const heading = document.createElement('div'), badge = document.createElement('span');
    heading.className = 'lesson-heading'; badge.className = 'lesson-badge';
    const importDetail = document.createElement('small'); importDetail.className = 'lesson-import-detail';
    heading.append(title, badge); text.append(heading, detail, importDetail);
    choice.append(checkbox, text); row.append(choice);
    const replays = document.createElement('div'); replays.className = 'lesson-replays';
    if (njupt) {
      for (const [index, video] of videos.entries()) {
        const link = document.createElement('a');
        link.className = 'ui-button lesson-replay';
        link.textContent = videos.length === 2 ? (index === 0 ? '上半节回放' : '下半节回放') : '课程回放';
        link.href = '/course/replay?' + new URLSearchParams({video:video.NewID});
        link.target = '_blank'; link.rel = 'noopener noreferrer';
        link.title = periods[index] ? `打开第 ${periods[index]} 节学校回放` : '打开学校回放';
        replays.append(link);
      }
    } else if (g.replay_url || g.bvid || videos.length) {
      const link = document.createElement('a');
      link.className = 'ui-button lesson-replay';
      link.textContent = '原视频';
      link.href = g.replay_url || (g.bvid ? `https://www.bilibili.com/video/${g.bvid}${g.page ? '?p=' + g.page : ''}` : ('/course/replay?' + new URLSearchParams({video: videos[0]?.NewID || g.id})));
      link.target = '_blank'; link.rel = 'noopener noreferrer';
      link.title = '打开原视频页面';
      replays.append(link);
    }
    row.append(replays); renderLessonStatus(row, g.import_status); $('lessons').append(row);
  }
  if (!currentGroups.length) $('lessons').textContent = isUrlInputProvider() ? '输入视频链接或 BV 号并点击“解析视频与分 P”。' : '此课程暂无可用回放。';
  updateSelection();
}
async function resolveProviderUrl() {
  const query = ($('provider-url-input').value || '').trim();
  const category = ($('provider-category-input').value || '').trim();
  if (!query) {
    notice('请输入 BV 号或视频链接');
    $('provider-url-input').focus?.();
    return [];
  }
  const serial = ++loadSerial;
  loadingCourse = query;
  $('lessonsStatus').textContent = '正在解析视频与分 P 列表…';
  $('lessonsStatus').hidden = false;
  updateSelection(); notice();
  try {
    const result = await post('/api/resolve-url', {
      provider_id: activeProviderId,
      query,
      category: category || undefined,
    });
    if (serial !== loadSerial) return currentGroups;
    const groups = Array.isArray(result) ? result : (result.groups || result.lessons || []);
    currentGroups = groups;
    selectedLessonIds.clear();
    for (const g of currentGroups) {
      if (g.selected || currentGroups.length === 1) selectedLessonIds.add(g.id);
    }
    if (!$('provider-category-input').value && currentGroups[0]?.course_name) {
      $('provider-category-input').value = currentGroups[0].course_name;
    }
    renderLessons();
    $('lessonsStatus').hidden = true;
    return currentGroups;
  } catch (e) {
    if (serial === loadSerial) {
      $('lessonsStatus').textContent = e.message;
      notice(e.message);
    }
    return [];
  } finally {
    if (serial === loadSerial) { loadingCourse = ''; updateSelection(); }
  }
}
async function loadLessons() {
  const key = $('courses').value;
  if (!key) return;
  const serial = ++loadSerial;
  loadingCourse = key;
  $('lessonsStatus').textContent = '正在获取回放列表…';
  $('lessonsStatus').hidden = false;
  updateSelection(); notice();
  try {
    const lp = new URLSearchParams({course: key});
    if (activeProviderId && activeProviderId !== 'njupt_smartclass') lp.set('provider_id', activeProviderId);
    const response = await fetch('/api/lessons?' + lp.toString(),
      {signal: globalThis.AbortSignal?.timeout?.(35000)});
    const result = await response.json();
    if (serial !== loadSerial) return;
    if (!response.ok) throw Error(result.detail);
    currentGroups = result.groups;
    renderLessons();
    $('lessonsStatus').hidden = true;
  } catch (e) {
    if (serial === loadSerial) {
      $('lessonsStatus').textContent = currentGroups.length
        ? `刷新回放失败，当前列表和选择已保留：${e.message}` : e.message;
    }
  } finally {
    if (serial === loadSerial) { loadingCourse = ''; updateSelection(); }
  }
}
function lastCourseKey() {
  return 'smartclass.lastCourse.' + (window.courseStatus?.active_account || '');
}
function renderCourseState(s) {
  if (Array.isArray(s.providers) && s.providers.length) {
    mergeProviders(s.providers);
    renderProviderSwitcher();
  }
  if (isUrlInputProvider()) $('pendingPanel').hidden = true;
  busy = ['connecting','syncing'].includes(s.state);
  $('refresh').disabled = busy || !s.identity;
  $('courses').disabled = busy && !s.courses.length;
  $('cancelConnection').hidden = !busy && s.session_check !== 'checking';
  $('cancelConnection').disabled = cancellingConnection;
  $('stop').hidden = s.state !== 'running';
  $('resumeQueue').hidden = busy || s.state === 'running' || !(s.queue?.remaining);
  $('resumeQueue').disabled = !s.identity && !isUrlInputProvider();
  const version = JSON.stringify(s.courses.map(c => [c.key, c.CourseName, c.TeacherName, c.ClassID, c.VideoTotal]));
  if (version !== courseVersion) {
    courseVersion = version;
    const selected = $('courses').value;
    const retained = s.courses.some(c => c.key === selected);
    if (!retained && !isUrlInputProvider()) clearLessons();
    $('courses').replaceChildren(new Option('选择课程…', ''));
    for (const c of s.courses) {
      const duplicate = s.courses.filter(v => v.CourseName === c.CourseName && v.TeacherName === c.TeacherName).length > 1;
      const label = c.CourseName + ' · ' + (c.TeacherName || '暂无主讲') + ' · ' + c.VideoTotal + ' 节'
        + (duplicate ? ' · 教学班 ' + c.ClassID : '');
      $('courses').add(new Option(label, c.key));
    }
    if (retained) {
      $('courses').value = selected;
    } else if (!isUrlInputProvider()) {
      let last = '';
      try {
        last = localStorage.getItem(lastCourseKey()) || '';
        const legacy = localStorage.getItem('smartclass.lastCourse');
        if (!last && legacy && s.active_account && s.courses.some(c => c.key === legacy)) {
          last = legacy;
          localStorage.setItem(lastCourseKey(), last);
          localStorage.removeItem('smartclass.lastCourse');
        }
      } catch {}
      if (last && s.courses.some(c => c.key === last)) { $('courses').value = last; if (!loadingCourse) loadLessons(); }
    }
  }
  if (s.course_revision !== catalogRevision && !busy) {
    catalogRevision = s.course_revision;
    if (!isUrlInputProvider() && $('courses').value && !loadingCourse) loadLessons();
  }
  if (!optionsLoaded && !vgaEdited && s.options) $('vgaExtract').checked = s.options.vga_extract === true;
  if (!optionsLoaded && !importModeEdited && s.options?.import_mode && !isUrlInputProvider()) {
    $('import-mode-select').value = s.options.import_mode;
    updateImportModeHint();
  }
  if (!optionsLoaded && s.options.summary_provider) {
    const p = s.options.summary_provider;
    $('summaryBase').value = p.base_url || '';
    $('summaryModel').value = p.model || '';
    $('generateSummary').checked = s.options.generate_summary !== false;
    $('aiCorrection').checked = s.options.ai_correction !== false;
    const correction = s.options.correction_provider || p;
    $('correctionBase').value = correction.base_url || '';
    $('correctionModel').value = correction.model || '';
    optionsLoaded = true;
  }
  const importsVersion = (s.imports || s.queue?.items) ? JSON.stringify([s.imports || [], s.queue?.items || []]) : '';
  if (importsVersion !== importsSignature && typeof document.createElement === 'function') {
    importsSignature = importsVersion;
    $('result').replaceChildren?.();
    const activeImports = (s.imports || []).filter(j => ['running', 'queued'].includes(j.state));
    const activeIds = new Set(activeImports.map(j => j.id));
    const failedQueueItems = (s.queue?.items || []).filter(
      item => ['interrupted', 'paused', 'error'].includes(item.state) && !activeIds.has(item.id)
    );
    if (!activeImports.length && !failedQueueItems.length) {
      const empty = document.createElement('p'); empty.className = 'muted';
      empty.textContent = '暂无运行任务'; $('result').append(empty);
    }
    for (const j of activeImports) {
      const box = document.createElement('div'); box.className = 'job';
      const head = document.createElement('div'); head.className = 'job-head';
      const title = document.createElement('strong'), badge = document.createElement('span'), message = document.createElement('p');
      title.textContent = j.title; badge.className = 'job-percent'; badge.textContent = j.state === 'queued' ? '排队中' : Math.round(Number(j.progress) || 0) + '%';
      message.textContent = j.message; head.append(title, badge); box.append(head, message);
      if (j.warnings?.length) { const warning = document.createElement('p'); warning.textContent = j.warnings.join('；'); box.append(warning); }
      if (j.metrics?.first_text_seconds != null) {
        const timing = document.createElement('p'); timing.textContent = courseTimingText(j.metrics);
        timing.title = '累计时间仅包含已保存的转写片段，不代表整个任务耗时；当前片段和失败重试不计入。';
        box.append(timing);
      }
      if (j.ai_errors) { const warning = document.createElement('p'); warning.textContent = j.ai_errors + ' 段精修未完成，原文已保留，可在顶部任务中心重试'; box.append(warning); }
      if (j.state === 'running') {
        const meter = document.createElement('progress'); meter.className = 'overall-progress'; meter.max = 100; meter.value = j.progress || 0; meter.setAttribute('aria-label', '课次总体进度'); box.append(meter);
      }
      if (j.state === 'running' && j.phases && Object.keys(j.phases).length) {
        const phases = document.createElement('div'); phases.className = 'phase-list';
        const phaseKeys = j.phases.asr ? ['download','asr','correction','summary'] : Object.keys(j.phases);
        for (const key of phaseKeys) {
          const phase = j.phases[key]; if (!phase) continue;
          const row = document.createElement('div'); row.className = 'phase-row'; row.dataset.state = phase.state || 'pending';
          const phaseHead = document.createElement('div'); phaseHead.className = 'phase-head';
          const label = document.createElement('b'), value = document.createElement('span');
          const percent = Math.max(0, Math.min(100, Number(phase.percent) || 0));
          label.textContent = phase.label || key; value.textContent = Math.round(percent) + '%'; phaseHead.append(label, value);
          const track = document.createElement('div'); track.className = 'phase-track'; track.setAttribute('role', 'progressbar'); track.setAttribute('aria-valuemin', '0'); track.setAttribute('aria-valuemax', '100'); track.setAttribute('aria-valuenow', String(Math.round(percent)));
          const fill = document.createElement('i'); fill.style.width = percent + '%'; track.append(fill);
          const detail = document.createElement('small'); detail.className = 'phase-detail'; detail.textContent = phase.detail || '等待开始';
          row.append(phaseHead, track, detail); phases.append(row);
        }
        box.append(phases);
      }
      $('result').append(box);
    }
    for (const item of failedQueueItems) {
      const box = document.createElement('div'); box.className = 'job';
      const head = document.createElement('div'); head.className = 'job-head';
      const title = document.createElement('strong'), badge = document.createElement('span'), message = document.createElement('p');
      title.textContent = item.title || item.id;
      badge.className = 'job-percent';
      badge.textContent = item.state === 'paused' ? '已暂停' : '已中断';
      message.textContent = item.message || (item.state === 'paused' ? '队列已暂停，可继续已保存进度' : '导入失败或中断，可重试或移出队列');
      head.append(title, badge);
      const actions = document.createElement('div'); actions.className = 'account-actions';
      const retryBtn = document.createElement('button'); retryBtn.type = 'button'; retryBtn.className = 'ui-button secondary'; retryBtn.textContent = '重试';
      retryBtn.onclick = async () => {
        try { await post('/api/resume?lesson_id=' + encodeURIComponent(item.id)); await refresh(); }
        catch (e) { notice(e.message); }
      };
      const removeBtn = document.createElement('button'); removeBtn.type = 'button'; removeBtn.className = 'ui-button secondary'; removeBtn.textContent = '移出队列';
      removeBtn.onclick = async () => {
        try { await post('/api/queue/remove', {ids: [item.id]}); await refresh(); }
        catch (e) { notice(e.message); }
      };
      actions.append(retryBtn, removeBtn);
      box.append(head, message, actions);
      $('result').append(box);
    }
    const completedImports = (s.imports || []).filter(item => item.state === 'completed' && item.record_id).slice(-5).reverse();
    if (completedImports.length) {
      const heading = document.createElement('h3'); heading.textContent = '最近入库 · 课堂记录'; $('result').append(heading);
      for (const item of completedImports) {
        const link = document.createElement('a'); link.className = 'ui-button';
        link.href = '/library?' + new URLSearchParams({recording: item.record_id});
        link.textContent = `${item.title || '课堂记录'} · 阅读原文 / 打开课堂笔记`;
        $('result').append(link);
      }
    }
  }
  if (!isUrlInputProvider() && s.lesson_course === $('courses').value) updateLessonStatuses(s.lesson_statuses || {});
  updateSelection();
}
let editingAccount = false, loginTarget = '', accountVersion = '';
function renderAccounts(s = {}) {
  if (isUrlInputProvider()) {
    const provider = getActiveProvider();
    $('accountLabel').textContent = (provider.short_label || provider.name || '视频来源') + ' 账号凭证（可选）';
    $('savedAccountControls').hidden = true;
    $('login').hidden = true;
    $('accountFeedback').hidden = true;
    $('providerCookieSection').hidden = false;
    const pAuth = s.provider_auth?.[activeProviderId] || provider.auth || {};
    const hasCookie = Boolean(pAuth.authenticated || pAuth.credentials_saved);
    $('connectedAccount').hidden = false;
    $('connectedAccount').textContent = hasCookie
      ? (provider.id === 'bilibili' ? '已配置 SESSDATA Cookie' : '已配置访问凭证')
      : '免登录直连模式';
    return;
  }
  $('accountLabel').textContent = '统一身份认证';
  $('providerCookieSection').hidden = true;
  const accounts = s.saved_accounts || [];
  const list = $('savedAccount');
  const version = JSON.stringify([accounts, s.active_account, s.preferred_account]);
  if (version !== accountVersion) {
    const previous = list.value;
    const changed = s.active_account !== window.courseStatus?.active_account;
    const desired = (changed ? s.active_account : previous) || s.preferred_account;
    list.replaceChildren(...accounts.map(a => new Option(a.name ? a.name + ' · ' + a.username : a.username, a.username)));
    if (accounts.some(a => a.username === desired)) list.value = desired;
    accountVersion = version;
  }
  if (loginTarget && s.authenticated && s.active_account === loginTarget && !['checking','error'].includes(s.session_check)) {
    editingAccount = false; loginTarget = '';
  }
  $('savedAccountControls').hidden = !accounts.length;
  $('login').hidden = !!accounts.length && !editingAccount;
  $('cancelAccount').hidden = !accounts.length;
  const connected = s.authenticated && s.identity;
  $('connectedAccount').hidden = !connected;
  $('connectedAccount').textContent = connected ? '已连接 · ' + (s.identity.name || s.active_account) : '';
  const working = ['connecting','syncing','running'].includes(s.state) || s.session_check === 'checking';
  const error = !!loginTarget && s.state === 'error';
  const feedback = error ? s.message : s.state === 'running' ? '正在入库，完成或暂停后可切换账号。' :
    s.state === 'connecting' ? '正在验证账号…' : s.state === 'syncing' ? '正在同步课程…' : '';
  $('accountFeedback').textContent = feedback;
  $('accountFeedback').hidden = !feedback;
  $('accountFeedback').dataset.error = String(error);
  for (const id of ['connect','reconnect','savedAccount','editAccount','addAccount','forgetAccount']) $(id).disabled = working;
  $('reconnect').textContent = connected && list.value === s.active_account ? '重新登录' : connected ? '切换账号' : '登录';
  $('connect').textContent = $('save').checked ? '保存并登录' : '仅本次登录';
}
function openAccountEditor(username) {
  editingAccount = true; loginTarget = '';
  $('accountFeedback').hidden = true;
  $('login').hidden = false;
  $('username').value = username;
  $('password').value = '';
  $('save').checked = true;
  $('connect').textContent = '保存并登录';
  $(username ? 'password' : 'username').focus();
}
$('savedAccount').onchange = () => {
  editingAccount = false; loginTarget = ''; $('password').value = '';
  renderAccounts(window.courseStatus);
};
$('addAccount').onclick = () => openAccountEditor('');
$('editAccount').onclick = () => openAccountEditor($('savedAccount').value);
$('cancelAccount').onclick = () => {
  editingAccount = false; loginTarget = ''; $('password').value = '';
  renderAccounts(window.courseStatus); $('addAccount').focus();
};
$('save').onchange = () => { $('connect').textContent = $('save').checked ? '保存并登录' : '仅本次登录'; };
$('forgetAccount').onclick = async () => {
  const username = $('savedAccount').value;
  if (!username || !window.confirm('从本机移除 ' + username + ' 保存的账号和密码？')) return;
  try {
    await post('/api/accounts/forget', {username});
    editingAccount = false; $('username').value = ''; $('password').value = '';
    await refresh();
  } catch (error) { notice(error.message); }
};
$('saveProviderAuth').onclick = async () => {
  const provider = getActiveProvider();
  const isBilibili = provider.id === 'bilibili';
  const sessdata = ($('provider-sessdata-input').value || '').trim();
  if (!sessdata) { notice(isBilibili ? '请输入要保存的 SESSDATA 值' : '请输入要保存的访问凭证或 Cookie'); return; }
  notice();
  try {
    await post('/api/connect', {
      provider_id: activeProviderId,
      sessdata,
      cookie: sessdata,
      username: activeProviderId + '_cookie',
      password: sessdata,
      save: true,
    });
    provider.auth = {...(provider.auth || {}), authenticated: true, credentials_saved: true};
    $('provider-sessdata-input').value = '';
    notice(isBilibili ? '已保存 SESSDATA 凭证' : '已保存访问凭证', 'success');
    renderAccounts(window.courseStatus || {});
  } catch (e) { notice(e.message); }
};
$('clearProviderAuth').onclick = async () => {
  notice();
  try {
    await post('/api/accounts/forget', {provider_id: activeProviderId, username: activeProviderId + '_cookie'});
    const provider = getActiveProvider();
    provider.auth = {...(provider.auth || {}), authenticated: false, credentials_saved: false};
    $('provider-sessdata-input').value = '';
    notice('已清除凭证，恢复免登录模式', 'success');
    renderAccounts(window.courseStatus || {});
  } catch (e) { notice(e.message); }
};
$('resolveProviderUrl').onclick = () => { void resolveProviderUrl(); };
$('provider-url-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); void resolveProviderUrl(); }
});
for (const provider of DEFAULT_PROVIDERS) {
  $('provider-tab-' + provider.id).onclick = () => selectProvider(provider.id);
}
async function refresh() {
  if (refreshInFlight) { refreshQueued = true; return refreshInFlight; }
  window.clearTimeout(refreshTimer);
  refreshInFlight = (async () => {
    try {
      const course = $('courses').value;
      const sp = new URLSearchParams();
      if (course) sp.set('course', course);
      if (activeProviderId && activeProviderId !== 'njupt_smartclass') sp.set('provider_id', activeProviderId);
      const qs = sp.toString();
      const r = await fetch('/api/status' + (qs ? '?' + qs : ''),
        {cache: 'no-store', signal: globalThis.AbortSignal?.timeout?.(15000)}), s = await r.json();
      if (!r.ok) throw Error('无法读取课程状态');
      if (course !== $('courses').value) { refreshQueued = true; return; }
      refreshFailed = false;
      if (s.service === 'courses' && !providersLoaded && !providersLoading) void loadProviders();
      if (continuePendingReplay(s)) return;
      const signature = JSON.stringify([course, s]);
      if (signature === statusSignature) return;
      statusSignature = signature;
      renderStatusBanner(s);
      renderAccounts(s);
      if (!isUrlInputProvider() && window.courseStatus && window.courseStatus.active_account !== s.active_account) {
        clearLessons();
        $('courses').value = '';
        courseVersion = '';
      }
      window.courseStatus = s;
      window.dispatchEvent(new Event('smartclass-status'));
      import('/static/js/notifications.js?v=sonalore-rename-1').then(m => m.notifier?.observeImports(s.imports)).catch(() => {});
      renderCourseState(s);
    } catch {
      refreshFailed = true; statusSignature = ''; busy = false;
      $('state').textContent = '本机服务已停止或连接中断，请启动 SonaLore 后重试';
      $('connect').disabled = $('reconnect').disabled = false;
      $('courses').disabled = false;
      $('cancelConnection').hidden = true;
      updateSelection();
    }
  })().finally(() => {
    refreshInFlight = null;
    if (refreshQueued && !document.hidden) { refreshQueued = false; void refresh(); }
    else { refreshQueued = false; scheduleRefresh(); }
  });
  return refreshInFlight;
}
async function checkSession() {
  if (isUrlInputProvider() && !pendingReplayURL()) return;
  if (autoSessionPaused || sessionCheckInFlight || Date.now() - lastSessionCheck < 60000) return;
  sessionCheckInFlight = true;
  lastSessionCheck = Date.now();
  try {
    await post('/api/ensure-session', {replay_only:!!pendingReplayURL()});
    replayLoginSubmitted = true;
    await refresh();
  } catch (error) { notice(error.message); }
  finally { sessionCheckInFlight = false; }
}
$('login').addEventListener('submit', async e => {
  autoSessionPaused = false;
  e.preventDefault(); notice();
  try {
    const connectPayload = {username:$('username').value,password:$('password').value,save:$('save').checked,
      replay_only:!!pendingReplayURL()};
    if (activeProviderId && activeProviderId !== 'njupt_smartclass') connectPayload.provider_id = activeProviderId;
    await post('/api/connect', connectPayload);
    replayLoginSubmitted = true;
    loginTarget = $('username').value.trim();
    $('password').value = ''; await refresh();
  } catch (e) { notice(e.message); }
});
$('reconnect').onclick = async () => {
  autoSessionPaused = false;
  notice();
  try { await post('/api/reconnect', {username:$('savedAccount').value || undefined, replay_only:!!pendingReplayURL()});
    loginTarget = $('savedAccount').value; replayLoginSubmitted = true; await refresh(); } catch (e) { notice(e.message); }
};
$('resumeQueue').onclick = async () => { try { await post('/api/resume'); await refresh(); } catch (e) { notice(e.message); } };
$('courses').onchange = () => { clearLessons(); try { localStorage.setItem(lastCourseKey(), $('courses').value); } catch {} if ($('courses').value) loadLessons(); };
$('loadLessons').onclick = loadLessons;
$('allowSingle').onchange = renderLessons;
$('refresh').onclick = async () => {
  autoSessionPaused = false;
  notice();
  try { await post('/api/refresh'); await refresh(); } catch (e) { notice(e.message); }
};
let optionsSaveTimer = 0, optionsDirty = false;
function selectedOptions() {
  const existing = window.courseStatus?.options || {};
  const summary = {...(existing.summary_provider || {}), base_url:$('summaryBase').value.trim(), model:$('summaryModel').value.trim()};
  const correction = {...(existing.correction_provider || summary), base_url:$('correctionBase').value.trim() || summary.base_url, model:$('correctionModel').value.trim() || summary.model};
  const importMode = $('import-mode-select').value || existing.import_mode || (isUrlInputProvider() ? 'video_direct_no_asr' : 'audio_asr_plus_vga');
  return {generate_summary:$('generateSummary').checked, ai_correction:$('aiCorrection').checked, vga_extract:$('vgaExtract').checked,
    import_mode:importMode, summary_provider:summary, correction_provider:correction};
}
async function saveOptions() {
  clearTimeout(optionsSaveTimer);
  const values = selectedOptions();
  $('optionsStatus').textContent = '正在保存到本机…';
  try {
    await post('/api/options', values);
    if (JSON.stringify(values) === JSON.stringify(selectedOptions())) {
      optionsDirty = false;
      if (window.courseStatus) window.courseStatus.options = {...window.courseStatus.options, ...values};
      $('optionsStatus').textContent = '已保存';
    }
  } catch (error) { $('optionsStatus').textContent = `尚未保存：${error.message}`; throw error; }
}
for (const id of ['summaryBase','summaryModel','correctionBase','correctionModel','generateSummary','aiCorrection','vgaExtract']) {
  $(id).addEventListener('input', () => {
    if (id === 'vgaExtract') vgaEdited = true;
    optionsDirty = true;
    clearTimeout(optionsSaveTimer);
    $('optionsStatus').textContent = '配置已修改，等待保存…';
    optionsSaveTimer = window.setTimeout(() => saveOptions().catch(() => {}), 400);
  });
}
$('import-mode-select').addEventListener('change', () => {
  importModeEdited = true;
  updateImportModeHint();
  optionsDirty = true;
  clearTimeout(optionsSaveTimer);
  $('optionsStatus').textContent = '配置已修改，等待保存…';
  optionsSaveTimer = window.setTimeout(() => saveOptions().catch(() => {}), 400);
});
$('saveOptions').onclick = () => saveOptions().catch(error => notice(error.message));
window.addEventListener('pagehide', () => {
  if (!optionsDirty || !optionsLoaded) return;
  fetch('/api/options', {method:'POST', headers:{'Content-Type':'application/json','X-SonaLore-Client':'smartclass'},
    body:JSON.stringify(selectedOptions()), keepalive:true}).catch(() => {});
});
$('import').onclick = async () => {
  if (busy || submitting || loadingCourse) return;
  const ids = [...selectedLessonIds];
  const urlMode = isUrlInputProvider();
  const category = ($('provider-category-input').value || '').trim() || currentGroups[0]?.course_name || '未分类';
  const course = urlMode ? (currentGroups[0]?.course_key || category) : $('courses').value;
  const importMode = $('import-mode-select').value || (urlMode ? 'video_direct_no_asr' : 'audio_asr_plus_vga');
  if (!ids.length) return;
  submitting = true; updateSelection(); notice();
  try {
    await saveOptions();
    const payload = urlMode
      ? {
          ids,
          group_ids: ids,
          course,
          category,
          provider_id: activeProviderId,
          import_mode: importMode,
          lessons: currentGroups.filter(g => selectedLessonIds.has(g.id)),
          account: window.courseStatus?.active_account,
        }
      : {
          ids,
          course,
          account: window.courseStatus?.active_account,
          provider_id: activeProviderId,
          import_mode: importMode,
        };
    const result = await post('/api/import', payload);
    if (urlMode || $('courses').value === course) {
      for (const id of ids) selectedLessonIds.delete(id);
      for (const input of $('lessons').querySelectorAll('input')) input.checked = selectedLessonIds.has(input.value);
    }
    notice(result.deferred ? result.message : result.already_queued ? '所选课次已在队列中。' : `已添加 ${result.added?.length || ids.length} 个课次，可以继续选择其他课程。`, 'success');
    await refresh();
  } catch (e) { notice(e.message); }
  finally { submitting = false; updateSelection(); }
};
$('stop').onclick = async () => {
  try { await post('/api/stop'); notice('正在暂停队列，已保存的转写进度会保留…', 'success'); await refresh(); } catch (e) { notice(e.message); }
};
$('cancelConnection').onclick = async () => {
  if (cancellingConnection) return;
  autoSessionPaused = true;
  replayLoginSubmitted = false;
  cancellingConnection = true; $('cancelConnection').disabled = true;
  try {
    await post('/api/cancel-connection');
    notice('已取消登录或课程刷新，已有课程列表已保留。', 'success');
    await refresh();
  } catch (error) { notice(error.message); }
  finally { cancellingConnection = false; $('cancelConnection').disabled = false; }
};
let refreshTimer = 0;
function scheduleRefresh() {
  window.clearTimeout(refreshTimer);
  if (document.hidden) return;
  const running = ['connecting', 'syncing', 'running'].includes(window.courseStatus?.state) ||
    window.courseStatus?.imports?.some(job => ['running', 'queued'].includes(job.state));
  refreshTimer = window.setTimeout(scheduledRefresh, refreshFailed ? 5000 : running ? 2000 : 60000);
}
async function scheduledRefresh() {
  window.clearTimeout(refreshTimer);
  if (document.hidden || refreshInFlight) return;
  await refresh();
}
document.addEventListener('visibilitychange', () => {
  window.clearTimeout(refreshTimer);
  if (!document.hidden) checkSession();
  scheduledRefresh();
});
window.addEventListener('online', scheduledRefresh);
window.addEventListener('pageshow', () => checkSession());
if (activeProviderId !== 'njupt_smartclass') selectProvider(activeProviderId, {preserveLessons: true});
checkSession();
scheduledRefresh();
