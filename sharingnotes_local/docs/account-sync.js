// One account bootstrap, durable operation records, and one in-flight request.
// Separate pending keys keep independent tabs from overwriting each other.
// The server bills per request: background syncing only happens while the page
// is focused, at most once per `interval`; queued changes stay durable locally.
const ROOT = "shared-course-notes.account.v2.";
export const SYNC_INTERVAL = 60000;
export async function clearLegacyPageCache() {
  try {
    await globalThis.caches?.delete("sharingnotes-pdf-pages-v1");
  } catch {}
}
export function createAccountSync({
  storage,
  fetcher,
  notify = () => {},
  uuid = () => crypto.randomUUID(),
  interval = SYNC_INTERVAL,
  now = () => Date.now(),
  canTalk = () => true,
} = {}) {
  let user = null,
    items = [],
    study = {},
    credentials = null,
    request = null,
    guest = false,
    timer,
    state = "同步中",
    error = "",
    stopped = false,
    lastSyncedAt = null,
    lastContact = -Infinity;
  const prefix = () => ROOT + user.id + ".";
  const emit = () => notify({ user, items, study, credentials, state, error });
  function pending() {
    const result = [];
    if (!user) return result;
    for (let i = 0; i < (storage?.length || 0); i++) {
      const key = storage.key(i);
      if (key?.startsWith(prefix() + "pending.")) {
        try {
          result.push(JSON.parse(storage.getItem(key)));
        } catch {}
      }
    }
    return result.sort((a, b) => a.createdAt - b.createdAt);
  }
  function persist() {
    if (user)
      storage?.setItem(
        prefix() + "snapshot",
        JSON.stringify({ user, items, study }),
      );
  }
  function accept(data) {
    lastSyncedAt = now();
    items = data.items || [];
    study = data.study || {};
    if (data.credentials && (!credentials || data.credentials.revision >= credentials.revision))
      credentials = data.credentials;
    persist();
  }
  function disconnect() {
    clearTimeout(timer);
    user = null;
    items = [];
    study = {};
    credentials = null;
    lastSyncedAt = null;
    stopped = true;
    state = "请登录";
    emit();
  }
  async function pull() {
    if (request) return request;
    lastContact = now();
    request = (async () => {
      try {
        const response = await fetcher("/sharingnotes/api/sync", {
          cache: "no-store",
          signal: AbortSignal.timeout(15000),
          credentials: "same-origin",
        });
        if (response.status === 401) {
          // Reading is open without an account. A visitor who never signed
          // in becomes a guest; a session that expired mid-use reloads into
          // the guest view instead of leaving the reader for /login.
          const expired = Boolean(user);
          disconnect();
          guest = true;
          state = "未登录";
          notify({ loginRequired: true, expired });
          return;
        }
        if (!response.ok) {
          let detail = "";
          try {
            const payload = await response.json();
            if (typeof payload?.detail === "string") detail = payload.detail.trim();
          } catch {}
          if (detail) {
            error = detail;
            state = detail;
            if (response.status === 503) stopped = true;
            emit();
            return;
          }
          throw Error("sync");
        }
        const data = await response.json();
        if (!data.user?.id) throw Error("identity");
        guest = false;
        error = "";
        if (user && user.id !== data.user.id) {
          disconnect();
          notify({ accountChanged: true });
          return;
        }
        user = data.user;
        stopped = false;
        accept(data);
        state = pending().length ? "待同步" : "已同步";
        emit();
      } catch {
        state = "重试";
        emit();
      } finally {
        request = null;
      }
    })();
    await request;
    if (user && pending().length) schedule();
  }
  // Queue one background upload for when the interval has elapsed. The timer
  // only fires a request if the page is focused; otherwise resume() picks it up.
  function schedule() {
    clearTimeout(timer);
    if (stopped || !user || !pending().length) return;
    timer = setTimeout(tick, Math.max(0, lastContact + interval - now()));
  }
  function tick() {
    if (canTalk()) void flush();
  }
  // Page regained focus: upload queued changes, or fetch other devices'
  // changes, but never more than once per interval.
  function resume() {
    if (stopped || request || !canTalk()) return;
    if (now() - lastContact < interval) return schedule();
    if (user && pending().length) void flush();
    else void pull();
  }
  // Another tab of this account saved a newer snapshot: read it locally.
  function adopt() {
    if (!user) return;
    try {
      const saved = JSON.parse(storage?.getItem(prefix() + "snapshot") || "null");
      if (saved?.user?.id !== user.id) return;
      items = saved.items || [];
      study = saved.study || {};
    } catch {
      return;
    }
    emit();
    schedule();
  }
  function put(kind, key, value, { baseRevision, id: providedId } = {}) {
    if (!user || stopped) throw Error("账号尚未就绪");
    const previous = pending()
      .filter((m) => m.kind === kind && m.key === key)
      .at(-1);
    const base =
      baseRevision ??
      previous?.baseRevision ??
      items.find((i) => i.kind === kind && i.key === key)?.revision ??
      0;
    const replaced =
      !request && kind !== "study"
        ? pending().filter((m) => m.kind === kind && m.key === key)
        : [];
    const mutation = {
      id: providedId || uuid(),
      kind,
      key,
      value,
      baseRevision: base,
      parentId: previous?.id,
      createdAt: Date.now(),
    };
    // Do not delete an in-flight op: its immutable identity is the dedupe key.
    storage.setItem(
      prefix() + "pending." + mutation.id,
      JSON.stringify(mutation),
    );
    for (const old of replaced)
      if (old.id !== mutation.id)
        storage.removeItem(prefix() + "pending." + old.id);
    // Saved locally; uploaded at the next sync slot.
    if (!request) state = "待同步";
    emit();
    schedule();
    return mutation.id;
  }
  // Study slices that the server can never accept (older clients queued 0 ms
  // slices) are dropped locally so they cannot hold the queue in "重试".
  function dropUnsendable() {
    for (const m of pending())
      if (
        m.kind === "study" &&
        !(Number.isInteger(m.value?.ms) && m.value.ms > 0 && m.value.ms <= 86400000)
      )
        storage.removeItem(prefix() + "pending." + m.id);
  }
  async function flush({ keepalive = false } = {}) {
    if (request || !user || stopped) return;
    dropUnsendable();
    const account = user.id,
      batch = pending().slice(0, 50);
    if (!batch.length) {
      if (state !== "已同步" && state !== "未保存") {
        state = "已同步";
        emit();
      }
      return;
    }
    // Stay under the browser keepalive budget. Larger queues remain durable.
    while (batch.length > 1 && JSON.stringify(batch).length > 45000)
      batch.pop();
    clearTimeout(timer);
    lastContact = now();
    state = "同步中";
    emit();
    request = (async () => {
      try {
        const response = await fetcher("/sharingnotes/api/sync", {
          method: "PUT",
          credentials: "same-origin",
          keepalive,
          signal: AbortSignal.timeout(15000),
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ userId: account, mutations: batch }),
        });
        if (response.status === 401 || response.status === 409) {
          disconnect();
          notify(
            response.status === 401
              ? { loginRequired: true, expired: true }
              : { accountChanged: true },
          );
          return;
        }
        if (!response.ok) throw Error("sync");
        const data = await response.json();
        if (user?.id !== account || data.userId !== account) return;
        const rejected = (data.results || []).some((result) => result.status === "rejected");
        for (const result of data.results || [])
          storage.removeItem(prefix() + "pending." + result.id);
        accept(data);
        // Rebase operations created after the acknowledged batch. Annotation
        // edits form a local chain while a request is in flight. Once the
        // chain's parent is acknowledged, each child must advance one
        // predicted revision so children sent together do not self-conflict.
        const acknowledged = new Map(
          (data.results || []).map((result) => [result.id, result.status]),
        );
        const rebased = new Set();
        const queued = pending();
        for (const m of queued) {
          if (m.kind === "study") continue;
          const current = items.find(
            (i) => i.kind === m.kind && i.key === m.key,
          );
          if (m.kind === "annotation") {
            const parent = queued.find((candidate) => candidate.id === m.parentId);
            const parentSaved = acknowledged.get(m.parentId) === "saved";
            if (parentSaved) {
              const acknowledgedParent = batch.find((candidate) => candidate.id === m.parentId);
              if (current?.revision !== acknowledgedParent?.baseRevision + 1) continue;
              m.baseRevision = current.revision;
              rebased.add(m.id);
            } else if (parent && rebased.has(parent.id)) {
              m.baseRevision = parent.baseRevision + 1;
              rebased.add(m.id);
            } else continue;
          } else {
            m.baseRevision = current?.revision || 0;
          }
          storage.setItem(prefix() + "pending." + m.id, JSON.stringify(m));
        }
        state = rejected ? "未保存" : pending().length ? "待同步" : "已同步";
        emit();
      } catch {
        state = "重试";
        emit();
      } finally {
        request = null;
      }
    })();
    await request;
    // Leftovers and failed batches wait for the next interval as well.
    schedule();
  }
  function get(kind, key) {
    return (
      pending()
        .filter((m) => m.kind === kind && m.key === key)
        .at(-1)?.value ??
      items.find((i) => i.kind === kind && i.key === key)?.value
    );
  }
  return {
    pull,
    flush,
    resume,
    adopt,
    put,
    get,
    pending,
    get lastSyncedAt() { return lastSyncedAt; },
    disconnect,
    get user() {
      return user;
    },
    /** True once the server confirmed nobody is signed in on this browser. */
    get guest() {
      return guest;
    },
    get items() {
      return items;
    },
    get credentials() {
      return credentials;
    },
    set credentials(value) {
      if (value && credentials && value.revision < credentials.revision) return;
      credentials = value;
      emit();
    },
    get state() {
      return state;
    },
    get error() {
      return error;
    },
    get study() {
      const totals = { ...study };
      for (const m of pending())
        if (m.kind === "study")
          totals[m.value.day] = (totals[m.value.day] || 0) + m.value.ms;
      return totals;
    },
  };
}
let singleton, readyPromise;
export function accountSync() {
  if (!singleton) {
    let storage;
    try {
      storage = localStorage;
    } catch {}
    const focused = () =>
      document.visibilityState === "visible" && document.hasFocus();
    singleton = createAccountSync({
      storage,
      canTalk: focused,
      fetcher: (...args) => fetch(...args),
      notify: (detail) => {
        if (detail.loginRequired) {
          if (detail.expired) {
            void clearLegacyPageCache().then(() => location.reload());
            return;
          }
          window.dispatchEvent(new CustomEvent("account-sync", { detail: { ...detail, guest: true } }));
          return;
        }
        if (!detail.user && !detail.accountChanged) {
          for (const selector of [
            "#personal-note",
            "#school-password",
            "#ai-api-key",
          ]) {
            const field = document.querySelector(selector);
            if (field) field.value = "";
          }
          document.querySelector("#personal-conflicts")?.replaceChildren();
          document.querySelector("#ai-messages")?.replaceChildren();
        }
        if (detail.accountChanged) {
          void clearLegacyPageCache().then(() => location.reload());
          return;
        }
        window.dispatchEvent(new CustomEvent("account-sync", { detail }));
      },
    });
    // No requests while hidden or unfocused; resume() is throttled.
    for (const event of ["focus", "online"])
      window.addEventListener(event, () => singleton.resume());
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) singleton.resume();
    });
    // Closing or leaving the page: one last upload, only if changes are queued.
    window.addEventListener("pagehide", () =>
      queueMicrotask(() => {
        if (singleton.pending().length) void singleton.flush({ keepalive: true });
      }),
    );
    window.addEventListener("storage", (event) => {
      if (event.key?.endsWith(".snapshot") && event.key.startsWith(ROOT))
        singleton.adopt();
    });
  }
  return singleton;
}
export function accountReady() {
  return (readyPromise ??= accountSync()
    .pull()
    .then(() => accountSync()));
}
