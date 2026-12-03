import { authResponse } from "./auth.js";
import { seal, unseal, readJSON, sameOrigin } from "./secure-data.js";
import { aiStale } from "./ai-timing.js";
import { recallTerms } from "./ai-retrieval.js";
import { fold } from "./search-text.js";
import { embed, embeddingBatch, cosine, packVector, unpackVector } from "./ai-embedding.js";
import { previewTitle } from "../../docs/ai-title-parts.js";
const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i,
  NOTE = /^[a-f0-9]{20}$/;
const encrypted = (env, user, purpose, value) =>
  seal(JSON.stringify(value), env.READER_CREDENTIAL_SECRET, user, purpose);
const decrypted = async (env, user, purpose, value) =>
  JSON.parse(await unseal(value, env.READER_CREDENTIAL_SECRET, user, purpose));
const questionText = body => body.question.trim() + (body.files?.length ? `\n[文件 ×${body.files.length}]` : "") +
  (body.images?.length ? `\n[图片 ×${body.images.length}]` : "");
const purpose = (thread, turn, part) => `ai-history:${thread}:${turn}:${part}`;
export async function threadMetadata(env, user, row) {
  return {
    id: row.id,
    noteId: row.note_id,
    ...(await decrypted(
      env,
      user,
      "ai-thread:" + row.id,
      row.metadata_ciphertext,
    )),
    kind: row.kind || "chat",
    createdAt: row.created_at,
    updatedAt: row.updated_at,
  };
}
export const turnPurpose = purpose;
// error_code may carry the interruption reason as "code:reason".
export function turnError(stored) {
  const [errorCode, reason] = String(stored || "").split(":");
  return reason ? { errorCode, reason } : { errorCode };
}
// A failed or stopped turn may keep the text the reader already saw. It is
// returned as `partial`, never as an answer, and never enters model history.
export async function historyAnswer(turn, open) {
  const text = turn.answer_ciphertext ? await open(turn.answer_ciphertext) : "";
  if (turn.status === "completed") return { answer: text };
  return text && turn.status !== "pending" ? { answer: "", partial: text } : { answer: "" };
}
export const historyCipher = { encrypted, decrypted };
const outputLimited = (row) => row?.status === "failed" && row.error_code === "stream_interrupted:output_limit";
const findTurn = (env, userId, threadId, id) => env.DB.prepare(
  "SELECT * FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND id=?",
).bind(userId, threadId, id).first();
const turnMeta = (env, userId, threadId, row) => row.meta_ciphertext
  ? decrypted(env, userId, purpose(threadId, row.id, "meta"), row.meta_ciphertext).catch(() => null)
  : null;
