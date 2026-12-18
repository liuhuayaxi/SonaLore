// In-place annotations: one service shared by the reader API, the AI proxy's
// annotation mode and the MCP tools. Ownership always comes from the
// authenticated account; anchors are verified against the current published
// snapshot before anything is stored or shown.
import { seal, unseal, readJSON, sameOrigin } from "./secure-data.js";
import { authResponse } from "./auth.js";
import { noteUrl, ORIGIN } from "./origin.js";
import { fetchData } from "./published-data.js";
import { fold } from "./search-text.js";
import { historyAnswer, turnError, turnPurpose } from "./ai-history.js";
import { aiStale } from "./ai-timing.js";
import { anchorModel, resolveAnchor, sanitizeAnchor, findQuote, cleanText, makeAnchor } from "../../docs/note-anchors.js";
import { previewTitle } from "../../docs/ai-title-parts.js";

export const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const NOTE = /^[a-f0-9]{20}$/, TAB = /^[A-Za-z0-9_-]{8,64}$/, REQUEST = /^[A-Za-z0-9._:-]{1,80}$/;
const CONTEXT_TTL = 15 * 60000;
export class AnnotationError extends Error {
  constructor(code, status = 400, extra = {}) { super(code); this.code = code; this.status = status; Object.assign(this, extra); }
}
const fail = (code, status, extra) => { throw new AnnotationError(code, status, extra); };
export const deepLink = (noteId, annotationId) => noteUrl(noteId) + "&annotation=" + encodeURIComponent(annotationId);
/** Deterministic UUID for an idempotent request (MCP replies). */
export async function requestUUID(...parts) {
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(parts.join("\u0001")))).slice(0, 16);
  bytes[6] = (bytes[6] & 0x0f) | 0x40; bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
// Search terms for "you asked something related": CJK bigrams and words.
export function terms(text) {
  const folded = fold(String(text || "")).toLowerCase(), set = new Set();
  const cjk = folded.replace(/[^\u3400-\u9fff]+/g, "|").split("|").filter(Boolean);
  for (const run of cjk) for (let i = 0; i + 1 < run.length; i++) set.add(run.slice(i, i + 2));
  for (const word of folded.match(/[a-z][a-z0-9]{2,}/g) || []) set.add(word);
  return set;
}
const STOP = /[的了是在为什么吗呢和与及而就都也这那一个如何怎样能会要把被对于从到中上下其该此]/;
const COMMON = new Set(["一个", "可以", "因为", "所以", "这个", "什么", "为什么", "如何", "是否", "以及", "进行", "通过", "其中", "我们", "就是", "这样", "解释", "这段", "例子", "说明", "举个"]);

