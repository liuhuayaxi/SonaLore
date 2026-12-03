const bytes = hex => Uint8Array.from(hex.match(/../g), pair => parseInt(pair, 16));
const hex = input => Array.from(input, byte => byte.toString(16).padStart(2, "0")).join("");
const encoder = new TextEncoder();
const key = (secret, usage) => crypto.subtle.importKey("raw", bytes(secret), "AES-GCM", false, [usage]);
const params = (iv, id) => ({ name: "AES-GCM", iv, additionalData: encoder.encode(id) });

export async function encryptSnapshot(snapshot, id, secret) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const cipher = new Uint8Array(await crypto.subtle.encrypt(params(iv, id), await key(secret, "encrypt"), encoder.encode(JSON.stringify(snapshot))));
  let binary = "";
  for (let i = 0; i < cipher.length; i += 8192) binary += String.fromCharCode(...cipher.subarray(i, i + 8192));
  return hex(iv) + "." + btoa(binary);
}

export async function decryptSnapshot(payload, id, secret) {
  if (!/^[a-f0-9]{64}$/.test(secret)) throw Error("分享链接不完整");
  const [iv, cipher] = payload.split(".");
  const data = await crypto.subtle.decrypt(params(bytes(iv), id), await key(secret, "decrypt"), Uint8Array.from(atob(cipher), char => char.charCodeAt(0)));
  return JSON.parse(new TextDecoder().decode(data));
}
