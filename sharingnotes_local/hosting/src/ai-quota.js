import { AI_TIMING } from "./ai-timing.js";
const DAY = 86400000;
const UTC8 = 8 * 3600000;

export const policyFields = {
  daily_calls: [0, 10000], daily_tokens: [0, 100000000],
  cooldown_seconds: [0, 3600], concurrency: [1, 20],
  site_calls: [0, 10000], site_tokens: [0, 100000000], site_concurrency: [1, 50],
  input_limit: [4096, 200000], output_limit: [128, 32000],
};
export const overrideFields = ["daily_calls", "daily_tokens", "cooldown_seconds", "concurrency"];
export const chatLimitFields = ["auto", "max_tokens", "max_completion_tokens"];

export function quotaDay(now = Date.now()) {
  const local = now + UTC8;
  return { day: new Date(local).toISOString().slice(0, 10), resetAt: (Math.floor(local / DAY) + 1) * DAY - UTC8 };
}

export function readPolicy(env) {
  return env.DB.prepare("SELECT * FROM site_ai_policy WHERE id=1").first();
}

const quotaState = `
  WITH params(user_id,day,now,thread_id,turn_id) AS (VALUES (?,?,?,?,?)), state AS (
    SELECT p.*, a.user_id, a.day, a.now, a.thread_id, a.turn_id, COALESCE(e.paused,0) AS paused,
      COALESCE(e.daily_calls,p.daily_calls)+CASE WHEN e.bonus_day=a.day THEN e.bonus_calls ELSE 0 END AS user_calls,
      COALESCE(e.daily_tokens,p.daily_tokens)+CASE WHEN e.bonus_day=a.day THEN e.bonus_tokens ELSE 0 END AS user_tokens,
      COALESCE(e.cooldown_seconds,p.cooldown_seconds) AS user_cooldown,
      COALESCE(e.concurrency,p.concurrency) AS user_concurrency,
      -- A refunded early stop (released with tokens>0) is free for the reader
      -- but the upstream was still called, so it counts for the site budget
      -- and the cooldown.
      (SELECT COUNT(*) FROM site_ai_calls c WHERE c.day=a.day AND (c.state<>'released' OR c.tokens>0)) AS calls_site,
      (SELECT COALESCE(SUM(c.tokens),0) FROM site_ai_calls c WHERE c.day=a.day AND (c.state<>'released' OR c.tokens>0)) AS tokens_site,
      (SELECT COUNT(*) FROM site_ai_calls c WHERE c.day=a.day AND c.user_id=a.user_id AND c.state<>'released' AND c.failover=0) AS calls_user,
      (SELECT COALESCE(SUM(c.tokens),0) FROM site_ai_calls c WHERE c.day=a.day AND c.user_id=a.user_id AND c.state<>'released' AND c.failover=0) AS tokens_user,
      (SELECT MAX(c.started_at) FROM site_ai_calls c WHERE c.user_id=a.user_id AND (c.state<>'released' OR c.tokens>0)) AS last_start,
      (SELECT COUNT(*) FROM site_ai_calls c WHERE c.state<>'released' AND c.expires_at>0 AND c.expires_at>a.now) AS active_site,
      -- A settled failover or completed answer frees the reader at once;
      -- uncertain upstream work can still hold a site lease.
      (SELECT COUNT(*) FROM site_ai_calls c WHERE c.state<>'released' AND c.expires_at>0 AND c.expires_at>a.now
        AND c.user_id=a.user_id AND (c.state='reserved' OR (c.failover=0 AND COALESCE(c.outcome,'')<>'completed'))) AS active_user,
      EXISTS (SELECT 1 FROM site_ai_calls c WHERE c.user_id=a.user_id AND c.thread_id=a.thread_id
        AND c.turn_id=a.turn_id AND c.state<>'released') AS previously_sent
    FROM params a CROSS JOIN site_ai_policy p LEFT JOIN site_ai_entitlements e ON e.user_id=a.user_id
    WHERE p.id=1
  )`;

