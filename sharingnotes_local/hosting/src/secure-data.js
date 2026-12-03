const encoder = new TextEncoder();
const b64 = (bytes) => {
  let binary = "";
  for (let at = 0; at < bytes.length; at += 0x8000)
    binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  return btoa(binary);
};
const unb64 = (value) => Uint8Array.from(atob(value), (c) => c.charCodeAt(0));
async function keyFor(secret) {
  if (typeof secret !== "string" || secret.length < 32)
    throw Error("credential_key_unavailable");
  return crypto.subtle.importKey(
    "raw",
    await crypto.subtle.digest("SHA-256", encoder.encode(secret)),
    "AES-GCM",
    false,
    ["encrypt", "decrypt"],
  );
}
export async function seal(value, secret, userId, purpose) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const encrypted = new Uint8Array(
    await crypto.subtle.encrypt(
      {
        name: "AES-GCM",
        iv,
        additionalData: encoder.encode(`${userId}:${purpose}:v1`),
      },
      await keyFor(secret),
      encoder.encode(value),
    ),
  );
  return `v1.${b64(iv)}.${b64(encrypted)}`;
}
export async function unseal(value, secret, userId, purpose) {
  if (!value) return "";
  const [version, iv, cipher] = value.split(".");
  if (version !== "v1") throw Error("credential_format");
  return new TextDecoder().decode(
    await crypto.subtle.decrypt(
      {
        name: "AES-GCM",
        iv: unb64(iv),
        additionalData: encoder.encode(`${userId}:${purpose}:v1`),
      },
      await keyFor(secret),
      unb64(cipher),
    ),
  );
}
export async function readJSON(request, limit = 131072) {
  if (Number(request.headers.get("Content-Length") || 0) > limit)
    throw Error("size");
  const reader = request.body?.getReader();
  if (!reader) throw Error("invalid");
  const chunks = [];
  let size = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > limit) {
      await reader.cancel();
      throw Error("size");
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.length;
  }
  return JSON.parse(new TextDecoder().decode(bytes));
}
export const sameOrigin = (request) =>
  request.headers.get("Origin") === new URL(request.url).origin;

export function validateEndpoint(value) {
  let url;
  try { url = new URL(value); }
  catch { throw Error("endpoint"); }
  const host = url.hostname.toLowerCase();
  if (
    url.protocol !== "https:" || url.username || url.password || url.hash || url.search ||
    (url.port && url.port !== "443") || host.endsWith(".") || !host.includes(".") ||
    /^[\d.]+$/.test(host) || host.includes(":") ||
    /(^|\.)(localhost|local|internal|home|lan|test|invalid|example|onion)$/.test(host)
  ) throw Error("endpoint");
  return url.href.replace(/\/+$/, "");
}