async function continuationChain(env, userId, threadId, row) {
  const parts = [], notes = [];
  while (row) {
    const [meta, answer] = await Promise.all([
      turnMeta(env, userId, threadId, row),
      row.answer_ciphertext ? decrypted(env, userId, purpose(threadId, row.id, "answer"), row.answer_ciphertext) : "",
    ]);
    if (!answer) return null;
    parts.push(answer);
    for (const id of [meta?.note, ...(meta?.references || []).map((ref) => ref?.id)])
      if (NOTE.test(id || "")) notes.push(id);
    if (!meta?.continueFrom) return {
      root: row.id,
      question: await decrypted(env, userId, purpose(threadId, row.id, "question"), row.question_ciphertext),
      partial: parts.reverse().join("\n\n"),
      notes,
    };
    const previous = await findTurn(env, userId, threadId, meta.continueFrom);
    if (!outputLimited(previous) || previous.sequence >= row.sequence) return null;
    row = previous;
  }
  return null;
}
export async function readAIContinuation(env, user, { threadId, turnId, continueFrom }) {
  if (!UUID.test(threadId || "") || !UUID.test(turnId || "") ||
      !UUID.test(continueFrom || "") || turnId === continueFrom) return null;
  const row = await env.DB.prepare(
    "SELECT r.* FROM reader_ai_turns r JOIN reader_ai_threads t ON t.user_id=r.user_id AND t.id=r.thread_id WHERE r.user_id=? AND r.thread_id=? AND r.id=? AND t.kind='chat'",
  ).bind(user.id, threadId, continueFrom).first();
  return outputLimited(row) ? continuationChain(env, user.id, threadId, row) : null;
}
const EARLY_STOP_TTL = 5 * 60_000;
const EARLY_STOP_LIMIT = 32;
const activeEarlyStop = "SELECT 1 FROM reader_ai_early_stops WHERE user_id=? AND thread_id=? AND turn_id=? AND expires_at>?";
const noEarlyStop = "NOT EXISTS (" + activeEarlyStop + ")";
export async function throwIfEarlyAIStop(env, user, { threadId, turnId }, now = Date.now()) {
  if (!UUID.test(threadId || "") || !UUID.test(turnId || "")) return;
  const stopped = await env.DB.prepare(activeEarlyStop)
    .bind(user.id, threadId, turnId, now).first();
  if (stopped) throw new DOMException("已停止", "AbortError");
}
export async function beginAITurn(env, user, body, { shared = false } = {}) {
  // Older clients without a note ID keep working, while current clients persist
  // each immutable turn. Conversation ownership is always determined by login.
  const library = body.scope === "library" && body.mode !== "annotation";
  if (!library && !NOTE.test(body.context?.noteId || "")) return null;
  const noteId = library ? "" : body.context.noteId;
  const threadId = body.threadId || crypto.randomUUID(),
    id = body.turnId || crypto.randomUUID();
  if (!UUID.test(threadId) || !UUID.test(id)) throw Error("history_id");
  const now = Date.now(),
    token = crypto.randomUUID();
  const kind = body.mode === "annotation" ? "annotation" : "chat";
  const continueFrom = body.continueFrom;
  const insertTurn = async () => {
    const cipher = await encrypted(env, user.id, purpose(threadId, id, "question"), questionText(body));
    const meta = continueFrom ? await encrypted(env, user.id, purpose(threadId, id, "meta"), { continueFrom }) : "";
    return env.DB.prepare(
      "INSERT OR IGNORE INTO reader_ai_turns(user_id,thread_id,id,question_ciphertext,status,request_token,created_at,updated_at,meta_ciphertext) " +
      "SELECT ?,?,?,?,'pending',?,?,?,? WHERE " + noEarlyStop +
      " AND EXISTS (SELECT 1 FROM reader_ai_threads WHERE user_id=? AND id=? AND kind=?)",
    ).bind(user.id, threadId, id, cipher, token, now, now, meta, user.id, threadId, id, now, user.id, threadId, kind);
  };
  let thread = await env.DB.prepare(
    "SELECT * FROM reader_ai_threads WHERE user_id=? AND id=?",
  )
    .bind(user.id, threadId)
    .first();
  if (!thread) {
    const meta = {
      title: previewTitle(body.question, 80),
      noteTitle: String(
        library ? "全部笔记" : body.context.noteTitle || body.context.title || "课程笔记",
      ).slice(0, 180),
      course: String(body.context.course || " ")
        .trim()
        .slice(0, 100),
    };
    const cipher = await encrypted(env, user.id, "ai-thread:" + threadId, meta);
    await env.DB.batch([
      env.DB.prepare(
        "INSERT OR IGNORE INTO reader_ai_threads(user_id,id,note_id,metadata_ciphertext,created_at,updated_at) " +
        "SELECT ?,?,?,?,?,? WHERE " + noEarlyStop,
      ).bind(user.id, threadId, noteId, cipher, now, now, user.id, threadId, id, now),
      await insertTurn(),
    ]);
    thread = await env.DB.prepare(
      "SELECT * FROM reader_ai_threads WHERE user_id=? AND id=?",
    )
      .bind(user.id, threadId)
      .first();
    if (!thread) {
      await throwIfEarlyAIStop(env, user, { threadId, turnId: id }, now);
      throw Error("history_pending");
    }
  }
  // A conversation is not bound to the note it started on: it may continue
  // from the homepage or from any other note. note_id records where it began.
  // Annotation threads only continue in place; the sidebar cannot append to
  // them, and annotation mode cannot hijack an ordinary conversation.
  if ((thread.kind || "chat") !== kind)
    throw Error("history_kind");
  let turn = await env.DB.prepare(
    "SELECT * FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND id=?",
  )
    .bind(user.id, threadId, id)
    .first();
  if (turn && turn.request_token !== token) {
    const question = await decrypted(
      env,
      user.id,
      purpose(threadId, id, "question"),
      turn.question_ciphertext,
    );
    const meta = await turnMeta(env, user.id, threadId, turn);
    if (question !== questionText(body) || meta?.continueFrom !== continueFrom) throw Error("history_id");
    if (turn.status === "completed")
      return {
        threadId,
        id,
        cached: await decrypted(
          env,
          user.id,
          purpose(threadId, id, "answer"),
          turn.answer_ciphertext,
        ),
      };
    if (turn.status === "pending" && turn.updated_at > now - aiStale())
      throw Error("history_pending");
    const activeReservation = shared ? " AND NOT EXISTS (SELECT 1 FROM site_ai_calls c WHERE c.user_id=reader_ai_turns.user_id AND c.thread_id=reader_ai_turns.thread_id AND c.turn_id=reader_ai_turns.id AND c.state='reserved' AND c.expires_at>?)" : "";
    await env.DB.prepare(
      "UPDATE reader_ai_turns SET status='pending',error_code='',request_token=?,updated_at=? WHERE user_id=? AND thread_id=? AND id=? AND (status<>'pending' OR updated_at<?)" + activeReservation,
    )
      .bind(token, now, user.id, threadId, id, now - aiStale(), ...(shared ? [now] : []))
      .run();
  } else if (!turn) await (await insertTurn()).run();
  if (turn?.request_token !== token) {
    turn = await env.DB.prepare(
      "SELECT * FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND id=?",
    )
      .bind(user.id, threadId, id)
      .first();
  }
  if (!turn) await throwIfEarlyAIStop(env, user, { threadId, turnId: id }, now);
  if (turn?.request_token !== token) throw Error("history_pending");
  const rows = await env.DB.prepare(
    "SELECT * FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND status='completed' ORDER BY sequence DESC LIMIT 6",
  )
    .bind(user.id, threadId)
    .all();
  const history = [], notes = [];
  const roots = new Set();
  for (const previous of rows.results) {
    const meta = await turnMeta(env, user.id, threadId, previous);
    if (meta?.continueFrom) {
      const chain = await continuationChain(env, user.id, threadId, previous);
      if (chain && !roots.has(chain.root)) {
        roots.add(chain.root);
        notes.push(...chain.notes);
        history.unshift({ role: "user", content: chain.question }, { role: "assistant", content: chain.partial });
      }
      continue;
    }
    // Notes earlier answers drew on stay candidates for follow-up questions.
    for (const id of [meta?.note, ...(meta?.references || []).map((ref) => ref?.id)]) if (NOTE.test(id || "")) notes.push(id);
    history.unshift(
      {
        role: "user",
        content: await decrypted(
          env,
          user.id,
          purpose(threadId, previous.id, "question"),
          previous.question_ciphertext,
        ),
      },
      {
        role: "assistant",
        content: await decrypted(
          env,
          user.id,
          purpose(threadId, previous.id, "answer"),
          previous.answer_ciphertext,
        ),
      },
    );
  }
  if (thread.note_id) notes.push(thread.note_id);
  return { threadId, id, token, continueFrom, history, notes: [...new Set(notes)] };
}
// A failed turn without new text keeps the draft it already had. A stop that
// committed first still accepts the text the reader saw.
const pendingTurn = "user_id=? AND thread_id=? AND id=? AND request_token=? AND (status='pending' OR (?='stopped' AND status='stopped' AND error_code='aborted'))";
export async function finishAITurn(
  env,
  user,
  turn,
  { text = "", status = "completed", code = "", meta = null, statements = [] } = {},
) {
  if (!turn || turn.cached) return;
  if (turn.continueFrom) meta = { ...meta, continueFrom: turn.continueFrom };
  const now = Date.now(),
    answer = text
      ? await encrypted(
          env,
          user.id,
          purpose(turn.threadId, turn.id, "answer"),
          text,
        )
      : "";
  const metaCipher = meta
    ? await encrypted(env, user.id, purpose(turn.threadId, turn.id, "meta"), meta)
    : "";
  // The answer, its sources and any annotation summary commit together.
  await env.DB.batch([
    env.DB.prepare(
      meta
        ? `UPDATE reader_ai_turns SET answer_ciphertext=CASE WHEN ?='' THEN answer_ciphertext ELSE ? END,status=?,error_code=?,updated_at=?,meta_ciphertext=? WHERE ${pendingTurn}`
        : `UPDATE reader_ai_turns SET answer_ciphertext=CASE WHEN ?='' THEN answer_ciphertext ELSE ? END,status=?,error_code=?,updated_at=? WHERE ${pendingTurn}`,
    ).bind(
      ...[answer, answer, status, code, now],
      ...(meta ? [metaCipher] : []),
      user.id,
      turn.threadId,
      turn.id,
      turn.token,
      status,
    ),
    ...statements,
    env.DB.prepare(
      "UPDATE reader_ai_threads SET updated_at=MAX(updated_at,?) WHERE user_id=? AND id=?",
    ).bind(now, user.id, turn.threadId),
  ]);
}
// Personal notes and highlights share annotation threads but never asked the AI.
const withoutReaderMarks = "NOT EXISTS (SELECT 1 FROM reader_annotations a WHERE a.user_id=t.user_id AND a.thread_id=t.id AND a.entry_kind IN ('note','highlight'))";
const siteChatOnly = "t.kind='chat'";