export function quotaSnapshot(env, userId, now = Date.now(), turn = null, { statistics = false } = {}) {
  const query = statistics ? quotaState.replaceAll('FROM site_ai_calls c WHERE', "FROM site_ai_calls c WHERE c.user_id NOT GLOB 'test:*' AND") : quotaState;
  return env.DB.prepare(query + " SELECT * FROM state")
    .bind(userId, quotaDay(now).day, now, turn?.threadId ?? null, turn?.id ?? null).first();
}

export function quotaLimit(state, tokens = 1) {
  if (!state.enabled) return "site_ai_disabled";
  if (state.paused) return "site_ai_account_paused";
  if (state.calls_user >= state.user_calls) return "site_ai_daily_calls";
  if (state.tokens_user + tokens > state.user_tokens) return "site_ai_daily_tokens";
  if (state.calls_site >= state.site_calls) return "site_ai_site_calls";
  if (state.tokens_site + tokens > state.site_tokens) return "site_ai_site_tokens";
  return "";
}

export const quotaMessages = {
  site_ai_disabled: "站点赠送 AI 暂未开放，可配置个人 API 后使用",
  site_ai_account_paused: "此账号的站点赠送额度已暂停",
  site_ai_daily_calls: "今日站点赠送次数已用完",
  site_ai_daily_tokens: "今日剩余 Token 不足以发出此请求",
  site_ai_site_calls: "站点今日赠送次数已用完",
  site_ai_site_tokens: "站点今日剩余 Token 不足以发出此请求",
  site_ai_cooldown: "调用间隔太短，请稍后再试",
  site_ai_concurrency: "已有 AI 请求正在处理，请稍后再试",
  site_ai_not_configured: "在设置 → AI 中配置个人 API 后即可使用",
  site_ai_changed: "AI 额度或配置已更新，请重新提交",
  site_ai_already_sent: "这条请求已经发送。如需再次调用，请新发一条消息",
  site_ai_context: "站点赠送 AI 需要打开一篇已发布的课程笔记",
  site_ai_input_limit: "问题太长，请缩短后重试",
};

