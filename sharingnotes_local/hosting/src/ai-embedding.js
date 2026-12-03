// Sentence embeddings for semantic recall of earlier AI conversations.
// Vectors are quantized to int8 and stored sealed, like the text they describe.
export const EMBEDDING_MODEL = "@cf/baai/bge-m3";
const BATCH = 64, TIMEOUT_MS = 4000;

const quantize = (vector) => {
  let norm = 0;
  for (const x of vector) norm += x * x;
  norm = Math.sqrt(norm) || 1;
  return Int8Array.from(vector, (x) => Math.round((x / norm) * 127));
};

/** Embeds `texts`; null when Workers AI is not bound, slow or failing. */
export async function embed(env, texts) {
  if (!env.AI || !texts.length || texts.length > BATCH) return null;
  let timer;
  try {
    const result = await Promise.race([
      env.AI.run(EMBEDDING_MODEL, { text: texts }),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(Error("embedding_timeout")), TIMEOUT_MS);
      }),
    ]);
    const data = result?.data;
    if (!Array.isArray(data) || data.length !== texts.length) return null;
    return data.map(quantize);
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}
export const embeddingBatch = BATCH;

export function cosine(a, b) {
  if (!a || !b || a.length !== b.length) return 0;
  let dot = 0, aa = 0, bb = 0;
  for (let i = 0; i < a.length; i++) {
    dot += a[i] * b[i];
    aa += a[i] * a[i];
    bb += b[i] * b[i];
  }
  return aa && bb ? dot / Math.sqrt(aa * bb) : 0;
}

export const packVector = (vector) =>
  btoa(String.fromCharCode(...new Uint8Array(vector.buffer, vector.byteOffset, vector.length)));
export const unpackVector = (text) =>
  new Int8Array(Uint8Array.from(atob(text), (c) => c.charCodeAt(0)).buffer);