export async function listAIConversations(env, userId, { cursor, noteId, limit = 30, includeTurnCount = false, includeShareState = false, onlyChats = true } = {}) {
  let before = Number.MAX_SAFE_INTEGER, last = "~";
  if (cursor) {
    const parsed = JSON.parse(atob(cursor));
    before = Number(parsed[0]);
    last = String(parsed[1]);
    if (!Number.isSafeInteger(before) || !UUID.test(last)) throw Error("cursor");
  }
  const count = includeTurnCount
    ? ",(SELECT COUNT(*) FROM reader_ai_turns v WHERE v.user_id=t.user_id AND v.thread_id=t.id) AS turn_count"
    : "";
  const share = includeShareState
    ? ",EXISTS(SELECT 1 FROM reader_ai_shares s WHERE s.user_id=t.user_id AND s.thread_id=t.id) AS has_share"
    : "";
  const { results } = await env.DB.prepare(
    "SELECT t.*" + count + share + " FROM reader_ai_threads t WHERE t.user_id=? AND (t.updated_at<? OR (t.updated_at=? AND t.id<?)) " +
    "AND " + (onlyChats ? siteChatOnly : withoutReaderMarks) + (noteId ? " AND t.note_id=?" : "") +
    " ORDER BY t.updated_at DESC,t.id DESC LIMIT ?",
  ).bind(userId, before, before, last, ...(noteId ? [noteId] : []), limit + 1).all();
  const rows = results.slice(0, limit), threads = [];
  for (const row of rows) {
    const thread = await threadMetadata(env, userId, row);
    if (includeTurnCount) thread.turn_count = row.turn_count;
    if (includeShareState && thread.kind === "chat") thread.hasShare = Boolean(row.has_share);
    threads.push(thread);
  }
  const end = rows.at(-1);
  return { threads, cursor: results.length > limit ? btoa(JSON.stringify([end.updated_at, end.id])) : null };
}

