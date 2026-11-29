// IdeaShell delivery state shown on library cards and in the note dialog.

function clock(seconds) {
  const date = new Date(seconds * 1000);
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
}

export function quietText(seconds) {
  const value = Number(seconds) || 0;
  return value >= 60 ? `${Math.round(value / 60)} 分钟` : `${Math.round(value)} 秒`;
}

export function autoPushLabel(record, now = Date.now()) {
  const push = record?.ideashell_auto_push;
  if (!push) return '';
  if (push.kind === 'edit') {
    const due = Number(push.due_at) || 0;
    const labels = {
      queued: due * 1000 > now ? `停手 ${quietText(push.quiet_seconds)}后自动推送（约 ${clock(due)}）` : '即将自动推送修改到闪念贝壳',
      running: '正在自动推送修改到闪念贝壳',
      waiting_retry: `修改的自动推送暂未完成，将在后台重试${due ? `（约 ${clock(due)}）` : ''}`,
      completed: '修改已同步到闪念贝壳',
      failed: '修改的自动推送未完成，可使用推送按钮处理',
    };
    const label = labels[push.status] || '';
    return label && push.error && push.status !== 'queued' ? `${label}：${push.error}` : label;
  }
  const labels = {queued:'笔记已保存，等待自动推送到闪念贝壳', running:'正在自动推送到闪念贝壳',
    waiting_retry:'自动推送暂未完成，将在后台重试', completed:'已自动推送笔记到闪念贝壳',
    failed:'自动推送未完成，可使用推送按钮处理'};
  return (labels[push.status] || '') + (push.error ? `：${push.error}` : '');
}

// A manual push or pull skips POST /api/ideashell/connect while the server
// already holds a live connection for that region.
export async function ideashellConnected(serverUrl, fetcher = fetch) {
  try {
    const response = await fetcher(`/api/ideashell/status?server_url=${encodeURIComponent(serverUrl)}`, {cache: 'no-store'});
    if (!response.ok) return false;
    return (await response.json()).connected === true;
  } catch (_) { return false; }
}

export function createEditAutoPushToggle(input, caption, {fetcher = fetch, notify = () => {}} = {}) {
  if (!input) return null;
  const show = (data) => {
    input.checked = data.enabled !== false;
    if (caption) caption.textContent = `编辑后自动推送到闪念贝壳（停手 ${quietText(data.quiet_seconds ?? 1800)}）`;
  };
  const load = async () => {
    try {
      const response = await fetcher('/api/ideashell/edit-auto-push', {cache: 'no-store'});
      if (response.ok) show(await response.json());
    } catch (_) { /* keep the default shown in the page */ }
  };
  input.addEventListener('change', async () => {
    const wanted = input.checked;
    input.disabled = true;
    try {
      const response = await fetcher('/api/ideashell/edit-auto-push', {
        method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled: wanted}),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '无法保存自动推送设置');
      show(data);
      notify(wanted ? '编辑后将在停手一段时间后自动推送到闪念贝壳' : '已关闭编辑后自动推送，待推送的修改已取消');
    } catch (error) {
      input.checked = !wanted;
      notify(error.message);
    } finally { input.disabled = false; }
  });
  load();
  return {load};
}
