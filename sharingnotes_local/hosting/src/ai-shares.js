import { authResponse } from "./auth.js";
import { authHtml } from "./auth-view.js";
import { readAIConversation } from "./ai-history.js";
import { readJSON, sameOrigin, seal, unseal } from "./secure-data.js";
import { encryptSnapshot } from "../../docs/ai-share-crypto.js";

export const shareId = /^[a-f0-9-]{36}$/;
const fields = "SELECT id,key_ciphertext FROM reader_ai_shares WHERE user_id=? AND thread_id=?";
const purpose = id => "ai-share-key:" + id;

export async function manageAIShare(request, env, user) {
  if (request.headers.get("X-Reader-Id") !== user.id) return authResponse({ error: "account_changed" }, 409);
  if (!["GET", "POST", "DELETE"].includes(request.method)) return authResponse({ error: "method" }, 405);
  let threadId;
  if (request.method === "GET") threadId = new URL(request.url).searchParams.get("thread");
  else {
    if (!sameOrigin(request)) return authResponse({ error: "origin" }, 403);
    try { ({ threadId } = await readJSON(request, 1024)); }
    catch { return authResponse({ error: "无效操作" }, 400); }
  }
  if (!shareId.test(threadId || "")) return authResponse({ error: "无效对话" }, 400);
  if (request.method === "DELETE") {
    await env.DB.prepare("DELETE FROM reader_ai_shares WHERE user_id=? AND thread_id=?").bind(user.id, threadId).run();
    return authResponse({ ok: true });
  }
  const readLink = async () => {
    const row = await env.DB.prepare(fields).bind(user.id, threadId).first();
    if (!row) return null;
    const key = await unseal(row.key_ciphertext, env.READER_CREDENTIAL_SECRET, user.id, purpose(row.id));
    return `/sharingnotes/ai-share/${row.id}#${key}`;
  };
  const existing = await readLink();
  if (request.method === "GET" || existing) return authResponse({ link: existing });
  let before = Number.MAX_SAFE_INTEGER, thread;
  const turns = [];
  let size = 0;
  do {
    const page = await readAIConversation(env, user.id, threadId, { before });
    if (!page) return authResponse({ error: "对话不存在或不能分享" }, 404);
    thread ??= page.thread;
    const entries = page.turns.flatMap(({ question, answer, status }) =>
      status === "completed" && answer ? [{ question, answer }] : []);
    size += new TextEncoder().encode(JSON.stringify(entries)).length;
    if (size > 520000 || turns.length + entries.length > 200)
      return authResponse({ error: "对话过长，无法创建完整公开快照" }, 413);
    turns.unshift(...entries);
    before = page.before;
  } while (before);
  if (!turns.length) return authResponse({ error: "没有可分享的已完成问答" }, 400);
  const id = crypto.randomUUID(), key = crypto.randomUUID().replaceAll("-", "") + crypto.randomUUID().replaceAll("-", "");
  const [keyCiphertext, snapshotCiphertext] = await Promise.all([
    seal(key, env.READER_CREDENTIAL_SECRET, user.id, purpose(id)),
    encryptSnapshot({ title: thread.title, turns }, id, key),
  ]);
  await env.DB.prepare(
    "INSERT INTO reader_ai_shares(id,user_id,thread_id,key_ciphertext,snapshot_ciphertext) VALUES(?,?,?,?,?) " +
    "ON CONFLICT(user_id,thread_id) DO NOTHING",
  ).bind(id, user.id, threadId, keyCiphertext, snapshotCiphertext).run();
  return authResponse({ link: await readLink() });
}

export async function publicAIShare(request, env, id, payload) {
  if (request.method !== "GET") return authResponse({ error: "method" }, 405);
  const row = await env.DB.prepare("SELECT snapshot_ciphertext FROM reader_ai_shares WHERE id=?").bind(id).first();
  const headers = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
  };
  if (!row || payload) return row
    ? authResponse({ ciphertext: row.snapshot_ciphertext }, 200, headers)
    : authResponse({ error: "分享不存在或已取消" }, 404, headers);
  const assets = '<link rel="stylesheet" href="/sharingnotes/ai-share.css?v=1"><link rel="stylesheet" href="/sharingnotes/vendor/katex/katex.min.css"><script defer src="/sharingnotes/vendor/katex/katex.min.js"></script><script type="module" src="/sharingnotes/ai-share-public.js?v=3"></script>';
  const content = '<article class="ai-shared"><h1>AI 对话分享</h1><p>本机只读快照</p><p id="share-status" role="status">正在读取分享…</p><div id="share-turns"></div></article>';
  return new Response(authHtml(content, { title: "AI 对话分享" }).replace("</head>", assets + "</head>"), {
    headers: { ...headers, "Content-Type": "text/html; charset=utf-8" },
  });
}
