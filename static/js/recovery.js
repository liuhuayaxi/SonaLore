const endpoint = '/api/library/recovery';
const labels = {documents: '文档', audio: '音视频', notes: '文本与笔记', index: '知识索引',
  database: '主数据库', snapshots: '数据库快照', other: '其他资料'};

export function size(bytes) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let n = bytes, unit = 0;
  while (n >= 1024 && unit < units.length - 1) { n /= 1024; unit++; }
  return n.toLocaleString('zh-CN', {maximumFractionDigits: 1}) + ' ' + units[unit];
}

export function recoveryPanel(panel, request = fetch) {
  const el = name => panel.querySelector('[data-recovery="' + name + '"]');
  const status = el('status'), input = el('file'), profiles = el('profiles'), snapshots = el('snapshots');
  let busy = false, state = {}, verified = null;

  function controls() {
    panel.setAttribute('aria-busy', String(busy));
    for (const node of panel.querySelectorAll('button, input, select')) node.disabled = busy;
    el('restore').disabled = busy || !verified || !!state.pending;
    el('profile').disabled = busy || !profiles.value || !!state.pending;
    el('rollback').disabled = busy || !snapshots.value || !!state.pending;
    el('pending').hidden = !state.pending;
    el('cancel').hidden = !state.pending && !verified;
    el('progress').hidden = !busy;
  }

  function options(menu, list, empty) {
    const previous = menu.value;
    menu.replaceChildren(...(list.length ? list : [[empty, '']]).map(([text, value]) => new Option(text, value)));
    if (list.some(([, value]) => value === previous)) menu.value = previous;
  }

  function render(data) {
    state = data;
    el('current').textContent = (data.active ? '当前使用恢复副本' : '当前使用原资料库') + ' · ' + data.root;
    const choices = data.profiles.filter(p => p.id !== data.active).map(p =>
      [new Date(p.time * 1000).toLocaleString('zh-CN') + ' · ' + p.id.slice(0, 8), p.id]);
    if (data.active) choices.unshift(['返回原资料库', 'original']);
    options(profiles, choices, '暂无其他副本');
    options(snapshots, data.snapshots.map(p => [p.name + ' · ' + size(p.size), p.name]), '暂无快照');
    if (data.pending) {
      el('pending').textContent = (data.pending.action === 'rollback' ? '已安排数据库回退' : '已安排切换资料库') +
        '。请使用停止脚本关闭服务，再用启动脚本打开。刷新网页不会执行此操作。';
    }
    if (data.report) {
      const {schema, sizes, free} = data.report;
      const stats = el('stats');
      stats.replaceChildren();
      for (const [key, label] of Object.entries(labels)) {
        const row = document.createElement('div'), value = document.createElement('b');
        value.textContent = size(sizes[key]);
        row.append(label, value);
        stats.append(row);
      }
      el('health').textContent = 'SQLite v' + schema + ' 完整性及外键检查通过 · 资料库所在磁盘可用 ' + size(free);
    }
  }

  async function run(action = '', body = null) {
    if (busy) return;
    busy = true; controls();
    status.textContent = ({verify:'正在逐个核对文件和 SHA-256…', restore:'正在恢复到独立目录，请勿关闭服务…',
      check:'正在检查数据库并统计文件大小…', catalog:'正在生成迁移目录…'})[action] || '正在读取数据…';
    try {
      const zip = action === 'verify';
      const response = await request(endpoint + (action ? '/' + action : ''), action ? {
        method:'POST', headers:{'X-SonaLore-Client':'library-backup', 'Content-Type':zip ? 'application/zip' : 'application/json'},
        body:zip ? body : JSON.stringify(body || {}),
      } : {cache:'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '操作失败');
      render(data);
      if (zip) {
        verified = data.verified;
        el('preview').textContent = '校验通过 · ' + verified.files + ' 个文件 · ' + size(verified.bytes) +
          ' · ' + verified.created + '。请在 15 分钟内确认恢复。';
      }
      if (['restore', 'cancel'].includes(action)) reset();
      status.textContent = ({snapshot:'已保存独立数据库快照。', catalog:'已写入 ' + data.count +
        ' 份文档。请复制整个资料库，包含隐藏文件。资料变化后请重新生成。', cancel:'已取消待执行操作。'})[action] || '';
    } catch (error) {
      if (action === 'restore') reset();
      status.textContent = error.message || '请检查连接后重新读取状态';
    } finally { busy = false; controls(); }
  }

  function reset() {
    verified = null;
    input.value = '';
    el('preview').textContent = '';
    el('preferences').checked = false;
  }

  for (const name of ['snapshot', 'check', 'catalog', 'cancel']) {
    el(name).addEventListener('click', () => run(name));
  }
  input.addEventListener('change', () => {
    const file = input.files[0];
    reset();
    if (file) return run('verify', file);
    controls();
  });
  el('restore').addEventListener('click', () => {
    if (!verified) return;
    const preferences = el('preferences').checked;
    if (window.confirm('仅恢复你信任的备份。将创建独立副本并安排下次启动切换，保留现有资料库。' +
        (preferences ? '\n同时启用备份里的 AI 设置和密钥。' : '') + '\n确认恢复吗？')) {
      return run('restore', {confirm:true, token:verified.token, preferences});
    }
  });
  el('profile').addEventListener('click', () => {
    if (profiles.value && window.confirm('下次启动切换到所选资料库，当前数据会保留。确认切换吗？')) {
      return run('profile', {confirm:true, id:profiles.value === 'original' ? '' : profiles.value});
    }
  });
  el('rollback').addEventListener('click', () => {
    if (snapshots.value && window.confirm('仅回退数据库。快照之后的设置、笔记和转写将从当前数据库撤回。PDF、音频等文件不会回退。请先导出日常备份。\n确认下次启动回退到 ' + snapshots.value + ' 吗？')) {
      return run('rollback', {confirm:true, name:snapshots.value});
    }
  });
  controls();
  return () => run();
}

const panel = document.getElementById('recoveryCenter');
if (panel) {
  const refresh = recoveryPanel(panel);
  let visible = false;
  function onViewChange() {
    const shown = panel.getClientRects().length > 0 && panel.closest?.('dialog')?.open !== false;
    if (shown && !visible) refresh();
    visible = shown;
  }
  document.addEventListener('sonalore:viewchange', onViewChange);
  onViewChange();
}