export class QuotaError extends Error {
  constructor(code, status, retryAfter = 0) {
    super(quotaMessages[code]);
    this.code = code;
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

export function checkQuota(state, tokens = 1) {
  if (state.previously_sent) throw new QuotaError("site_ai_already_sent", 409);
  const limit = quotaLimit(state, tokens);
  if (limit) {
    const daily = /_(calls|tokens)$/.test(limit);
    const wait = daily ? Math.ceil((quotaDay(state.now).resetAt - state.now) / 1000) : 0;
    throw new QuotaError(limit, daily ? 429 : 403, wait);
  }
  if (state.active_user >= state.user_concurrency || state.active_site >= state.site_concurrency)
    throw new QuotaError("site_ai_concurrency", 429, 5);
  const wait = Math.ceil((state.last_start + state.user_cooldown * 1000 - state.now) / 1000);
  if (state.last_start !== null && wait > 0) throw new QuotaError("site_ai_cooldown", 429, wait);
}

const leaseEnd = (now, deadline) => Math.min(now + AI_TIMING.leaseDuration, deadline);

export async function reserveQuota(env, userId, turn, tokens, policy, primaryId, now = Date.now(), deadline = Infinity) {
  const attempt = crypto.randomUUID();
  const { day } = quotaDay(now);
  // The balances, live policy and credential identity are checked in the same
  // write that reserves both budgets. No Worker-local state participates.
  const result = await env.DB.prepare(quotaState + `
    INSERT INTO site_ai_calls(attempt_id,user_id,thread_id,turn_id,day,started_at,expires_at,state,reserved_tokens,tokens)
    SELECT ?, s.user_id, s.thread_id, s.turn_id, s.day, s.now, ?, 'reserved', ?, ? FROM state s
    WHERE s.enabled=1 AND s.paused=0 AND s.revision=? AND s.previously_sent=0
      AND s.calls_user<s.user_calls AND s.calls_site<s.site_calls
      AND s.tokens_user+?<=s.user_tokens AND s.tokens_site+?<=s.site_tokens
      AND s.active_user<s.user_concurrency AND s.active_site<s.site_concurrency
      AND (s.last_start IS NULL OR s.last_start+s.user_cooldown*1000<=s.now)
      AND EXISTS (SELECT 1 FROM site_ai_providers WHERE id=? AND priority=0)
      AND NOT EXISTS (
        SELECT 1 FROM reader_credentials c WHERE c.user_id=s.user_id
          AND (c.ai_ciphertext<>'' OR c.legacy_ai_ciphertext<>'')
      )
    ON CONFLICT DO NOTHING`)
    .bind(userId, day, now, turn.threadId, turn.id, attempt, leaseEnd(now, deadline), tokens, tokens,
      policy.revision, tokens, tokens, primaryId)
    .run();
  if (result.meta.changes === 1) return attempt;

  checkQuota(await quotaSnapshot(env, userId, now, turn), tokens);
  throw new QuotaError("site_ai_changed", 409);
}

export function watchQuotaLease(env, attempt, started, deadline) {
  const controller = new AbortController();
  let expiresAt = leaseEnd(started, deadline), heartbeat, expiry;
  let closed = false;
  const clear = () => {
    closed = true;
    clearTimeout(heartbeat);
    clearTimeout(expiry);
  };
  const lost = () => {
    clear();
    controller.abort(new QuotaError("site_ai_changed", 409));
  };
  const armExpiry = () => {
    clearTimeout(expiry);
    if (expiresAt < deadline) expiry = setTimeout(lost, Math.max(0, expiresAt - Date.now()));
  };
  const renew = async () => {
    const now = Date.now();
    if (closed || expiresAt >= deadline) return;
    if (now >= expiresAt) return lost();
    const next = leaseEnd(now, deadline);
    try {
      const result = await env.DB.prepare(
        "UPDATE site_ai_calls SET expires_at=? WHERE attempt_id=? AND state='reserved' AND expires_at>?",
      ).bind(next, attempt, now).run();
      if (closed) return;
      if (result.meta.changes !== 1 || Date.now() >= expiresAt) return lost();
      expiresAt = next;
      armExpiry();
    } catch {
      // A transient database failure never extends the previous lease.
    }
    if (!closed && expiresAt < deadline) heartbeat = setTimeout(renew, AI_TIMING.leaseHeartbeat);
  };
  armExpiry();
  if (expiresAt < deadline) heartbeat = setTimeout(renew, AI_TIMING.leaseHeartbeat);
  return { signal: controller.signal, clear };
}

export async function markQuotaFailover(env, attempt) {
  const result = await env.DB.prepare("UPDATE site_ai_calls SET failover=1 WHERE attempt_id=? AND state='reserved'")
    .bind(attempt).run();
  if (result.meta.changes !== 1) throw new QuotaError("site_ai_changed", 409);
}

// Each reader may stop this many already-sent requests per day before the
// first visible text and have them refunded. Later early stops are billed like
// any other sent request, so repeating send-and-stop cannot spend the site's
// model budget for free.
export const EARLY_STOP_REFUNDS = 3;

export async function settleQuota(env, attempt, { sent, usage, outcome, awaitingUpstream = false, release = false }) {
  const measured = Number.isSafeInteger(usage) && usage > 0;
  const counted = measured ? "measured" : "estimated";
  if (!sent) {
    await env.DB.prepare(`
      UPDATE site_ai_calls SET state='released',tokens=0,outcome=?,expires_at=0
      WHERE attempt_id=? AND state='reserved'`)
      .bind(outcome, attempt).run();
    return;
  }
  // A sent request always keeps its tokens. An early stop within the daily
  // allowance is released (free for the reader); its tokens>0 marks that the
  // upstream was called, which keeps it in the site totals and cooldown.
  await env.DB.prepare(`
    UPDATE site_ai_calls SET
      state=CASE WHEN ? AND (SELECT COUNT(*) FROM site_ai_calls r WHERE r.user_id=site_ai_calls.user_id
        AND r.day=site_ai_calls.day AND r.state='released' AND r.tokens>0)<? THEN 'released' ELSE ? END,
      tokens=MAX(1,COALESCE(?,tokens)),outcome=?,
      expires_at=CASE WHEN ? THEN expires_at ELSE 0 END
    WHERE attempt_id=? AND state='reserved'`)
    .bind(Number(release), EARLY_STOP_REFUNDS, counted, measured ? usage : null, outcome,
      Number(awaitingUpstream && !release), attempt).run();
}
