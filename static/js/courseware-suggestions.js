/** "新课件可用于 N 节课" card on the course files page, and the auto-convert toggle. Never acts without a click. */
const DISMISS_KEY = 'qwen-asr-courseware-suggestions-dismissed-v1';
const DAY = 86400000;
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

export const suggestionTitle = (name, count) => `新课件《${name}》可用于 ${count} 节课`;

export function isFreshCompleted(file, now = Date.now(), days = 14) {
  const conversion = file?.conversion || {};
  if (conversion.status !== 'completed') return false;
  const time = Date.parse(conversion.updated_at || '');
  return Number.isFinite(time) && now - time <= days * DAY;
}

export const dismissToken = (file) => `${file.id}:${file.conversion?.output_sha256 || file.sha256 || ''}`;

export function loadDismissed(storage = globalThis.localStorage) {
  try { const value = JSON.parse(storage.getItem(DISMISS_KEY) || '[]'); return new Set(Array.isArray(value) ? value : []); } catch { return new Set(); }
}
export function saveDismissed(set, storage = globalThis.localStorage) {
  try { storage.setItem(DISMISS_KEY, JSON.stringify([...set].slice(-200))); } catch { /* per-viewer convenience only */ }
}

/** Same two requests as the regenerate-materials modal: save the pin, then regenerate keeping it. */
export async function regenerateLesson(lesson, fetchImpl = fetch) {
  const id = encodeURIComponent(lesson.id);
  const json = (body, method) => ({method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const saved = await fetchImpl(`/api/recordings/${id}/review-materials`, json({material_ids: lesson.proposed_material_ids}, 'PUT'));
  if (!saved.ok) throw new Error((await saved.json().catch(() => ({}))).detail || '保存本节课件失败');
  const job = await fetchImpl(`/api/recordings/${id}/summary-jobs`, json({config: {}, regenerate: true, material_coverage: 'lesson', preserve_pending_materials: true}, 'POST'));
  if (!job.ok) throw new Error((await job.json().catch(() => ({}))).detail || '重新生成未能开始');
}

export async function applySuggestion(lessons, fetchImpl = fetch) {
  const done = [], failed = [];
  for (const lesson of lessons) {
    try { await regenerateLesson(lesson, fetchImpl); done.push(lesson.id); }
    catch (error) { failed.push({id: lesson.id, title: lesson.title, error: error.message}); }
  }
  return {done, failed};
}

export function createCoursewareSuggestions({container, getFiles, getCategory, toast, fetchImpl = fetch}) {
  const dismissed = loadDismissed();
  const cache = new Map();
  let epoch = 0;
  async function fetchFor(category, file) {
    const token = dismissToken(file);
    if (cache.has(token)) return cache.get(token);
    const response = await fetchImpl(`/api/course-files/${encodeURIComponent(file.id)}/suggestions?category=${encodeURIComponent(category)}`, {cache: 'no-store'});
    const data = response.ok ? await response.json() : {lessons: []};
    if (data.lessons.length === 0 && response.ok) cache.set(token, data);
    return data;
  }
  async function update() {
    const mine = ++epoch, category = getCategory();
    const files = getFiles().filter(file => isFreshCompleted(file) && !dismissed.has(dismissToken(file)));
    const cards = [];
    for (const file of files) {
      try { const data = await fetchFor(category, file); if (data.lessons?.length) cards.push({file, lessons: data.lessons}); } catch { /* optional hint */ }
    }
    if (mine !== epoch) return;
    container.hidden = !cards.length;
    container.innerHTML = cards.map(({file, lessons}) => `<section class="notice courseware-suggestion" data-token="${esc(dismissToken(file))}" data-id="${esc(file.id)}"><p><b>${esc(suggestionTitle(file.name, lessons.length))}</b> · 一键重配并重新生成</p><ul class="suggestion-lessons">${lessons.map(l => `<li><label><input type="checkbox" checked value="${esc(l.id)}">${esc(l.title)} · ${esc(String(l.started_at).slice(0, 10))}${l.pinned ? ' · 已手动指定课件，将追加' : ''}</label></li>`).join('')}</ul><div class="actions"><button type="button" class="ui-button primary" data-suggest="apply">一键重配并重新生成</button><button type="button" class="ui-button" data-suggest="dismiss">不再提示</button></div></section>`).join('');
    container._cards = cards;
  }
  container.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-suggest]'); if (!button) return;
    const card = button.closest('[data-token]'); const found = container._cards?.find(c => c.file.id === card.dataset.id);
    if (!found) return;
    if (button.dataset.suggest === 'dismiss') { dismissed.add(card.dataset.token); saveDismissed(dismissed); card.remove(); container.hidden = !container.children.length; return; }
    const picked = new Set([...card.querySelectorAll('input:checked')].map(i => i.value));
    const lessons = found.lessons.filter(l => picked.has(l.id));
    if (!lessons.length) { toast('请至少勾选一节课'); return; }
    button.disabled = true;
    const result = await applySuggestion(lessons, fetchImpl);
    button.disabled = false;
    if (result.failed.length) toast(`已开始 ${result.done.length} 节；未完成：${result.failed.map(f => `${f.title}（${f.error}）`).join('；')}`);
    else toast(`已开始重新生成 ${result.done.length} 节复习笔记，可在“任务中心”查看进度`);
    if (result.done.length) { dismissed.add(card.dataset.token); saveDismissed(dismissed); card.remove(); container.hidden = !container.children.length; }
  });
  return {update};
}

export async function initAutoConvertToggle({checkbox, hint, api, toast}) {
  const show = (data) => {
    checkbox.checked = Boolean(data.enabled);
    checkbox.disabled = Boolean(data.env_disabled);
    hint.textContent = data.env_disabled ? '已被环境变量 QWEN_ASR_AUTO_CONVERT=0 关闭' : '仅本地识别；录音或本机算力占用时会自动顺延。';
  };
  try { const response = await fetch('/api/course-files/auto-settings', {cache: 'no-store'}); show(await response.json()); } catch { hint.textContent = ''; }
  checkbox.addEventListener('change', async () => {
    try { show(await api('/api/course-files/auto-settings', {auto_convert_new_materials: checkbox.checked})); }
    catch (error) { checkbox.checked = !checkbox.checked; toast(error.message); }
  });
}
