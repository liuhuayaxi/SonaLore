export function annotationDetailCurrent(detail, summary) {
  return !!detail && detail.revision === summary.revision && detail.answered === summary.answered && detail.status === summary.status;
}

// List responses omit turns; only a detail response can replace a conversation.
export function mergeAnnotation(cur, fresh, requests, writing = false) {
  const previous = new Map((cur.turns || []).map((t) => [t.id, t]));
  const waiting = (cur.turns || []).filter((t) => t.status === "pending" && requests.has(t.id) &&
    !fresh.turns?.some((saved) => saved.id === t.id && saved.status !== "pending"));
  const resolved = writing ? cur.resolved : fresh.resolved;
  Object.assign(cur, fresh, { local: false, resolved });
  if (fresh.turns) {
    const live = new Map(waiting.map((turn) => [turn.id, turn]));
    cur.turns = fresh.turns.map((turn) => {
      const liveTurn = live.get(turn.id);
      if (liveTurn) return liveTurn;
      const old = previous.get(turn.id);
      if (old?.images?.length && !turn.images?.length) turn.images = old.images;
      if (old?.cachedImages?.length && !turn.cachedImages?.length) turn.cachedImages = old.cachedImages;
      return turn;
    });
    cur.turns.push(...waiting.filter((turn) => !fresh.turns.some((saved) => saved.id === turn.id)));
  }
  if (waiting.length) cur.status = "pending";
}

// Keep unsynced marks across lesson navigation and reloads in this tab only.
// Account-scoped storage prevents a later login from seeing another draft.
export class MarkOutbox {
  constructor(storage) { this.storage = storage; this.accounts = new Map(); }
  key(user) { return "sharingnotes.mark-outbox.v1." + encodeURIComponent(user); }
  account(user) {
    if (!this.accounts.has(user)) {
      let items = [];
      try { items = JSON.parse(this.storage?.getItem(this.key(user)) || "[]"); } catch {}
      if (!Array.isArray(items)) items = [];
      this.accounts.set(user, new Map(items.filter((a) => a && typeof a.requestId === "string" && typeof a.noteId === "string" &&
        (a.discarded === true || (["note", "highlight"].includes(a.kind) && a.anchor)))
        .map((a) => [a.requestId, a.discarded ? a : { ...a, local: true, syncError: a.syncError || "上次同步未完成，请重试" }])));
    }
    return this.accounts.get(user);
  }
  items(user, noteId) { return [...this.account(user).values()].filter((a) => a.noteId === noteId && !a.discarded); }
  put(user, mark) {
    if (this.isDiscarded(user, mark.requestId)) return;
    this.account(user).set(mark.requestId, mark);
    this.persist(user);
  }
  discard(user, mark) {
    // A timed-out create may still commit later. Keep only its identity so
    // read-back can delete it, never the discarded note text or anchor.
    this.account(user).set(mark.requestId, { requestId: mark.requestId, noteId: mark.noteId, discarded: true });
    this.persist(user);
  }
  isDiscarded(user, requestId) { return this.account(user).get(requestId)?.discarded === true; }
  preserveSaved(user, requestId) {
    if (!this.isDiscarded(user, requestId)) return;
    this.account(user).delete(requestId);
    this.persist(user);
  }
  remove(user, requestId) {
    if (this.isDiscarded(user, requestId)) return;
    this.account(user).delete(requestId);
    this.persist(user);
  }
  confirm(user, saved) {
    const draft = this.account(user).get(saved.requestId);
    if (!draft || draft.discarded) return null;
    this.remove(user, saved.requestId);
    return draft;
  }
  persist(user) {
    try {
      const items = [...this.account(user).values()].map((a) => Object.fromEntries(
        ["id", "requestId", "noteId", "kind", "anchor", "bodyMarkdown", "summary", "status",
          "anchorState", "revision", "createdAt", "syncError", "discarded"].map((key) => [key, a[key]])));
      if (items.length) this.storage?.setItem(this.key(user), JSON.stringify(items));
      else this.storage?.removeItem(this.key(user));
    } catch { /* Memory still retains drafts if browser storage is unavailable. */ }
  }
}
