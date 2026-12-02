// "最近 3 天未入库" panel: lists unimported recent lessons, one-click import, hide/restore.
(() => {
  const $ = id => document.getElementById(id), DAYS = 3;
  const checked = new Set(), seen = new Set();
  let data = null, loading = false, loaded = false, account, generation = 0;
  const HEADERS = {'Content-Type': 'application/json', 'X-SonaLore-Client': 'smartclass'};
  const REASONS = {user_lesson: '已手动隐藏此课次', user_course: '已隐藏整门课', rule: '按规则跳过', local_recording: '已有本地录音'};
  async function api(path, options) {
    const r = await fetch(path, {...options, signal: globalThis.AbortSignal?.timeout?.(120000)});
    const value = await r.json();
    if (!r.ok) throw Error(typeof value.detail === 'string' ? value.detail : '请求失败');
    return value;
  }
  const button = (text, onclick) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'ui-button secondary'; b.textContent = text; b.onclick = onclick; return b; };
  function describe(i) { return `${i.course_name} · ${i.date} ${i.start.slice(11, 16)}–${i.stop.slice(11, 16)}${i.teacher ? ' · ' + i.teacher : ''}`; }
  async function editRules(change) {
    const rules = await api('/api/import-rules'); change(rules);
    await api('/api/import-rules', {method: 'PUT', headers: HEADERS, body: JSON.stringify(rules)});
    await load(true);
  }
  const add = (list, v) => { if (!list.includes(v)) list.push(v); };
  function render() {
    const items = data?.items || [], hidden = data?.hidden || [];
    $('pendingPanel').hidden = false;
    $('pendingTitle').textContent = `最近 ${data?.days || DAYS} 天未入库（${items.length} 节）`;
    $('pendingList').replaceChildren(...items.map(i => {
      const row = document.createElement('div'), label = document.createElement('label'), box = document.createElement('input');
      row.className = 'lesson'; box.type = 'checkbox'; box.checked = checked.has(i.group_id);
      box.onchange = () => { box.checked ? checked.add(i.group_id) : checked.delete(i.group_id); sync(); };
      label.className = 'lesson-choice'; label.append(box, document.createTextNode(' ' + describe(i)));
      row.append(label,
        button('不再显示此课次', () => editRules(r => add(r.hidden_groups, i.group_id)).catch(e => $('pendingStatus').textContent = e.message)),
        button('不再显示这门课', () => editRules(r => add(r.hidden_courses, i.course_key)).catch(e => $('pendingStatus').textContent = e.message)));
      return row;
    }));
    $('hiddenToggle').hidden = !hidden.length;
    $('hiddenToggle').textContent = `已隐藏 ${hidden.length} 节`;
    $('hiddenList').replaceChildren(...hidden.map(i => {
      const row = document.createElement('div'); row.className = 'lesson';
      row.append(document.createTextNode(`${describe(i)} — ${REASONS[i.hidden_reason] || i.hidden_reason}`));
      if (['user_lesson', 'user_course'].includes(i.hidden_reason)) row.append(button('恢复显示', () => editRules(r => {
        if (i.hidden_reason === 'user_lesson') r.hidden_groups = r.hidden_groups.filter(v => v !== i.group_id);
        else r.hidden_courses = r.hidden_courses.filter(v => v !== i.course_key);
      }).catch(e => $('pendingStatus').textContent = e.message)));
      return row;
    }));
    if (!hidden.length) $('hiddenList').hidden = true;
    sync();
  }
  function sync() {
    const n = [...checked].filter(id => data?.items.some(i => i.group_id === id)).length;
    $('pendingImport').disabled = loading || !n;
    $('pendingImport').textContent = n ? `一键入库（${n} 节）` : '一键入库';
  }
  async function load(refresh = false) {
    if (loading) return;
    const request = generation;
    loading = true; $('pendingStatus').textContent = '正在检查各门课程…'; sync();
    try {
      const result = await api(`/api/pending?days=${DAYS}${refresh ? '&refresh=true' : ''}`);
      if (request !== generation) return;
      data = result;
      for (const i of data.items) if (!seen.has(i.group_id)) { seen.add(i.group_id); checked.add(i.group_id); }
      $('pendingStatus').textContent = data.items.length ? '' : '没有待入库的课次。';
      loaded = true;
    } catch (e) { if (request === generation) $('pendingStatus').textContent = e.message; }
    finally { if (request === generation) { loading = false; render(); } }
  }
  async function importChecked() {
    const byCourse = {};
    for (const i of data.items) if (checked.has(i.group_id)) (byCourse[i.course_key] ||= []).push(i.group_id);
    $('pendingImport').disabled = true; $('pendingStatus').textContent = '正在加入队列…';
    try {
      let added = 0;
      for (const [course, ids] of Object.entries(byCourse))
        for (let k = 0; k < ids.length; k += 30) {
          const result = await api('/api/import', {method: 'POST', headers: HEADERS, body: JSON.stringify({ids: ids.slice(k, k + 30), course})});
          added += result.added?.length || 0;
          ids.slice(k, k + 30).forEach(id => checked.delete(id));
        }
      $('pendingStatus').textContent = `已加入 ${added} 个课次`;
      await load(true);
    } catch (e) { $('pendingStatus').textContent = e.message; sync(); }
  }
  $('pendingImport').onclick = importChecked;
  $('pendingReload').onclick = () => load(true);
  $('hiddenToggle').onclick = () => { $('hiddenList').hidden = !$('hiddenList').hidden; };
  window.addEventListener('smartclass-status', () => {
    const s = window.courseStatus;
    if (account !== s.active_account) {
      account = s.active_account; generation++;
      data = null; loading = loaded = false; checked.clear(); seen.clear();
      $('pendingPanel').hidden = $('hiddenList').hidden = true;
    }
    if (!loaded && !loading && s.authenticated && s.courses?.length) load();
  });
})();
