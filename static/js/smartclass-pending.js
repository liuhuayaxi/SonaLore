// Recent lessons and their visibility rules, scoped to the active account.
(() => {
  const $ = id => document.getElementById(id), DAYS = 3;
  const checked = new Set(), seen = new Set();
  let data = null, loading = false, loaded = false, submitting = false, account, provider, generation = 0;
  const HEADERS = {'Content-Type': 'application/json', 'X-SonaLore-Client': 'smartclass'};
  const REASONS = {user_lesson: '已隐藏此课次', user_course: '已隐藏整门课', rule: '按规则跳过', local_recording: '已有本地录音'};
  async function api(path, options) {
    const r = await fetch(path, {...options, signal: globalThis.AbortSignal?.timeout?.(120000)});
    const value = await r.json();
    if (!r.ok) throw Error(typeof value.detail === 'string' ? value.detail : '请求失败');
    return value;
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function ruleButton(text, change) {
    const button = element('button', 'pending-tool', text);
    button.type = 'button';
    button.onclick = async () => {
      const request = generation;
      button.disabled = true;
      try {
        const rules = await api('/api/import-rules');
        if (request !== generation) return;
        change(rules);
        await api('/api/import-rules', {method: 'PUT', headers: HEADERS, body: JSON.stringify(rules)});
        if (request === generation) await load(true);
      } catch (e) {
        if (request === generation) $('pendingStatus').textContent = e.message;
      } finally { button.disabled = false; }
    };
    return button;
  }

  function lesson(item, hidden) {
    const row = element('li', 'pending-lesson');
    const content = element(hidden ? 'div' : 'label', 'pending-choice');
    const date = element('time', 'pending-date');
    date.dateTime = item.date;
    date.title = item.date;
    const [, month, day] = item.date.split('-');
    date.append(element('span', '', Number(month) + '月'), element('b', '', day));
    const text = element('span', 'pending-description');
    const meta = element('span', 'pending-meta');
    meta.append(element('span', '', item.start.slice(11, 16) + '–' + item.stop.slice(11, 16)));
    if (item.teacher) meta.append(element('span', '', item.teacher));
    if (hidden) meta.append(element('span', '', REASONS[item.hidden_reason] || item.hidden_reason));
    text.append(element('strong', '', item.course_name), meta);
    content.append(date, text);
    row.append(content);
    if (hidden) {
      if (['user_lesson','user_course'].includes(item.hidden_reason)) {
        row.append(ruleButton('恢复显示', rules => {
          if (item.hidden_reason === 'user_lesson') rules.hidden_groups = rules.hidden_groups.filter(id => id !== item.group_id);
          else rules.hidden_courses = rules.hidden_courses.filter(id => id !== item.course_key);
        }));
      }
      return row;
    }
    const box = document.createElement('input');
    box.type = 'checkbox'; box.checked = checked.has(item.group_id);
    box.onchange = () => {
      if (box.checked) checked.add(item.group_id); else checked.delete(item.group_id);
      sync();
    };
    content.append(box);
    const actions = element('details', 'pending-actions');
    actions.name = 'pending-lesson-actions';
    const trigger = element('summary', 'pending-more');
    const label = item.course_name + ' ' + item.date + ' 的更多操作';
    trigger.setAttribute('aria-label', label); trigger.title = label;
    const dots = element('span', 'pending-dots'); dots.setAttribute('aria-hidden', 'true');
    trigger.append(dots);
    const menu = element('div', 'pending-menu');
    const add = (list, value) => { if (!list.includes(value)) list.push(value); };
    menu.append(ruleButton('隐藏此课次', r => add(r.hidden_groups, item.group_id)),
                ruleButton('隐藏整门课', r => add(r.hidden_courses, item.course_key)));
    actions.append(trigger, menu); row.append(actions);
    return row;
  }

  function showHidden(open) {
    $('hiddenList').hidden = !open;
    $('hiddenToggle').setAttribute('aria-expanded', String(open));
  }
  function render() {
    const items = data?.items || [], hidden = data?.hidden || [];
    $('pendingPanel').hidden = provider !== activeProviderId || !getActiveProvider()?.capabilities?.supports_pending;
    $('pendingRange').textContent = '最近 ' + (data?.days || DAYS) + ' 天' + (data ? ' · ' + items.length + ' 节' : '');
    $('pendingList').replaceChildren(...items.map(item => lesson(item, false)));
    $('hiddenList').replaceChildren(...hidden.map(item => lesson(item, true)));
    $('hiddenToggle').hidden = !hidden.length;
    $('hiddenCount').textContent = '已隐藏 ' + hidden.length + ' 节';
    if (!hidden.length) showHidden(false);
    sync();
  }
  function sync() {
    const n = (data?.items || []).filter(item => checked.has(item.group_id)).length;
    $('pendingImport').disabled = loading || submitting || !n;
    $('pendingImport').textContent = submitting ? '正在加入队列…' : n ? '导入 ' + n + ' 节' : '导入所选';
    $('pendingReload').disabled = loading || submitting;
  }
  async function load(refresh = false) {
    if (loading) return;
    const request = generation;
    loading = true; $('pendingStatus').textContent = '正在检查课次…'; sync();
    try {
      const result = await api(providerPath('/api/pending?days=' + DAYS + (refresh ? '&refresh=true' : '')));
      if (request !== generation) return;
      data = result;
      for (const i of data.items) if (!seen.has(i.group_id)) { seen.add(i.group_id); checked.add(i.group_id); }
      $('pendingStatus').textContent = data.items.length ? '' : '最近没有待入库的课次。';
      loaded = true;
    } catch (e) { if (request === generation) $('pendingStatus').textContent = e.message; }
    finally { if (request === generation) { loading = false; render(); } }
  }
  async function importChecked() {
    if ($('pendingImport').disabled) return;
    const request = generation, byCourse = new Map();
    for (const i of data.items) if (checked.has(i.group_id)) {
      if (!byCourse.has(i.course_key)) byCourse.set(i.course_key, []);
      byCourse.get(i.course_key).push(i.group_id);
    }
    submitting = true; $('pendingStatus').textContent = ''; sync();
    let deferred = false;
    try {
      for (const [course, ids] of byCourse)
        for (let k = 0; k < ids.length; k += 30) {
          if (request !== generation) return;
          const batch = ids.slice(k, k + 30);
          const result = await api('/api/import', {method: 'POST', headers: HEADERS, body: JSON.stringify({ids: batch, course, account, provider_id: provider})});
          if (request !== generation) return;
          if (result.deferred) deferred = true;
          batch.forEach(id => checked.delete(id));
        }
      await load(true);
      if (request === generation && deferred) $('pendingStatus').textContent = '课次已保存，可在任务中心重试。';
    } catch (e) {
      if (request === generation) { $('pendingStatus').textContent = e.message; render(); }
    } finally { if (request === generation) { submitting = false; sync(); } }
  }
  $('pendingImport').onclick = importChecked;
  $('pendingReload').onclick = () => load(true);
  $('hiddenToggle').onclick = () => showHidden($('hiddenList').hidden);
  document.addEventListener('click', event => {
    const menu = $('pendingList').querySelector('details[open]');
    if (menu && !menu.contains(event.target)) menu.open = false;
  });
  $('pendingPanel').addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    const menu = $('pendingList').querySelector('details[open]');
    if (menu) { menu.open = false; menu.querySelector('summary').focus(); }
  });
  window.addEventListener('smartclass-status', () => {
    const s = window.courseStatus;
    if (account !== s.active_account || provider !== activeProviderId) {
      provider = activeProviderId;
      account = s.active_account; generation++;
      data = null; submitting = loading = loaded = false; checked.clear(); seen.clear();
      $('pendingPanel').hidden = true; showHidden(false);
    }
    sync();
    if (!getActiveProvider()?.capabilities?.supports_pending) return;
    if (!loaded && !loading && (s.authenticated || provider !== 'njupt_smartclass') && s.courses?.length) load();
  });
})();
