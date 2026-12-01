// Browser notifications for "finished / needs attention" events. Title-only (never note
// content), coalesced so at most one notification per 60 s. Observers are fed by data the
// pages already load (library records, /api/ai-tasks, SmartClass status, Yuketang status).
export const TITLES = {note_pushed: '笔记已生成并推送到 IdeaShell', import_done: '智慧课堂课次导入完成',
  task_failed: '有任务失败，需要处理', ykt_login: '雨课堂登录已过期，需要重新登录'};
const KEY = 'sonalore-notify-v1', WINDOW = 60000;

export function coalescedTitle(counts) {
  const kinds = Object.keys(counts).filter(kind => TITLES[kind]);
  if (!kinds.length) return '';
  const total = kinds.reduce((sum, kind) => sum + counts[kind], 0);
  return total === 1 ? TITLES[kinds[0]] : `${total} 项更新：${kinds.map(kind => TITLES[kind].replace(/^有?/, '')).join('；')}`;
}

export function createNotifier({isEnabled, show, now = Date.now, setTimer = setTimeout, window: span = WINDOW}) {
  let lastAt = -Infinity, timer = null, pending = {};
  const flush = () => {
    timer = null;
    const title = coalescedTitle(pending); pending = {};
    if (title) { lastAt = now(); show(title); }
  };
  function push(kind) {
    if (!TITLES[kind] || !isEnabled()) return false;
    pending[kind] = (pending[kind] || 0) + 1;
    const wait = lastAt + span - now();
    if (wait <= 0 && !timer) { flush(); return true; }
    if (!timer) timer = setTimer(flush, Math.max(0, wait));
    return false;
  }
  // Fire once for each id that newly reaches the state; the first observation only seeds.
  function watcher(kind) {
    let seen = null;
    return ids => {
      const next = new Set(ids);
      if (seen) for (const id of next) if (!seen.has(id)) push(kind);
      seen = next;
    };
  }
  const failed = watcher('task_failed'), imported = watcher('import_done');
  // A record fires only when it was seen not-yet-pushed and is now pushed (safe across filtered pages).
  const pushState = new Map(); let yktWas = null;
  return {push,
    observeRecords: records => {
      for (const r of records || []) {
        // A quiet push of the user's own edit (kind 'edit') is not a newly generated note.
        const done = r.ideashell_auto_push?.status === 'completed' && r.ideashell_auto_push?.kind !== 'edit';
        if (done && pushState.get(r.id) === false) push('note_pushed');
        pushState.set(r.id, done);
      }
    },
    observeTasks: tasks => failed((tasks || []).filter(t => t.status === 'failed').map(t => t.id)),
    observeImports: imports => imported((imports || []).filter(i => i.state === 'completed').map(i => i.id)),
    observeYuketang: status => {
      const expired = Boolean(status?.auto_sync?.login_pending?.length) || status?.job?.status === 'login_required';
      if (yktWas === false && expired) push('ykt_login');
      yktWas = expired;
    }};
}

const read = () => { try { return localStorage.getItem(KEY) === '1'; } catch { return false; } };
const write = on => { try { localStorage.setItem(KEY, on ? '1' : '0'); } catch { /* optional */ } };
export const notificationsEnabled = () => read() && typeof Notification !== 'undefined' && Notification.permission === 'granted';

export const notifier = typeof window === 'undefined' ? null : createNotifier({
  isEnabled: notificationsEnabled,
  show: title => { try { new Notification(title, {tag: 'sonalore', silent: false}); } catch { /* unsupported */ } },
});
if (typeof window !== 'undefined') window.qwenNotifier = notifier;

// Settings toggle: enabling requests permission on that click.
export function bindNotificationToggle(input, hint) {
  if (!input) return;
  const say = text => { if (hint) hint.textContent = text; };
  input.checked = notificationsEnabled();
  if (typeof Notification === 'undefined') { input.disabled = true; say('此浏览器不支持通知'); return; }
  if (Notification.permission === 'denied') say('通知已被浏览器阻止，请在浏览器站点设置中允许');
  input.addEventListener('change', async () => {
    if (!input.checked) { write(false); say(''); return; }
    const permission = Notification.permission === 'granted' ? 'granted' : await Notification.requestPermission();
    input.checked = permission === 'granted'; write(input.checked);
    say(input.checked ? '' : '未获得通知权限，请在浏览器站点设置中允许');
  });
}
