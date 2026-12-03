// Keep the current page and a short run of neighbours ready, without letting
// an old request delay a distant jump or downloading the whole document.
export function createPagePreloader({ total, load, cancel, ready, concurrency = 2 }) {
  const active = new Map(), failed = new Set();
  let current = 0, visible = new Set(), wanted = new Map(), disposed = false;
  function pump() {
    if (disposed) return;
    for (const [page, priority] of wanted) {
      if (active.size >= concurrency) break;
      if (ready(page) || active.has(page) || failed.has(page)) continue;
      const job = {};
      active.set(page, job);
      Promise.resolve().then(() => {
        if (active.get(page) === job) return load(page, priority);
      }).catch(() => {}).finally(() => {
        if (active.get(page) !== job) return;
        active.delete(page);
        if (!ready(page)) failed.add(page);
        pump();
      });
    }
  }
  function update(page, visiblePages = []) {
    if (disposed) return;
    const nextVisible = new Set(visiblePages);
    if (page !== current) failed.delete(page);
    for (const n of nextVisible) if (!visible.has(n)) failed.delete(n);
    current = page;
    visible = nextVisible;
    wanted = new Map();
    const add = (n, priority) => {
      if (Number.isInteger(n) && n >= 1 && n <= total && !wanted.has(n)) wanted.set(n, priority);
    };
    add(current, 'high');
    [...visible].sort((a, b) => Math.abs(a - current) - Math.abs(b - current)).forEach(n => add(n, 'high'));
    add(current + 1, 'low');
    add(current - 1, 'low');
    for (const n of active.keys()) if (!wanted.has(n)) {
      active.delete(n);
      cancel(n);
    }
    pump();
  }
  function retry(page) {
    if (page === undefined) failed.clear();
    else failed.delete(page);
    pump();
  }
  function dispose() {
    disposed = true;
    for (const n of active.keys()) cancel(n);
    active.clear();
  }
  return { update, retry, dispose };
}
