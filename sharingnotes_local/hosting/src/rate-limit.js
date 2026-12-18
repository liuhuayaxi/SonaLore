import { digest } from "./auth.js";

// Fixed-window counters kept in D1 (reader_login_limits), shared by every
// Worker isolate. Keys are hashed so no raw IP address is stored.
export const windowOf = (now, size) => {
  const index = Math.floor(now / size);
  return { index, expiresAt: (index + 1) * size };
};

export async function takeSlot(env, name, limit, size, now = Date.now()) {
  const { index, expiresAt } = windowOf(now, size);
  const key = await digest(name + ":" + index);
  const row = await env.DB.prepare(`INSERT INTO reader_login_limits(key,attempts,expires_at) VALUES(?,1,?)
    ON CONFLICT(key) DO UPDATE SET attempts=attempts+1
    WHERE attempts<? RETURNING attempts`).bind(key, expiresAt, limit).first();
  // Expired counters are otherwise removed only at a successful sign-in.
  if (Math.random() < 0.01)
    await env.DB.prepare("DELETE FROM reader_login_limits WHERE expires_at<?").bind(now).run().catch(() => {});
  return row ? { key, expiresAt } : { limited: true, retryAfter: Math.max(1, Math.ceil((expiresAt - now) / 1000)) };
}

export function returnSlot(env, key) {
  return env.DB.prepare("UPDATE reader_login_limits SET attempts=attempts-1 WHERE key=? AND attempts>0")
    .bind(key).run();
}

export const clientAddress = (request) => request.headers.get("CF-Connecting-IP") || "unknown";
