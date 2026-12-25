import { credentialRow, publicCredentials } from "./credentials.js";
import { readJSON, sameOrigin, seal, unseal } from "./secure-data.js";
import { authResponse } from "./auth.js";
import { GUIDE_PREFERENCE } from "../../docs/site-guide-state.js";
import { EXAMS_PREFERENCE, normalizeExams } from "../../docs/exam-schedule.js";
const NOTE = /^[a-f0-9]{20}$/,
  PDF = /^[a-f0-9]{64}$/,
  ID = /^[A-Za-z0-9:_-]{1,120}$/;
export function normalizeItem(kind, key, value) {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw Error("invalid");
  if (
    kind === "annotation" &&
    NOTE.test(key) &&
    typeof value.text === "string" &&
    value.text.length <= 100000
  )
    return { text: value.text };
  if (
    kind === "pdf" &&
    PDF.test(key) &&
    Number.isInteger(value.page) &&
    value.page > 0 &&
    value.page <= 100000
  )
    return { page: value.page };
  if (kind === "preference" && key === "panels")
    return {
      leftCollapsed: value.leftCollapsed === true,
      rightCollapsed: value.rightCollapsed === true,
    };
  if (kind === "preference" && key === "reading")
    return {
      theme: ["paper", "sepia", "dark"].includes(value.theme)
        ? value.theme
        : "paper",
      size: Math.max(15, Math.min(23, Number(value.size) || 18)),
      lastNote: NOTE.test(value.lastNote) ? value.lastNote : "",
    };
  if (kind === "preference" && ["site-guide", GUIDE_PREFERENCE].includes(key) && value.seen === true)
    return { seen: true };
  if (kind === "preference" && key === EXAMS_PREFERENCE) return normalizeExams(value);
  if (kind === "preference" && key === "connections-archive" &&
      Array.isArray(value.ids) && value.ids.length <= 100 &&
      value.ids.every((id) => typeof id === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(id)))
    return { ids: [...new Set(value.ids)] };
  if (kind === "progress" && NOTE.test(key))
    return {
      version: String(value.version || "").slice(0, 80),
      text: String(value.text || "").slice(0, 100),
      index: Math.max(
        0,
        Math.min(100000, Math.floor(Number(value.index) || 0)),
      ),
      fraction: Math.max(0, Math.min(1, Number(value.fraction) || 0)),
      top: Math.max(0, Math.min(1e9, Number(value.top) || 0)),
      ...(Number.isFinite(value.percent) ? { percent: Math.max(0, Math.min(100, Math.floor(value.percent))) } : {}),
    };
  throw Error("invalid");
}
async function storedValue(env, userId, kind, key, value) {
  if (!["annotation", "conflict"].includes(kind)) return JSON.stringify(value);
  return JSON.stringify({
    ciphertext: await seal(
      JSON.stringify(value),
      env.READER_CREDENTIAL_SECRET,
      userId,
      kind + ":" + key,
    ),
  });
}
async function itemValue(env, userId, kind, key, value) {
  const parsed = JSON.parse(value);
  if (parsed.ciphertext)
    return JSON.parse(
      await unseal(
        parsed.ciphertext,
        env.READER_CREDENTIAL_SECRET,
        userId,
        kind + ":" + key,
      ),
    );
  return parsed;
}
export async function snapshot(env, userId) {
  const [items, study] = await Promise.all([
    env.DB.prepare(
      "SELECT kind,item_key,value,revision,updated_at FROM reader_items WHERE user_id=?",
    )
      .bind(userId)
      .all(),
    env.DB.prepare(
      "SELECT day,SUM(milliseconds) AS milliseconds FROM reader_study_events WHERE user_id=? AND user_id NOT GLOB 'test:*' GROUP BY day",
    )
      .bind(userId)
      .all(),
  ]);
  return {
    items: await Promise.all(
      items.results.map(async (row) => ({
        kind: row.kind,
        key: row.item_key,
        value: await itemValue(env, userId, row.kind, row.item_key, row.value),
        revision: row.revision,
        updatedAt: row.updated_at,
      })),
    ),
    study: Object.fromEntries(
      study.results.map((row) => [row.day, row.milliseconds]),
    ),
  };
}
// Throws "invalid" for a mutation that can never be stored, however often it
// is retried. Such mutations are rejected individually, not as a whole batch.
export function validateMutation(mutation) {
  const { id, kind, key } = mutation || {};
  if (!ID.test(id || "")) throw Error("invalid");
  if (kind === "study") {
    if (
      !/^\d{4}-\d{2}-\d{2}$/.test(mutation.value?.day) ||
      !Number.isInteger(mutation.value?.ms) ||
      mutation.value.ms <= 0 ||
      mutation.value.ms > 86400000 ||
      (mutation.value.source !== undefined && mutation.value.source !== "ai")
    )
      throw Error("invalid");
    return;
  }
  normalizeItem(kind, key, mutation.value);
  if (!Number.isSafeInteger(mutation.baseRevision) || mutation.baseRevision < 0)
    throw Error("invalid");
}
export async function applyMutation(env, userId, mutation) {
  validateMutation(mutation);
  const { id, kind, key } = mutation;
  if (kind === "study") {
    if (userId.startsWith('test:')) return { id, status: "saved" };
    const { day, ms, source = "" } = mutation.value;
    await env.DB.prepare(
      "INSERT OR IGNORE INTO reader_study_events(user_id,event_id,day,milliseconds,source) VALUES(?,?,?,?,?)",
    )
      .bind(userId, id, day, ms, source)
      .run();
    return { id, status: "saved" };
  }
  const normalized = normalizeItem(kind, key, mutation.value);
  const value = await storedValue(env, userId, kind, key, normalized),
    base = mutation.baseRevision;
  const token = crypto.randomUUID(),
    now = Date.now();
  const conflictValue =
    kind === "annotation"
      ? await storedValue(env, userId, "conflict", key + ":" + id, {
          noteId: key,
          ...normalized,
        })
      : "{}";
  // D1 batch is transactional. A unique receipt token gates every effect, so a
  // retried request cannot increment a revision twice or recreate a conflict.
  await env.DB.batch([
    env.DB.prepare(
      "INSERT OR IGNORE INTO reader_mutations(user_id,mutation_id,token) VALUES(?,?,?)",
    ).bind(userId, id, token),
    env.DB.prepare(
      `INSERT INTO reader_items(user_id,kind,item_key,value,revision,updated_at)
      SELECT ?,'conflict',?,?,1,? WHERE ?='annotation'
      AND EXISTS(SELECT 1 FROM reader_mutations WHERE user_id=? AND mutation_id=? AND token=?)
      AND COALESCE((SELECT revision FROM reader_items WHERE user_id=? AND kind=? AND item_key=?),0)<>?
      ON CONFLICT(user_id,kind,item_key) DO NOTHING`,
    ).bind(
      userId,
      key + ":" + id,
      conflictValue,
      now,
      kind,
      userId,
      id,
      token,
      userId,
      kind,
      key,
      base,
    ),
    env.DB.prepare(
      `INSERT INTO reader_items(user_id,kind,item_key,value,revision,updated_at)
      SELECT ?,?,?,?,1,? WHERE EXISTS(SELECT 1 FROM reader_mutations WHERE user_id=? AND mutation_id=? AND token=?)
      AND COALESCE((SELECT revision FROM reader_items WHERE user_id=? AND kind=? AND item_key=?),0)=?
      ON CONFLICT(user_id,kind,item_key) DO UPDATE SET value=excluded.value,revision=reader_items.revision+1,updated_at=excluded.updated_at`,
    ).bind(
      userId,
      kind,
      key,
      value,
      now,
      userId,
      id,
      token,
      userId,
      kind,
      key,
      base,
    ),
  ]);
  const conflict =
    kind === "annotation"
      ? await env.DB.prepare(
          "SELECT 1 AS found FROM reader_items WHERE user_id=? AND kind='conflict' AND item_key=?",
        )
          .bind(userId, key + ":" + id)
          .first()
      : null;
  const current = await env.DB.prepare(
    "SELECT value,revision FROM reader_items WHERE user_id=? AND kind=? AND item_key=?",
  )
    .bind(userId, kind, key)
    .first();
  return {
    id,
    status: conflict
      ? "conflict"
      : current &&
          JSON.stringify(
            await itemValue(env, userId, kind, key, current.value),
          ) === JSON.stringify(normalized)
        ? "saved"
        : "superseded",
  };
}
export async function readerSync(request, env, user) {
  if (request.method === "GET")
    return authResponse({
      user,
      credentials: publicCredentials(await credentialRow(env, user.id)),
      ...(await snapshot(env, user.id)),
    });
  if (request.method !== "PUT") return authResponse({ error: "method" }, 405);
  if (!sameOrigin(request)) return authResponse({ error: "origin" }, 403);
  let body;
  try {
    body = await readJSON(request, 524288);
  } catch (error) {
    return authResponse(
      { error: error.message === "size" ? "size" : "invalid" },
      error.message === "size" ? 413 : 400,
    );
  }
  if (body?.userId !== user.id)
    return authResponse({ error: "account_changed" }, 409);
  if (!Array.isArray(body.mutations) || body.mutations.length > 100)
    return authResponse({ error: "invalid" }, 400);
  // A permanently invalid mutation is answered as "rejected" so the client
  // drops it; it must not block valid changes queued behind it forever.
  const accepted = [],
    results = [];
  for (const mutation of body.mutations) {
    try {
      validateMutation(mutation);
      accepted.push(mutation);
    } catch {
      if (typeof mutation?.id === "string" && mutation.id.length <= 120)
        results.push({ id: mutation.id, status: "rejected" });
    }
  }
  try {
    for (const mutation of accepted)
      results.push(await applyMutation(env, user.id, mutation));
    return authResponse({
      userId: user.id,
      results,
      ...(await snapshot(env, user.id)),
    });
  } catch {
    // Storage errors are transient: the client keeps the batch and retries.
    return authResponse({ error: "unavailable" }, 503);
  }
}