/** Minimal published-snapshot reader (same contract as NoteReader). */
export class SnapshotReader {
  constructor(env) { this.env = env; this.memo = null; }
  async json(path) { const r = await fetchData(this.env, ORIGIN, path); if (!r.ok) throw Error("snapshot"); return r.json(); }
  async catalog() { return (this.memo ||= await this.json("/data/catalog.json")); }
  async note(id) {
    const meta = (await this.catalog()).notes.find((n) => n.id === id);
    if (!meta || !/^notes\/[a-f0-9]{20}-[a-f0-9]{12}\.json$/.test(meta.file)) throw Error("note");
    const note = await this.json("/data/" + meta.file);
    if (note.id !== meta.id || note.version !== meta.version) throw Error("version");
    return { meta, note };
  }
}
export class AnnotationService {
  constructor(env, user, { reader } = {}) {
    if (!user?.id) fail("login_required", 401);
    this.env = env; this.user = user; this.reader = reader || new SnapshotReader(env); this.models = new Map();
  }
  seal(purpose, value) { return seal(JSON.stringify(value), this.env.READER_CREDENTIAL_SECRET, this.user.id, purpose); }
  async open(purpose, value) { return value ? JSON.parse(await unseal(value, this.env.READER_CREDENTIAL_SECRET, this.user.id, purpose)) : null; }
  async model(noteId) {
    if (!NOTE.test(noteId || "")) fail("note_id", 400);
    if (!this.models.has(noteId)) this.models.set(noteId, (async () => {
      let found;
      try { found = await this.reader.note(noteId); } catch { fail("note_unavailable", 404); }
      return { meta: found.meta, note: found.note, model: anchorModel(found.note) };
    })());
    return this.models.get(noteId);
  }
  /** Verify an untrusted anchor against the current snapshot. */
  async verify(noteId, raw) {
    const { model } = await this.model(noteId);
    const anchor = sanitizeAnchor(raw);
    if (anchor.noteId && anchor.noteId !== noteId) fail("anchor_note", 400);
    const result = resolveAnchor(anchor, model);
    if (result.state !== "anchored") fail("anchor_mismatch", 409, { candidates: result.candidates });
    return { ...result.anchor, noteId };
  }
  blockText(model, blockId) { return model.blocks.find((b) => b.id === blockId)?.text || ""; }
  async rows(where, ...args) {
    const { results } = await this.env.DB.prepare(
      `SELECT a.*,(SELECT status FROM reader_ai_turns t WHERE t.user_id=a.user_id AND t.thread_id=a.thread_id ORDER BY sequence DESC LIMIT 1) AS last_status,
       (SELECT updated_at FROM reader_ai_turns t WHERE t.user_id=a.user_id AND t.thread_id=a.thread_id ORDER BY sequence DESC LIMIT 1) AS last_turn_at,
       (SELECT COUNT(*) FROM reader_ai_turns t WHERE t.user_id=a.user_id AND t.thread_id=a.thread_id AND t.status='completed') AS answered
       FROM reader_annotations a WHERE a.user_id=? AND ${where}`,
    ).bind(this.user.id, ...args).all();
    return results;
  }
  async row(id) {
    if (!UUID.test(id || "")) fail("not_found", 404);
    const [row] = await this.rows("a.id=?", id);
    if (!row) fail("not_found", 404);
    return row;
  }
  async view(row, anchor = null) {
    anchor ||= await this.open(`annotation:${row.id}:anchor`, row.anchor_ciphertext);
    const text = (await this.open(`annotation:${row.id}:summary`, row.summary_ciphertext)) || {};
    const status = row.last_status === "pending" && row.last_turn_at < Date.now() - aiStale() ? "failed" : row.last_status || "pending";
    return {
      id: row.id, requestId: row.request_id, noteId: row.note_id, threadId: row.thread_id, anchor, anchorState: row.anchor_state, resolved: !!row.resolved,
      kind: row.entry_kind || "annotation", bodyMarkdown: text.bodyMarkdown || "",
      summary: text.summary || "", question: text.question || "", origin: row.origin, revision: row.revision, status: row.entry_kind && row.entry_kind !== "annotation" ? "completed" : status,
      answered: row.answered || 0, noteVersion: row.note_version, createdAt: row.created_at, updatedAt: row.updated_at,
    };
  }
  /** List one note's annotations, relocating any anchored to an old version. */
  async list(noteId) {
    const { model } = await this.model(noteId);
    const rows = await this.rows("a.note_id=? ORDER BY a.created_at,a.id LIMIT 500", noteId);
    const out = [];
    for (const row of rows) {
      const anchor = await this.open(`annotation:${row.id}:anchor`, row.anchor_ciphertext);
      let next = anchor, state = row.anchor_state, candidates;
      if (row.note_version !== model.version || state === "anchored" || state === "orphaned") {
        const result = resolveAnchor(anchor, model);
        if (result.state === "anchored") { next = { ...result.anchor, noteId }; state = "anchored"; }
        else { state = "orphaned"; candidates = result.candidates; }
        const changed = state !== row.anchor_state || row.note_version !== model.version || JSON.stringify(next) !== JSON.stringify(anchor);
        if (changed) {
          // Relocation keeps the original quote when the text is gone, so the
          // reader can still recognise it and rebind it by hand.
          await this.env.DB.prepare("UPDATE reader_annotations SET anchor_ciphertext=?,note_version=?,anchor_state=? WHERE user_id=? AND id=? AND revision=?")
            .bind(await this.seal(`annotation:${row.id}:anchor`, next), model.version, state, this.user.id, row.id, row.revision).run();
          Object.assign(row, { anchor_state: state, note_version: model.version });
        }
      }
      out.push({ ...(await this.view(row, next)), ...(candidates ? { candidates } : {}) });
    }
    return { noteId, noteVersion: model.version, annotations: out };
  }
  async detail(id) {
    const row = await this.row(id);
    const view = await this.view(row);
    const { results } = await this.env.DB.prepare("SELECT * FROM reader_ai_turns WHERE user_id=? AND thread_id=? ORDER BY sequence LIMIT 200").bind(this.user.id, row.thread_id).all();
    const turns = [];
    for (const t of results) {
      const p = (part) => turnPurpose(row.thread_id, t.id, part);
      turns.push({
        id: t.id, sequence: t.sequence,
        question: await this.open(p("question"), t.question_ciphertext),
        ...(await historyAnswer(t, (cipher) => this.open(p("answer"), cipher))),
        meta: t.meta_ciphertext ? await this.open(p("meta"), t.meta_ciphertext) : null,
        status: t.status === "pending" && t.updated_at < Date.now() - aiStale() ? "failed" : t.status,
        ...turnError(t.error_code), createdAt: t.created_at,
      });
    }
    let blockText = "";
    try { if (view.anchorState === "anchored") blockText = this.blockText((await this.model(row.note_id)).model, view.anchor.blockId); } catch {}
    return { ...view, blockText, turns };
  }
  /**
   * Create an annotation and its thread. Idempotent on requestId: a retry of
   * the same request returns the stored annotation instead of a duplicate.
   */
  async create({ id = crypto.randomUUID(), threadId = crypto.randomUUID(), requestId, noteId, anchor, question = "", summary = "", origin = "web", kind = "annotation", bodyMarkdown = "" }) {
    if (!["annotation", "note", "highlight"].includes(kind)) fail("kind", 400);
    if (typeof bodyMarkdown !== "string" || bodyMarkdown.length > 20000 || (kind === "note" && !bodyMarkdown.trim())) fail("note_body", 400);
    if (!UUID.test(id) || !UUID.test(threadId)) fail("annotation_id", 400);
    if (!REQUEST.test(requestId || "")) fail("request_id", 400);
    const existing = await this.env.DB.prepare("SELECT id,note_id FROM reader_annotations WHERE user_id=? AND (request_id=? OR id=?)").bind(this.user.id, requestId, id).first();
    if (existing) {
      if (existing.note_id !== noteId) fail("annotation_id", 409);
      return { created: false, annotation: await this.view(await this.row(existing.id)) };
    }
    const thread = await this.env.DB.prepare("SELECT note_id FROM reader_ai_threads WHERE user_id=? AND id=?").bind(this.user.id, threadId).first();
    if (thread) fail("thread_taken", 409);
    const { meta } = await this.model(noteId);
    const verified = await this.verify(noteId, anchor);
    const now = Date.now();
    const threadMeta = { title: previewTitle(question || verified.quote, 80), noteTitle: String(meta.title || "课程笔记").slice(0, 180), course: String(meta.course || " ").slice(0, 100), quote: previewTitle(verified.quote, 160), annotationId: id };
    try {
      await this.env.DB.batch([
        this.env.DB.prepare("INSERT INTO reader_ai_threads(user_id,id,note_id,metadata_ciphertext,created_at,updated_at,kind) VALUES(?,?,?,?,?,?,'annotation')")
          .bind(this.user.id, threadId, noteId, await this.seal("ai-thread:" + threadId, threadMeta), now, now),
        this.env.DB.prepare("INSERT INTO reader_annotations(user_id,id,note_id,thread_id,anchor_ciphertext,summary_ciphertext,note_version,anchor_state,resolved,origin,request_id,revision,created_at,updated_at,entry_kind) VALUES(?,?,?,?,?,?,?,'anchored',0,?,?,1,?,?,?)")
          .bind(this.user.id, id, noteId, threadId, await this.seal(`annotation:${id}:anchor`, verified), await this.seal(`annotation:${id}:summary`, { summary: String(summary || (kind === "note" ? bodyMarkdown.trim().split("\n")[0] : "")).slice(0, 200), question: String(question).slice(0, 2000), bodyMarkdown: kind === "note" ? bodyMarkdown.trim() : "" }), verified.noteVersion, origin === "mcp" ? "mcp" : "web", requestId, now, now, kind),
      ]);
    } catch (error) {
      // A concurrent identical request won the race.
      const raced = await this.env.DB.prepare("SELECT id FROM reader_annotations WHERE user_id=? AND request_id=?").bind(this.user.id, requestId).first();
      if (raced) return { created: false, annotation: await this.view(await this.row(raced.id)) };
      throw error;
    }
    return { created: true, annotation: await this.view(await this.row(id)) };
  }
  /** Edit summary / resolved state / rebind. Revision guards concurrent edits. */
  async update(id, { revision, summary, resolved, anchor, bodyMarkdown }) {
    const row = await this.row(id);
    if (!Number.isSafeInteger(revision)) fail("revision", 400);
    if (row.revision !== revision) fail("conflict", 409, { annotation: await this.view(row) });
    const sets = [], args = [], next = { ...row };
    if (summary !== undefined || bodyMarkdown !== undefined) {
      const text = (await this.open(`annotation:${id}:summary`, row.summary_ciphertext)) || {};
      if (bodyMarkdown !== undefined && (row.entry_kind !== "note" || typeof bodyMarkdown !== "string" || !bodyMarkdown.trim() || bodyMarkdown.length > 20000)) fail("note_body", 400);
      next.summary_ciphertext = await this.seal(`annotation:${id}:summary`, { ...text, ...(summary !== undefined ? { summary: cleanText(summary).slice(0, 200) } : {}), ...(bodyMarkdown !== undefined ? { bodyMarkdown: bodyMarkdown.trim(), ...(summary === undefined ? { summary: bodyMarkdown.trim().split("\n")[0].slice(0, 200) } : {}) } : {}) });
      sets.push("summary_ciphertext=?"); args.push(next.summary_ciphertext);
    }
    if (resolved !== undefined) { next.resolved = resolved ? 1 : 0; sets.push("resolved=?"); args.push(next.resolved); }
    if (anchor !== undefined) {
      const verified = await this.verify(row.note_id, anchor);
      Object.assign(next, { anchor_ciphertext: await this.seal(`annotation:${id}:anchor`, verified), note_version: verified.noteVersion, anchor_state: "anchored" });
      sets.push("anchor_ciphertext=?", "note_version=?", "anchor_state='anchored'"); args.push(next.anchor_ciphertext, next.note_version);
    }
    if (!sets.length) return { annotation: await this.view(row) };
    // One round trip: the write returns its new revision, and the rest of the
    // row (turn status, answer count) is unchanged by an update.
    const saved = await this.env.DB.prepare(`UPDATE reader_annotations SET ${sets.join(",")},revision=revision+1,updated_at=? WHERE user_id=? AND id=? AND revision=? RETURNING revision,updated_at`)
      .bind(...args, Date.now(), this.user.id, id, revision).first();
    if (!saved) fail("conflict", 409, { annotation: await this.view(await this.row(id)) });
    return { annotation: await this.view({ ...next, revision: saved.revision, updated_at: saved.updated_at }) };
  }
  async remove(id, { untouchedOnly = false, requestId } = {}) {
    const row = await this.row(id);
    if (untouchedOnly && (!REQUEST.test(requestId || "") || requestId !== row.request_id || !["note", "highlight"].includes(row.entry_kind))) fail("request_id", 400);
    // Discarding an unacknowledged create must not erase subsequent edits.
    // The conditional delete and dependent cleanup share one transaction;
    // a concurrent revision change leaves the entire thread intact.
    const deletion = this.env.DB.prepare("DELETE FROM reader_annotations WHERE user_id=? AND id=?" + (untouchedOnly ? " AND request_id=? AND revision=1" : ""));
    const [removed] = await this.env.DB.batch([
      deletion.bind(this.user.id, id, ...(untouchedOnly ? [requestId] : [])),
      this.env.DB.prepare("DELETE FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND NOT EXISTS (SELECT 1 FROM reader_annotations WHERE user_id=? AND thread_id=?)").bind(this.user.id, row.thread_id, this.user.id, row.thread_id),
      this.env.DB.prepare("DELETE FROM reader_ai_threads WHERE user_id=? AND id=? AND NOT EXISTS (SELECT 1 FROM reader_annotations WHERE user_id=? AND thread_id=?)").bind(this.user.id, row.thread_id, this.user.id, row.thread_id),
    ]);
    if (untouchedOnly && !removed.meta.changes) fail("conflict", 409, { annotation: await this.view(await this.row(id)) });
    return { ok: true };
  }
  /** Statement that sets the collapsed summary when it is still empty. */
  async summaryStatement(id, summary, { force = false } = {}) {
    const row = await this.row(id);
    const text = (await this.open(`annotation:${id}:summary`, row.summary_ciphertext)) || {};
    if (!summary || (text.summary && !force)) return null;
    return this.env.DB.prepare("UPDATE reader_annotations SET summary_ciphertext=?,revision=revision+1,updated_at=? WHERE user_id=? AND id=?")
      .bind(await this.seal(`annotation:${id}:summary`, { ...text, summary: cleanText(summary).slice(0, 200) }), Date.now(), this.user.id, id);
  }
  /**
   * Append a completed turn written by an external AI (MCP). The answer is
   * supplied by the caller, so no model call is made. Idempotent per turnId.
   */
  async appendTurn(id, { turnId, question, answer, meta = null, summary = "" }) {
    const row = await this.row(id);
    if (row.entry_kind !== "annotation") fail("annotation_only", 400);
    if (!UUID.test(turnId)) fail("request_id", 400);
    const existing = await this.env.DB.prepare("SELECT id,status FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND id=?").bind(this.user.id, row.thread_id, turnId).first();
    if (existing) return { created: false, turnId };
    const now = Date.now(), p = (part) => turnPurpose(row.thread_id, turnId, part);
    const statements = [
      this.env.DB.prepare("INSERT OR IGNORE INTO reader_ai_turns(user_id,thread_id,id,question_ciphertext,answer_ciphertext,status,request_token,created_at,updated_at,meta_ciphertext) VALUES(?,?,?,?,?,'completed',?,?,?,?)")
        .bind(this.user.id, row.thread_id, turnId, await this.seal(p("question"), String(question || "（外部 AI 批注）").slice(0, 10000)), await this.seal(p("answer"), String(answer).slice(0, 100000)), crypto.randomUUID(), now, now, meta ? await this.seal(p("meta"), meta) : ""),
      this.env.DB.prepare("UPDATE reader_ai_threads SET updated_at=MAX(updated_at,?) WHERE user_id=? AND id=?").bind(now, this.user.id, row.thread_id),
    ];
    const summaryUpdate = await this.summaryStatement(id, summary, { force: !!summary && row.origin === "mcp" && !row.answered });
    if (summaryUpdate) statements.push(summaryUpdate);
    await this.env.DB.batch(statements);
    return { created: true, turnId };
  }
  /** Validate model-cited sources: only real headings and provided transcripts. */
  async verifySources(noteId, lines = [], provided = new Set()) {
    const { model, note } = await this.model(noteId);
    const headings = model.blocks.filter((b) => b.type === "heading");
    let materials = null;
    const out = [], seen = new Set();
    for (const line of lines.slice(0, 12)) {
      const text = String(line || "").trim();
      const s = /(?:^|[｜|\s])S\s*(\d{1,4})\b/.exec(text) || /^课堂.*?(\d{1,4})/.exec(text);
      if (/^课堂|^S\d/i.test(text) && s) {
        const sid = s[1];
        const source = (note.sources || []).find((x) => String(x.id) === sid);
        if (source && provided.has(sid) && !seen.has("S" + sid)) { seen.add("S" + sid); out.push({ kind: "source", id: sid, label: "课堂 S" + sid, verified: true }); }
        continue;
      }
      if (/^课件/.test(text)) {
        if (!materials) {
          try { const r = await this.reader.json("/data/resources.json"); const ids = new Set(r.noteMaterials?.[noteId] || []); materials = r.pdfs.filter((p) => ids.has(p.id)); } catch { materials = []; }
        }
        const [, title = "", page = ""] = text.split(/[｜|]/).map((x) => x.trim());
        const pdf = materials.find((p) => title && (p.title.includes(title) || title.includes(p.title)));
        const n = Number((/\d+/.exec(page) || [])[0]) || 0;
        if (pdf && !seen.has(`M${pdf.id}:${n}`)) {
          seen.add(`M${pdf.id}:${n}`);
          out.push({ kind: "material", id: pdf.id, label: pdf.title, page: n > 0 && n <= (pdf.pages || 9999) ? n : 0, verified: false });
        }
        continue;
      }
      const name = cleanText(text.replace(/^笔记\s*[｜|]?\s*/, "").replace(/^#+\s*/, ""));
      if (!name) continue;
      const heading = headings.find((h) => h.text === name) || headings.find((h) => name.length >= 2 && (h.text.includes(name) || name.includes(h.text)));
      if (heading && !seen.has(heading.id)) { seen.add(heading.id); out.push({ kind: "note", blockId: heading.id, label: heading.text, verified: true }); }
    }
    return out;
  }
  /** Every unresolved question across notes, newest first. */
  async marks(kind) {
    if (!["note", "highlight"].includes(kind)) fail("kind", 400);
    const rows = await this.rows("a.entry_kind=? ORDER BY a.updated_at DESC LIMIT 500", kind);
    return { annotations: await Promise.all(rows.map(row => this.view(row))) };
  }
  async openQuestions({ limit = 200, status = "open" } = {}) {
    const state = status === "resolved" ? "a.resolved=1" : status === "all" ? "1=1" : "a.resolved=0";
    const rows = await this.rows(`${state} AND a.entry_kind='annotation' ORDER BY a.updated_at DESC LIMIT ?`, Math.min(500, limit));
    let catalog = { notes: [] };
    try { catalog = await this.reader.catalog(); } catch {}
    const meta = new Map(catalog.notes.map((n) => [n.id, n]));
    const items = [];
    for (const row of rows) {
      const view = await this.view(row);
      const note = meta.get(row.note_id);
      items.push({ ...view, noteTitle: note?.title || "已下线的笔记", course: note?.course || "", date: note?.date || "", available: !!note });
    }
    return { annotations: items };
  }
  /** Annotations from other notes whose question resembles text in this note. */
  async related(noteId, { limit = 4 } = {}) {
    const { model } = await this.model(noteId);
    const rows = await this.rows("a.note_id<>? AND a.entry_kind='annotation' ORDER BY a.updated_at DESC LIMIT 300", noteId);
    if (!rows.length) return { related: [] };
    let catalog = { notes: [] };
    try { catalog = await this.reader.catalog(); } catch {}
    const titles = new Map(catalog.notes.map((n) => [n.id, n]));
    const blocks = model.blocks.filter((b) => ["paragraph", "item", "quote", "heading"].includes(b.type) && b.text.length >= 8).map((b) => ({ b, t: terms(b.text) }));
    const hits = [];
    for (const row of rows) {
      const view = await this.view(row);
      if (!titles.has(row.note_id)) continue;
      // Bigrams with function characters (的/为/什么…) only add noise.
      const wanted = [...terms(view.anchor.quote + " " + view.question)].filter((t) => !COMMON.has(t) && !STOP.test(t));
      if (wanted.length < 4) continue;
      let best = null;
      for (const { b, t } of blocks) {
        let shared = 0;
        for (const term of wanted) if (t.has(term)) shared++;
        const score = shared / wanted.length;
        if (shared >= 5 && score >= 0.45 && (!best || score > best.score)) best = { block: b, score, shared };
      }
      if (best) hits.push({ ...best, view });
    }
    hits.sort((a, b) => b.score - a.score);
    const used = new Set(), related = [];
    for (const hit of hits) {
      if (used.has(hit.block.id) || used.has(hit.view.id)) continue;
      used.add(hit.block.id); used.add(hit.view.id);
      const note = titles.get(hit.view.noteId);
      related.push({ blockId: hit.block.id, score: Math.round(hit.score * 100) / 100,
        annotation: { id: hit.view.id, noteId: hit.view.noteId, noteTitle: note.title, course: note.course, quote: hit.view.anchor.quote.slice(0, 120), question: hit.view.question.slice(0, 200), summary: hit.view.summary, resolved: hit.view.resolved } });
      if (related.length >= limit) break;
    }
    return { related };
  }
  // ------------------------------------------------------------ reading context
  async shareContext({ tabId, label = "", noteId, anchor }) {
    if (!TAB.test(tabId || "")) fail("tab_id", 400);
    const { meta, model } = await this.model(noteId);
    const verified = await this.verify(noteId, anchor);
    const now = Date.now(), code = (await requestUUID(this.user.id, tabId)).slice(0, 4).toUpperCase();
    const payload = { anchor: verified, blockText: this.blockText(model, verified.blockId).slice(0, 4000), noteTitle: meta.title, course: meta.course, device: String(label).slice(0, 60) };
    await this.env.DB.batch([
      this.env.DB.prepare("DELETE FROM reader_reading_contexts WHERE user_id=? AND expires_at<?").bind(this.user.id, now),
      this.env.DB.prepare("INSERT INTO reader_reading_contexts(user_id,tab_id,label,note_id,payload_ciphertext,created_at,expires_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id,tab_id) DO UPDATE SET label=excluded.label,note_id=excluded.note_id,payload_ciphertext=excluded.payload_ciphertext,created_at=excluded.created_at,expires_at=excluded.expires_at")
        .bind(this.user.id, tabId, code, noteId, await this.seal("reading-context:" + tabId, payload), now, now + CONTEXT_TTL),
    ]);
    return { code, expiresAt: now + CONTEXT_TTL };
  }
  async clearContext(tabId) {
    if (!TAB.test(tabId || "")) fail("tab_id", 400);
    await this.env.DB.prepare("DELETE FROM reader_reading_contexts WHERE user_id=? AND tab_id=?").bind(this.user.id, tabId).run();
    return { ok: true };
  }
  async readingContexts({ code = "" } = {}) {
    const { results } = await this.env.DB.prepare("SELECT * FROM reader_reading_contexts WHERE user_id=? AND expires_at>? ORDER BY created_at DESC LIMIT 10").bind(this.user.id, Date.now()).all();
    const items = [];
    for (const row of results) {
      if (code && row.label !== String(code).toUpperCase()) continue;
      const payload = await this.open("reading-context:" + row.tab_id, row.payload_ciphertext);
      items.push({ code: row.label, noteId: row.note_id, sharedAt: row.created_at, expiresAt: row.expires_at, ...payload });
    }
    return items;
  }
}

// ---------------------------------------------------------------- web API
const MESSAGES = {
  not_found: "批注不存在", conflict: "批注已在其他设备修改，已载入最新内容", anchor_mismatch: "原文已变化，请重新选择", anchor_note: "批注与笔记不匹配",
  note_unavailable: "笔记暂不可用", note_id: "笔记无效", request_id: "请求标识无效", annotation_id: "批注标识无效", thread_taken: "对话标识已被使用",
  tab_id: "标签页标识无效", revision: "缺少修订号", invalid: "操作无效", size: "请求过大", kind: "记录类型无效", note_body: "笔记内容不能为空，且不能超过 20000 字",
  annotation_only: "个人笔记与高亮不支持追加问答，请创建 AI 批注",
};
export function annotationErrorResponse(error) {
  if (error instanceof AnnotationError) {
    const { code, status, candidates, annotation } = error;
    return authResponse({ error: MESSAGES[code] || "批注操作失败", code, ...(candidates ? { candidates } : {}), ...(annotation ? { annotation } : {}) }, status);
  }
  if (error?.message === "size") return authResponse({ error: MESSAGES.size, code: "size" }, 413);
  if (error?.message === "credential_key_unavailable") return authResponse({ error: "批注暂时不可用", code: "unavailable" }, 503);
  return authResponse({ error: "批注操作失败，请重试", code: "failed" }, 400);
}
export async function annotationsApi(request, env, user) {
  const url = new URL(request.url);
  if (request.headers.has("X-Reader-Id") && request.headers.get("X-Reader-Id") !== user.id)
    return authResponse({ error: "account_changed" }, 409);
  try {
    const service = new AnnotationService(env, user);
    if (request.method === "GET") {
      if (url.pathname === "/api/annotations/related") return authResponse(await service.related(url.searchParams.get("note") || ""));
      const id = url.searchParams.get("id");
      if (id) return authResponse({ annotation: await service.detail(id) });
      if (url.searchParams.get("status") === "open") return authResponse(await service.openQuestions());
      return authResponse(await service.list(url.searchParams.get("note") || ""));
    }
    if (request.method !== "POST" || url.pathname !== "/api/annotations") return authResponse({ error: "method" }, 405);
    if (!sameOrigin(request)) return authResponse({ error: "origin" }, 403);
    const body = await readJSON(request, 98304);
    if (body.userId !== user.id) return authResponse({ error: "account_changed" }, 409);
    switch (body.action) {
      case "create": {
        if (!["note", "highlight"].includes(body.kind)) fail("kind", 400);
        return authResponse(await service.create({ requestId: body.requestId, noteId: body.noteId, anchor: body.anchor, kind: body.kind, bodyMarkdown: body.bodyMarkdown }));
      }
      case "update": return authResponse(await service.update(body.id, { revision: body.revision, summary: body.summary, resolved: body.resolved, bodyMarkdown: body.bodyMarkdown }));
      case "rebind": return authResponse(await service.update(body.id, { revision: body.revision, anchor: body.anchor }));
      case "delete": return authResponse(await service.remove(body.id));
      case "discard": return authResponse(await service.remove(body.id, { untouchedOnly: true, requestId: body.requestId }));
      case "share-context": return authResponse(await service.shareContext(body));
      case "clear-context": return authResponse(await service.clearContext(body.tabId));
      default: return authResponse({ error: MESSAGES.invalid, code: "invalid" }, 400);
    }
  } catch (error) {
    return annotationErrorResponse(error);
  }
}

// ---------------------------------------------------------------- AI mode
/**
 * Called by /api/ai in annotation mode before the model runs: the anchor,
 * question and pending state are stored first, so closing the page never
 * loses the question.
 */
export async function prepareAnnotationTurn(env, user, body) {
  const service = new AnnotationService(env, user);
  const a = body.annotation || {};
  const noteId = body.context?.noteId || "";
  if (!UUID.test(a.id || "")) throw new AnnotationError("annotation_id", 400);
  let row = await env.DB.prepare("SELECT * FROM reader_annotations WHERE user_id=? AND id=?").bind(user.id, a.id).first();
  if (!row) {
    if (!body.threadId) throw new AnnotationError("annotation_id", 400);
    await service.create({ id: a.id, threadId: body.threadId, requestId: a.requestId || a.id, noteId, anchor: a.anchor, question: body.question });
    row = await env.DB.prepare("SELECT * FROM reader_annotations WHERE user_id=? AND id=?").bind(user.id, a.id).first();
  }
  if (!row || row.thread_id !== body.threadId || row.note_id !== noteId) throw new AnnotationError("annotation_id", 409);
  if (row.entry_kind !== "annotation") fail("annotation_only", 400);
  const anchor = await service.open(`annotation:${row.id}:anchor`, row.anchor_ciphertext);
  let blockText = "";
  try { blockText = service.blockText((await service.model(noteId)).model, anchor.blockId); } catch {}
  return { service, row, focus: { ...anchor, blockText: row.anchor_state === "anchored" ? blockText : "" } };
}
export { makeAnchor, findQuote };