export async function readAIConversation(env, userId, id, {
  before = Number.MAX_SAFE_INTEGER, limit = 40, onlyChats = true, includeRetryContext = false,
} = {}) {
  if (!UUID.test(id)) return null;
  const row = await env.DB.prepare(
    "SELECT t.* FROM reader_ai_threads t WHERE t.user_id=? AND t.id=?" +
    (onlyChats ? " AND " + siteChatOnly : ""),
  ).bind(userId, id).first();
  if (!row) return null;
  const { results } = await env.DB.prepare(
    "SELECT * FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND sequence<? ORDER BY sequence DESC LIMIT ?",
  ).bind(userId, id, before, limit + 1).all();
  const rows = results.slice(0, limit).reverse(), turns = [];
  for (const turn of rows) {
    const { continueFrom, retryContext, ...meta } = turn.meta_ciphertext
      ? (await decrypted(env, userId, purpose(id, turn.id, "meta"), turn.meta_ciphertext)) || {}
      : {};
    turns.push({
      id: turn.id,
      sequence: turn.sequence,
      question: await decrypted(env, userId, purpose(id, turn.id, "question"), turn.question_ciphertext),
      ...(await historyAnswer(turn, (cipher) =>
        decrypted(env, userId, purpose(id, turn.id, "answer"), cipher))),
      status:
        turn.status === "pending" && turn.updated_at < Date.now() - aiStale()
          ? "failed"
          : turn.status,
      ...turnError(turn.error_code),
      ...(continueFrom ? { continueFrom } : {}),
      ...(includeRetryContext && retryContext ? { retryContext } : {}),
      ...(Object.keys(meta).length ? { meta } : {}),
      createdAt: turn.created_at,
    });
  }
  return {
    thread: await threadMetadata(env, userId, row),
    turns,
    before: results.length > limit ? rows[0].sequence : null,
  };
}

