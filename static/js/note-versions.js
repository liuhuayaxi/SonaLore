import { renderMarkdown } from './markdown-reader.js?v=20261119-paper';

const sources = {
  edited: '手动编辑',
  post_recording: 'AI 生成',
  ideashell_pull: 'IdeaShell 拉取',
  restored: '历史恢复',
};

export function compareNoteDiff(diff, summary) {
  let group;
  const groups = [];
  const lines = summary.split('\n');
  const headings = [];
  let fence;
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (marker) {
      if (!fence) fence = marker[1];
      else if (marker[1].startsWith(fence) && !marker[2].trim()) fence = null;
    }
    if (fence) continue;
    const match = /^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$/.exec(line);
    if (match) headings.push({ line: index + 1, title: match[1].replace(/[*`]/g, '') });
  }
  for (const line of diff.split('\n')) {
    const match = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (match) {
      group = { beforeLine: Number(match[1]), afterLine: Number(match[2]),
        before: [], after: [], changedBefore: [], changedAfter: [], removed: 0, added: 0 };
      groups.push(group);
    } else if (group && /^[ +\-]/.test(line)) {
      const kind = line[0];
      if (kind !== ' ' && group.changeLine === undefined) group.changeLine = group.afterLine + group.after.length;
      if (kind !== '+') group.before.push(line.slice(1));
      if (kind !== '-') group.after.push(line.slice(1));
      if (kind !== '+') group.changedBefore.push(kind === '-' ? line.slice(1) : '');
      if (kind !== '-') group.changedAfter.push(kind === '+' ? line.slice(1) : '');
      if (kind === '-') group.removed++;
      if (kind === '+') group.added++;
    }
  }
  return groups.map(item => ({...item,
    section: headings.findLast(heading => heading.line <= (item.changeLine ?? item.afterLine))?.title,
  }));
}

function excerptLines(lines, changed, includeContext) {
  if (includeContext || lines.some(line => /^\s*(?:\x60{3,}|~{3,}|\|)/.test(line))) return lines;
  const indentation = changed.reduce((min, line) => line.trim() ? Math.min(min, /^ */.exec(line)[0].length) : min, Infinity);
  return changed.map(line => line.slice(indentation));
}

const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const numberFormat = new Intl.NumberFormat('zh-CN');
const dateOf = version => {
  const date = new Date(version.updated_at || NaN);
  return Number.isNaN(date.getTime()) ? '日期未知' : dateFormat.format(date);
};
const sourceOf = version => sources[version.source] || '笔记快照';

export function setupNoteVersions({api, getSession, saveNote, renderNote, finishEditing, toast}) {
  const $ = id => document.getElementById(id);
  const dialog = $('noteVersionsDialog');
  const trigger = $('openNoteVersions');
  const list = $('noteVersionList');
  const select = $('noteVersionSelect');
  const status = $('noteVersionStatus');
  const close = $('closeNoteVersions');
  const content = $('noteVersionDiff');
  const toolbar = $('noteVersionToolbar');
  const restore = $('restoreNoteVersion');
  const cancelRestore = $('cancelNoteVersionRestore');
  const footer = $('noteVersionFooter');
  const context = $('noteVersionContext');
  const views = [...dialog.querySelectorAll('[data-version-view]')];
  let current;
  let opening = false;

  function showStatus(message) {
    status.textContent = message;
    status.hidden = !message;
    content.hidden = Boolean(message);
  }

  function updateActions() {
    const busy = current?.restoring === true;
    const confirm = current?.confirm === true;
    restore.textContent = busy ? '正在恢复…' : confirm ? '确认恢复' : '恢复所选版本';
    restore.disabled = busy || !current?.loaded?.canRestore;
    close.disabled = busy;
    cancelRestore.hidden = !confirm;
    cancelRestore.disabled = busy;
    select.disabled = busy || !list.childElementCount;
    list.querySelectorAll('button').forEach(button => { button.disabled = busy; });
    footer.dataset.error = String(Boolean(current?.error));
    footer.textContent = current?.error || (confirm ? '所选旧版将成为当前笔记。现版会自动存入历史。' : '恢复前的正文也会保留。');
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function renderArticle(body, markdown, assetBase) {
    body.innerHTML = renderMarkdown(markdown, assetBase);
    for (const link of body.querySelectorAll('a')) {
      if (link.getAttribute('href')?.startsWith('#')) link.removeAttribute('href');
      else { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
    }
    for (const image of body.querySelectorAll('img')) image.loading = 'lazy';
  }

  const assetBaseFor = (session, note) => {
    const id = String(note?.review_package || '').split('/').pop();
    return /^(?:legacy-)?[a-f0-9]{24}$/.test(id) ? '/api/recordings/' + encodeURIComponent(session.id) + '/note-assets/' + id + '/' : '';
  };

  function comparisonSide(kind, lines, assetBase, changeCount) {
    const side = element('section', 'version-side version-side-' + kind);
    const label = kind === 'before' ? '历史版本' : '当前版本';
    const head = element('div', 'version-side-title', label);
    if (changeCount) head.append(element('span', 'version-side-count', (kind === 'before' ? '−' : '+') + changeCount + ' 行'));
    const body = element('div', 'version-prose markdown-body');
    if (lines.some(line => line.trim())) renderArticle(body, lines.join('\n'), assetBase);
    else body.append(element('p', 'version-empty-side', kind === 'before' ? '此处没有旧版内容' : '此处没有当前内容'));
    side.append(head, body);
    return side;
  }

  function paint() {
    const loaded = current?.loaded;
    if (!loaded) return;
    const { data, groups, canRestore } = loaded;
    const mode = current.mode;
    context.parentElement.hidden = mode !== 'changes' || !groups.length;
    const beforeAssets = assetBaseFor(current.session, data.version);
    const afterNote = Object.hasOwn(data, 'current_review_package')
      ? {review_package: data.current_review_package} : current.session.ai_note_summary;
    const afterAssets = assetBaseFor(current.session, afterNote);
    views.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.versionView === mode)));
    content.replaceChildren();
    toolbar.hidden = false;
    showStatus('');
    if (mode === 'history') {
      const article = element('article', 'version-full markdown-body');
      renderArticle(article, data.version.summary, beforeAssets);
      content.append(article);
    } else if (mode === 'source') {
      content.append(element('pre', 'version-source', data.diff || '两个版本的正文相同。'));
    } else if (groups.length) {
      for (const group of groups) {
        const block = element('article', 'version-change');
        const title = element('h3', 'version-change-title', group.section || '笔记正文');
        title.append(element('span', 'version-line', '第 ' + Math.max(1, group.changeLine ?? group.afterLine) + ' 行附近'));
        const sides = element('div', 'version-sides');
        sides.append(comparisonSide('before', excerptLines(group.before, group.changedBefore, context.checked), beforeAssets, group.removed),
          comparisonSide('after', excerptLines(group.after, group.changedAfter, context.checked), afterAssets, group.added));
        block.append(title, sides);
        content.append(block);
      }
      if (data.diff.length >= 199998) content.append(element('p', 'version-limit', '此处显示改动的前一部分。可在「旧版全文」查看完整快照。'));
    } else {
      content.append(element('p', 'version-message', canRestore
        ? '正文相同，配图或原文引用有变化。' : '两个版本的正文相同。'));
    }
    content.scrollTop = 0;
  }

  async function choose(version, errorMessage = '') {
    const state = current;
    if (!state || state.restoring) return;
    const request = {};
    state.request = request;
    state.chosen = version;
    state.loaded = null;
    state.confirm = false;
    state.error = errorMessage;
    list.querySelectorAll('button').forEach(button => button.setAttribute('aria-pressed', String(button.value === version.id)));
    select.value = version.id;
    toolbar.hidden = true;
    showStatus('正在加载所选版本…');
    updateActions();
    try {
      const data = await api(state.path + '/' + encodeURIComponent(version.id));
      if (current !== state || state.request !== request || !dialog.open) return;
      const groups = compareNoteDiff(data.diff, data.current_summary);
      const canRestore = data.can_restore ?? (data.version.summary !== data.current_summary);
      state.loaded = { data, groups, canRestore };
      const removed = groups.reduce((total, group) => total + group.removed, 0);
      const added = groups.reduce((total, group) => total + group.added, 0);
      const stats = $('noteVersionStats');
      stats.replaceChildren();
      if (groups.length) {
        stats.append(document.createTextNode(groups.length + ' 处改动'),
          element('span', 'version-total-added', '+' + added),
          element('span', 'version-total-removed', '−' + removed));
      }
      paint();
      updateActions();
    } catch (error) {
      if (current === state && state.request === request && dialog.open) showStatus('版本加载失败。' + error.message);
    }
  }

  function fillList(versions) {
    list.replaceChildren();
    select.replaceChildren();
    $('noteVersionCount').textContent = versions.length ? numberFormat.format(versions.length) : '';
    for (const version of versions) {
      const item = document.createElement('li');
      const button = element('button', 'version-option');
      button.type = 'button';
      button.value = version.id;
      button.setAttribute('aria-pressed', 'false');
      const date = element('span', 'version-date', dateOf(version));
      const info = element('span', 'version-option-meta', sourceOf(version) + ' · ' + numberFormat.format(version.characters) + ' 字符');
      button.append(date, info);
      button.addEventListener('click', () => choose(version));
      item.append(button);
      list.append(item);
      select.add(new Option(dateOf(version) + ' · ' + sourceOf(version), version.id));
    }
  }

  trigger.addEventListener('click', async () => {
    if (opening || dialog.open) return;
    const session = getSession();
    if (!session) return;
    opening = true;
    try {
      finishEditing();
      if (!await saveNote() || getSession()?.id !== session.id) return;
    } catch (error) {
      toast(error.message);
      return;
    } finally {
      opening = false;
    }
    const path = '/api/recordings/' + encodeURIComponent(session.id) + '/versions';
    const state = { session: getSession(), path, mode: 'changes' };
    current = state;
    context.checked = false;
    $('noteVersionsSubtitle').textContent = state.session.title || '课堂笔记';
    fillList([]);
    toolbar.hidden = true;
    showStatus('正在读取历史版本…');
    updateActions();
    dialog.showModal();
    try {
      const data = await api(path);
      if (current !== state || !dialog.open) return;
      state.versions = data.versions;
      fillList(state.versions);
      if (state.versions.length) await choose(state.versions[0]);
      else showStatus('还没有历史版本。下次编辑保存时，当前正文会自动保留。');
    } catch (error) {
      if (current === state && dialog.open) showStatus('历史版本读取失败。' + error.message);
    }
  });

  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (current?.restoring) event.preventDefault(); });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    current = undefined;
    content.replaceChildren();
  });
  select.addEventListener('change', () => {
    const selected = current?.versions?.find(version => version.id === select.value);
    if (selected) choose(selected);
  });
  for (const button of views) button.addEventListener('click', () => {
    if (!current?.loaded) return;
    current.mode = button.dataset.versionView;
    paint();
  });
  context.addEventListener('change', paint);
  cancelRestore.addEventListener('click', () => {
    current.confirm = false;
    updateActions();
    restore.focus();
  });
  restore.addEventListener('click', async () => {
    const state = current;
    if (!state?.loaded || state.restoring) return;
    if (!state.confirm) {
      state.error = '';
      state.confirm = true;
      updateActions();
      cancelRestore.focus();
      return;
    }
    state.restoring = true;
    updateActions();
    try {
      const data = await api(state.path + '/' + encodeURIComponent(state.chosen.id) + '/restore',
        {expected_summary: state.loaded.data.current_summary, expected_version_id: state.loaded.data.current_version_id});
      if (getSession()?.id === state.session.id) renderNote(data.session);
      if (current === state) dialog.close();
      toast('已恢复历史版本，恢复前的正文已保留');
    } catch (error) {
      state.restoring = false;
      if (current === state && dialog.open) await choose(state.chosen, error.message);
    }
  });
}
