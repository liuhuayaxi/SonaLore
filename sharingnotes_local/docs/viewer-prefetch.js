// Keep speculative downloads bounded while allowing later reading targets to
// use the same slots. A failed prefetch can be tried again on the next visit.
export function createViewerPrefetch({document = globalThis.document, files = [], timeout = 12000} = {}) {
  const cached = new Map();
  const previews = new Map();
  const pending = new Map();
  let active = 0, fullActive = null, fullNext = null;

  function warm(url) {
    if (cached.has(url)) return cached.get(url).promise;
    const link = document.createElement('link');
    link.rel = 'prefetch'; link.href = url;
    if (/\.webp$/.test(url)) link.as = 'image';
    const entry = {};
    entry.promise = new Promise(resolve => {
      let timer;
      const finish = ok => {
        if (entry.done) return;
        clearTimeout(timer); link.onload = link.onerror = null; link.remove();
        entry.done = true;
        if (!ok && cached.get(url) === entry) cached.delete(url);
        resolve(ok);
        // HTTP cache keeps completed responses; this map only avoids repeated
        // scheduling and must not grow with every heading in every note.
        for (const [key, value] of cached) {
          if (cached.size <= 64) break;
          if (value.done) cached.delete(key);
        }
      };
      link.onload = () => finish(true); link.onerror = () => finish(false);
      timer = setTimeout(() => finish(false), timeout);
    });
    cached.set(url, entry);
    document.head.append(link);
    return entry.promise;
  }

  function drain() {
    while (active < 2 && pending.size) {
      const [key, job] = pending.entries().next().value;
      pending.delete(key); active++;
      Promise.all([warm(job.target.viewer), warm(job.target.manifest), warm(job.target.thumb)])
        .then(results => job.resolve(results.every(Boolean)))
        .finally(() => { previews.delete(key); active--; drain(); });
    }
  }
  function preview(target, eager = false) {
    const key = target.viewer;
    let job = previews.get(key);
    if (job) {
      if (eager && pending.delete(key)) {
        const rest = [...pending]; pending.clear(); pending.set(key, job);
        for (const [id, item] of rest) pending.set(id, item);
      }
      return job.promise;
    }
    job = {target};
    job.promise = new Promise(resolve => { job.resolve = resolve; });
    previews.set(key, job);
    if (eager) {
      const rest = [...pending]; pending.clear(); pending.set(key, job);
      for (const [id, item] of rest) pending.set(id, item);
    } else pending.set(key, job);
    // A fast scroll replaces stale queued work; already running previews are
    // allowed to finish and populate the browser cache.
    while (pending.size > 2) {
      const id = eager ? [...pending.keys()].at(-1) : pending.keys().next().value;
      const dropped = pending.get(id);
      pending.delete(id); previews.delete(id); dropped.resolve(false);
    }
    drain();
    return job.promise;
  }
  async function drainFull() {
    if (fullActive || !fullNext) return;
    const job = fullNext; fullNext = null; fullActive = job;
    try {
      const ready = await preview(job.target, true);
      if (ready && !job.cancelled) await warm(job.target.full);
    } finally { fullActive = null; drainFull(); }
  }
  function cancel(target) {
    if (fullNext?.target.viewer === target.viewer) fullNext = null;
    if (fullActive?.target.viewer === target.viewer) fullActive.cancelled = true;
    const job = pending.get(target.viewer);
    if (job) { pending.delete(target.viewer); previews.delete(target.viewer); job.resolve(false); }
  }
  return {
    warm(target, eager = false) {
      for (const file of files) warm(file);
      preview(target, eager);
      if (eager && (fullActive?.target.viewer !== target.viewer || fullActive.cancelled)) {
        fullNext = {target, cancelled: false}; drainFull();
      }
    },
    cancel,
  };
}