export async function aiHistory(request, env, user) {
  const url = new URL(request.url);
  if (
    request.headers.has("X-Reader-Id") &&
    request.headers.get("X-Reader-Id") !== user.id
  )
    return authResponse({ error: "account_changed" }, 409);
  try {
    if (request.method === "POST") {
      if (!sameOrigin(request)) return authResponse({ error: "origin" }, 403);
      const body = await readJSON(request, 2048);
      if (body.userId !== user.id)
        return authResponse({ error: "account_changed" }, 409);
      if (
        body.action !== "stop" ||
        !UUID.test(body.threadId) ||
        !UUID.test(body.turnId)
      )
        return authResponse({ error: "操作无效" }, 400);
      const { threadId, turnId } = body;
      const now = Date.now();
      const [, marker] = await env.DB.batch([
        env.DB.prepare("DELETE FROM reader_ai_early_stops WHERE expires_at<=?").bind(now),
        env.DB.prepare(
          "INSERT INTO reader_ai_early_stops(user_id,thread_id,turn_id,expires_at) SELECT ?,?,?,? " +
          "WHERE NOT EXISTS (SELECT 1 FROM reader_ai_turns WHERE user_id=? AND thread_id=? AND id=?) " +
          "ON CONFLICT(user_id,thread_id,turn_id) DO UPDATE SET turn_id=excluded.turn_id",
        ).bind(user.id, threadId, turnId, now + EARLY_STOP_TTL, user.id, threadId, turnId),
        env.DB.prepare(
          "DELETE FROM reader_ai_early_stops WHERE rowid IN (SELECT rowid FROM reader_ai_early_stops WHERE user_id=? " +
          "ORDER BY (thread_id=? AND turn_id=?) DESC, expires_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
        ).bind(user.id, threadId, turnId, EARLY_STOP_LIMIT),
        env.DB.prepare(
          "UPDATE reader_ai_turns SET status='stopped',error_code='aborted',updated_at=? WHERE user_id=? AND thread_id=? AND id=? AND status='pending'",
        ).bind(now, user.id, threadId, turnId),
      ]);
      return authResponse(marker.meta.changes ? { ok: true, early: true } : { ok: true });
    }
    if (request.method !== "GET") return authResponse({ error: "method" }, 405);
    const id = url.searchParams.get("thread");
    if (id) {
      const before = Math.max(
        1,
        Number(url.searchParams.get("before")) || Number.MAX_SAFE_INTEGER,
      );
      const result = await readAIConversation(env, user.id, id, { before, onlyChats: false, includeRetryContext: true });
      return result ? authResponse(result) : authResponse({ error: "对话不存在" }, 404);
    }
    return authResponse(await listAIConversations(env, user.id, {
      cursor: url.searchParams.get("cursor"),
      includeShareState: url.searchParams.get("shares") === "1",
      onlyChats: false,
    }));
  } catch {
    return authResponse({ error: "历史记录读取失败，请重试" }, 400);
  }
}
// Latin terms match whole words only, so "dma" does not match "cdma".
// fold() drops spaces, so word edges are checked word by word.
const termIn = (asked, term) =>
  /^[a-z0-9]+$/.test(term)
    ? String(asked).split(/\s+/).some((word) => new RegExp(`(?<![a-z0-9])${term}(?![a-z0-9])`).test(fold(word).toLowerCase()))
    : fold(asked).toLowerCase().includes(term);

