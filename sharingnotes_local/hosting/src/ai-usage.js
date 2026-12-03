import { quotaDay, quotaSnapshot } from "./ai-quota.js";
import { authResponse, isTestReader } from "./auth.js";

export function recordPersonalAIUsage(env, userId, day, tokens) {
  if (isTestReader({id:userId})) return Promise.resolve();
  return env.DB.prepare(`
    INSERT INTO reader_ai_usage_days (user_id,day,calls,tokens,missing_token_calls)
    VALUES(?,?,1,?,?)
    ON CONFLICT(user_id,day) DO UPDATE SET
      calls=calls+1,
      tokens=tokens+excluded.tokens,
      missing_token_calls=missing_token_calls+excluded.missing_token_calls
  `).bind(userId, day, tokens ?? 0, Number(tokens === null)).run();
}

export async function aiUsage(env, userId, startDay, endDay) {
  const range = [userId, startDay, endDay];
  const [site, personal] = await Promise.all([
    env.DB.prepare(`SELECT COUNT(*) AS calls, COALESCE(SUM(tokens),0) AS tokens,
      COALESCE(SUM(CASE WHEN state IN ('reserved','estimated') THEN 1 ELSE 0 END),0) AS estimatedCalls
      FROM site_ai_calls WHERE user_id=? AND user_id NOT GLOB 'test:*' AND day>=? AND day<? AND state<>'released' AND failover=0`).bind(...range).first(),
    env.DB.prepare(`SELECT COALESCE(SUM(calls),0) AS calls, COALESCE(SUM(tokens),0) AS tokens,
      COALESCE(SUM(missing_token_calls),0) AS missingTokenCalls
      FROM reader_ai_usage_days WHERE user_id=? AND user_id NOT GLOB 'test:*' AND day>=? AND day<?`).bind(...range).first(),
  ]);
  return { site, personal };
}

export async function firstAIUsageDay(env, userId) {
  const first = await env.DB.prepare(`SELECT MIN(day) AS day FROM (
    SELECT MIN(day) AS day FROM site_ai_calls WHERE user_id=? AND user_id NOT GLOB 'test:*' AND state<>'released' AND failover=0
    UNION ALL SELECT MIN(day) FROM reader_ai_usage_days WHERE user_id=? AND user_id NOT GLOB 'test:*')`).bind(userId, userId).first();
  return first?.day;
}

export async function readerAIUsage(request, env, user, now = Date.now()) {
  if (request.method !== "GET") return authResponse({ error: "method" }, 405);
  const { day, resetAt } = quotaDay(now);
  try {
    const [usage, quota] = await Promise.all([
      aiUsage(env, user.id, day, quotaDay(resetAt).day),
      env.LOCAL_READER ? null : quotaSnapshot(env, user.id, now).catch(() => null),
    ]);
    return authResponse({
      day, ...usage,
      giftedQuota: quota ? { used: user.id.startsWith('test:') ? 0 : quota.calls_user, limit: quota.user_calls, resetAt } : null,
    });
  } catch {
    return authResponse({ error: "AI 用量暂时无法读取，请重试" }, 503);
  }
}