// Cosine similarity of bge-m3 vectors, calibrated on paraphrased Chinese and
// English course questions: unrelated pairs stay below about 0.56.
const SEMANTIC_FLOOR = 0.45, SEMANTIC_MATCH = 0.6, TERM_WEIGHT = 0.08;
const embeddingText = (asked, answer) =>
  `${String(asked).slice(0, 300)}\n${String(answer).slice(0, 200)}`;

/**
 * Earlier questions and answers from the reader's other conversations that
 * match `question` by meaning or by shared terms, best first. `explicit` (the
 * question names an earlier conversation) falls back to the most recent turns
 * when nothing matches. Without Workers AI only terms are matched.
 */
export async function recallTurns(env, user, { question, threadId = "", explicit = false, limit = 3, scan = 120 }) {
  try {
    let rows;
    const select = (embedding) =>
      env.DB.prepare(
        `SELECT t.thread_id,t.id,t.question_ciphertext,t.answer_ciphertext,${embedding} AS embedding_ciphertext,t.created_at ` +
        "FROM reader_ai_turns t JOIN reader_ai_threads h ON h.user_id=t.user_id AND h.id=t.thread_id " +
        "WHERE t.user_id=? AND t.thread_id<>? AND t.status='completed' AND COALESCE(h.kind,'chat')<>'annotation' " +
        "ORDER BY t.created_at DESC,t.rowid DESC LIMIT ?",
      ).bind(user.id, threadId, scan).all();
    let stored = Boolean(env.AI);
    try {
      rows = await select(stored ? "t.embedding_ciphertext" : "''");
    } catch {
      // The embedding column is added by a later migration than the history.
      stored = false;
      rows = await select("''");
    }
    const open = (row, part) =>
      decrypted(env, user.id, purpose(row.thread_id, row.id, part), row[`${part}_ciphertext`]);
    const words = recallTerms(question), need = Math.min(2, words.length);
    const turns = [];
    for (const [index, row] of rows.results.entries()) {
      const asked = await open(row, "question");
      let vector = null;
      if (row.embedding_ciphertext)
        try {
          vector = unpackVector(await open(row, "embedding"));
        } catch {}
      turns.push({ row, asked, index, vector, terms: words.filter((w) => termIn(asked, w)).length });
    }
    if (stored && turns.length) {
      const missing = turns.filter((turn) => !turn.vector).slice(0, embeddingBatch - 1);
      for (const turn of missing) turn.answer = await open(turn.row, "answer");
      const vectors = await embed(env, [
        String(question).slice(0, 500),
        ...missing.map((turn) => embeddingText(turn.asked, turn.answer)),
      ]);
      if (vectors) {
        const saves = [];
        for (const [i, turn] of missing.entries()) {
          turn.vector = vectors[i + 1];
          saves.push(
            env.DB.prepare(
              "UPDATE reader_ai_turns SET embedding_ciphertext=? WHERE user_id=? AND thread_id=? AND id=?",
            ).bind(
              await encrypted(env, user.id, purpose(turn.row.thread_id, turn.row.id, "embedding"), packVector(turn.vector)),
              user.id, turn.row.thread_id, turn.row.id,
            ),
          );
        }
        if (saves.length) await env.DB.batch(saves).catch(() => {});
        for (const turn of turns) turn.similarity = cosine(vectors[0], turn.vector);
      }
    }
    const scored = [];
    for (const turn of turns) {
      const similarity = turn.similarity || 0;
      const matched = (turn.terms && turn.terms >= need) || similarity >= SEMANTIC_MATCH;
      if (!matched && !explicit) continue;
      turn.score = (similarity >= SEMANTIC_FLOOR ? similarity : 0) + TERM_WEIGHT * turn.terms;
      scored.push(turn);
    }
    scored.sort((a, b) => b.score - a.score || a.index - b.index);
    const picked = [];
    for (const turn of scored.slice(0, limit))
      picked.push({
        question: turn.asked,
        answer: turn.answer ?? await open(turn.row, "answer"),
        createdAt: turn.row.created_at,
      });
    return picked;
  } catch {
    return [];
  }
}
