const SAFE_DATA_IMAGE = /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$/;
const MAX_DATA_IMAGE_LENGTH = 4 * 1024 * 1024 + 64;
const SAFE_NOTE_IMAGE_PATH = /^\/sharingnotes\/data\/images\/[a-f0-9]{64}\.png$/;
const IMAGE_PLACEHOLDER_SUFFIX = /(?:^|\n)\[图片 ×[1-4]\]$/;

export const AI_IMAGE_CACHE_DB = "sharingnotes-ai-images-v1";
export const AI_IMAGE_CACHE_STORE = "turns";
export const MAX_IMAGE_CACHE_ENTRIES = 80;
export const MAX_IMAGE_CACHE_BYTES = 32 * 1024 * 1024;

export function safeDataImage(src) {
  return typeof src === "string" && src.length <= MAX_DATA_IMAGE_LENGTH && SAFE_DATA_IMAGE.test(src);
}

export function safeNoteImageUrl(src) {
  if (typeof src !== "string" || !src) return false;
  if (/^\/?data\/images\/[a-f0-9]{64}\.png(?:\?cache=private)?$/.test(src)) return true;
  try {
    const expectedOrigin = typeof location === "object" && location?.origin ? location.origin : "https://site.invalid";
    const base = typeof location === "object" && location?.href ? location.href : expectedOrigin + "/";
    const url = new URL(src, base);
    if (url.origin !== expectedOrigin) return false;
    return SAFE_NOTE_IMAGE_PATH.test(url.pathname);
  } catch {
    return false;
  }
}

export function isDisplayableImage(src) {
  return safeDataImage(src) || safeNoteImageUrl(src);
}

export function hasImagePlaceholder(question) {
  return typeof question === "string" && IMAGE_PLACEHOLDER_SUFFIX.test(question);
}

export function displayImageQuestion(question, hasImages) {
  if (typeof question !== "string") return "";
  return hasImages ? question.replace(IMAGE_PLACEHOLDER_SUFFIX, "") : question;
}

export function turnDisplayImages(turn) {
  const source = turn?.images?.length ? turn.images
    : turn?.cachedImages?.length ? turn.cachedImages
    : [...(turn?.quote?.images || []), ...(turn?.uploads || [])];
  return source.filter(isDisplayableImage).slice(0, 4);
}

export function renderTurnImages(images, { compact = false, altPrefix = "发送的图片", onLoad } = {}) {
  const valid = (Array.isArray(images) ? images : []).filter(isDisplayableImage).slice(0, 4);
  if (!valid.length || typeof document === "undefined") return null;
  const group = document.createElement("div");
  group.className = "ai-turn-images" + (valid.length === 1 ? " is-single" : "") + (compact ? " is-compact" : "");
  group.dataset.count = String(valid.length);
  for (const [index, src] of valid.entries()) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ai-turn-image-button";
    const label = valid.length === 1 ? `查看${altPrefix}` : `查看${altPrefix}（第 ${index + 1} 张，共 ${valid.length} 张）`;
    button.setAttribute("aria-label", label);
    const img = document.createElement("img");
    img.className = "ai-turn-image";
    img.src = src;
    img.alt = valid.length === 1 ? altPrefix : `${altPrefix} ${index + 1}`;
    img.decoding = "async";
    if (typeof onLoad === "function") img.addEventListener("load", onLoad, { once: true });
    button.onclick = () => {
      if (typeof window !== "undefined" && typeof CustomEvent === "function") {
        window.dispatchEvent(new CustomEvent("sn-open-image", { detail: { src, alt: img.alt } }));
      }
    };
    button.append(img);
    group.append(button);
  }
  return group;
}

function cacheKey(userId, turnId) {
  return `${encodeURIComponent(userId)}:${turnId}`;
}

function entryBytes(images) {
  let total = 0;
  for (const src of images) total += src.length;
  return total;
}

function memoryBytes(map) {
  let total = 0;
  for (const entry of map.values()) total += entry.bytes;
  return total;
}

function reqPromise(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || Error("IndexedDB request failed"));
  });
}

function txDone(tx) {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onabort = () => reject(tx.error || Error("IndexedDB transaction aborted"));
    tx.onerror = () => reject(tx.error || Error("IndexedDB transaction error"));
  });
}

export function createTurnImageCache({
  indexedDB: providedIDB,
  maxEntries = MAX_IMAGE_CACHE_ENTRIES,
  maxBytes = MAX_IMAGE_CACHE_BYTES,
  now = () => Date.now(),
} = {}) {
  const memory = new Map();
  let openedFactory = null;
  let dbPromise = null;
  let writeQueue = Promise.resolve();

  function getIDB() {
    return providedIDB !== undefined ? providedIDB : (typeof globalThis === "object" ? globalThis.indexedDB : null);
  }

  function touchMemory(entry) {
    if (entry.bytes > maxBytes || maxEntries <= 0) return;
    memory.delete(entry.key);
    memory.set(entry.key, entry);
    while (memory.size > maxEntries || memoryBytes(memory) > maxBytes) {
      const oldest = memory.keys().next().value;
      if (oldest === undefined) break;
      memory.delete(oldest);
    }
  }

  async function openDB() {
    const factory = getIDB();
    if (!factory || typeof factory.open !== "function") return null;
    if (dbPromise && openedFactory === factory) return dbPromise;
    openedFactory = factory;
    dbPromise = new Promise((resolve) => {
      try {
        const request = factory.open(AI_IMAGE_CACHE_DB, 1);
        request.onupgradeneeded = () => {
          const db = request.result;
          const store = db.objectStoreNames.contains(AI_IMAGE_CACHE_STORE)
            ? request.transaction.objectStore(AI_IMAGE_CACHE_STORE)
            : db.createObjectStore(AI_IMAGE_CACHE_STORE, { keyPath: "key" });
          if (!store.indexNames.contains("by_updated")) store.createIndex("by_updated", "updatedAt");
          if (!store.indexNames.contains("by_user")) store.createIndex("by_user", "userId");
        };
        request.onsuccess = () => {
          const db = request.result;
          db.onversionchange = () => {
            db.close();
            if (openedFactory === factory) dbPromise = null;
          };
          resolve(db);
        };
        request.onerror = () => {
          if (openedFactory === factory) dbPromise = null;
          resolve(null);
        };
        request.onblocked = () => resolve(null);
      } catch {
        if (openedFactory === factory) dbPromise = null;
        resolve(null);
      }
    });
    return dbPromise;
  }

  async function pruneDB(db) {
    const tx = db.transaction(AI_IMAGE_CACHE_STORE, "readwrite");
    const done = txDone(tx);
    const store = tx.objectStore(AI_IMAGE_CACHE_STORE);
    const index = store.index("by_updated");
    let count = 0;
    let bytes = 0;
    await new Promise((resolve, reject) => {
      const cursorReq = index.openCursor(null, "prev");
      cursorReq.onsuccess = () => {
        const cursor = cursorReq.result;
        if (!cursor) return resolve();
        const record = cursor.value;
        const size = Number(record?.bytes) || entryBytes(record?.images || []);
        if (count < maxEntries && bytes + size <= maxBytes) {
          count += 1;
          bytes += size;
        } else {
          cursor.delete();
        }
        cursor.continue();
      };
      cursorReq.onerror = () => reject(cursorReq.error);
    });
    await done;
  }

  async function evictOldestFromDB(db, fraction = 0.5) {
    const tx = db.transaction(AI_IMAGE_CACHE_STORE, "readwrite");
    const done = txDone(tx);
    const store = tx.objectStore(AI_IMAGE_CACHE_STORE);
    const total = await reqPromise(store.count());
    const drop = Math.max(1, Math.ceil(total * fraction));
    const index = store.index("by_updated");
    let removed = 0;
    await new Promise((resolve, reject) => {
      const cursorReq = index.openCursor(null, "next");
      cursorReq.onsuccess = () => {
        const cursor = cursorReq.result;
        if (!cursor || removed >= drop) return resolve();
        cursor.delete();
        removed += 1;
        cursor.continue();
      };
      cursorReq.onerror = () => reject(cursorReq.error);
    });
    await done;
  }

  async function persistEntry(entry) {
    const db = await openDB();
    if (!db) return;
    const putOnce = async () => {
      const tx = db.transaction(AI_IMAGE_CACHE_STORE, "readwrite");
      const done = txDone(tx);
      tx.objectStore(AI_IMAGE_CACHE_STORE).put(entry);
      await done;
    };
    try {
      await putOnce();
    } catch (error) {
      if (error?.name === "QuotaExceededError") {
        try {
          await evictOldestFromDB(db, 0.5);
          await putOnce();
        } catch {}
      }
      return;
    }
    try {
      await pruneDB(db);
    } catch {}
  }

  function validRecord(record, userId, turnId) {
    if (!record || record.userId !== userId || record.turnId !== turnId || !Array.isArray(record.images)) return [];
    return record.images.filter(safeDataImage).slice(0, 4);
  }

  function save(userId, turnId, images) {
    if (typeof userId !== "string" || !userId || typeof turnId !== "string" || !turnId) return Promise.resolve([]);
    const valid = (Array.isArray(images) ? images : []).filter(safeDataImage).slice(0, 4);
    if (!valid.length) return Promise.resolve([]);
    const bytes = entryBytes(valid);
    if (bytes > maxBytes || maxEntries <= 0) return Promise.resolve([]);
    const entry = {
      key: cacheKey(userId, turnId),
      userId,
      turnId,
      images: valid,
      bytes,
      updatedAt: now(),
    };
    touchMemory(entry);
    writeQueue = writeQueue.then(() => persistEntry(entry)).catch(() => {});
    return writeQueue.then(() => [...valid]);
  }

  async function get(userId, turnId) {
    if (typeof userId !== "string" || !userId || typeof turnId !== "string" || !turnId) return [];
    const key = cacheKey(userId, turnId);
    const mem = memory.get(key);
    if (mem && mem.userId === userId && mem.turnId === turnId) {
      mem.updatedAt = now();
      touchMemory(mem);
      return [...mem.images];
    }
    await writeQueue.catch(() => {});
    const db = await openDB();
    if (!db) return [];
    try {
      const tx = db.transaction(AI_IMAGE_CACHE_STORE, "readonly");
      const done = txDone(tx);
      const record = await reqPromise(tx.objectStore(AI_IMAGE_CACHE_STORE).get(key));
      await done;
      const valid = validRecord(record, userId, turnId);
      if (!valid.length) return [];
      const ts = now();
      const entry = {
        key,
        userId,
        turnId,
        images: valid,
        bytes: entryBytes(valid),
        updatedAt: ts,
      };
      touchMemory(entry);
      if (!record.updatedAt || ts - record.updatedAt > 60_000) {
        writeQueue = writeQueue.then(async () => {
          const wdb = await openDB();
          if (!wdb) return;
          const wtx = wdb.transaction(AI_IMAGE_CACHE_STORE, "readwrite");
          const wdone = txDone(wtx);
          wtx.objectStore(AI_IMAGE_CACHE_STORE).put(entry);
          await wdone.catch(() => {});
        }).catch(() => {});
      }
      return [...valid];
    } catch {
      return [];
    }
  }

  async function hydrate(userId, turns) {
    if (typeof userId !== "string" || !userId || !Array.isArray(turns) || !turns.length) return false;
    let changed = false;
    const missing = [];
    for (const turn of turns) {
      if (!turn?.id || turn.images?.length || turn.cachedImages?.length) continue;
      const key = cacheKey(userId, turn.id);
      const mem = memory.get(key);
      if (mem && mem.userId === userId && mem.turnId === turn.id && mem.images.length) {
        mem.updatedAt = now();
        touchMemory(mem);
        turn.cachedImages = [...mem.images];
        changed = true;
      } else if (hasImagePlaceholder(turn.question) || turn.status === "pending") {
        missing.push(turn);
      }
    }
    if (!missing.length) return changed;
    await writeQueue.catch(() => {});
    const db = await openDB();
    if (!db) return changed;
    try {
      const tx = db.transaction(AI_IMAGE_CACHE_STORE, "readonly");
      const done = txDone(tx);
      const store = tx.objectStore(AI_IMAGE_CACHE_STORE);
      const records = await Promise.all(missing.map((turn) => reqPromise(store.get(cacheKey(userId, turn.id)))));
      await done;
      const ts = now();
      for (let index = 0; index < missing.length; index++) {
        const turn = missing[index];
        const valid = validRecord(records[index], userId, turn.id);
        if (!valid.length) continue;
        turn.cachedImages = valid;
        changed = true;
        touchMemory({
          key: cacheKey(userId, turn.id),
          userId,
          turnId: turn.id,
          images: valid,
          bytes: entryBytes(valid),
          updatedAt: ts,
        });
      }
    } catch {}
    return changed;
  }

  function reset() {
    memory.clear();
    dbPromise = null;
    openedFactory = null;
    writeQueue = Promise.resolve();
  }

  return { save, get, hydrate, reset, _memory: memory };
}

const defaultCache = createTurnImageCache();

export function saveTurnImages(userId, turnId, images) {
  return defaultCache.save(userId, turnId, images);
}

export function loadTurnImages(userId, turnId) {
  return defaultCache.get(userId, turnId);
}

export function hydrateTurnImages(userId, turns) {
  return defaultCache.hydrate(userId, turns);
}

export function selectedNoteImages(body, range) {
  return [...body.querySelectorAll("img.note-image")].filter(img => range.intersectsNode(img)).map(img => img.src).slice(0, 4);
}

export function retryImageDraft(turn) {
  return {
    quote: turn.quote ? { ...turn.quote, images: turn.images ? [] : [...(turn.quote.images || [])] } : null,
    uploads: [...(turn.images || turn.uploads || [])],
  };
}

export function retryImageQuestion(question) {
  return question.replace(/\n\[图片 ×[1-4]\]$/, "");
}

export const reattachImageMessage = "历史记录未保存原图，请重新添加图片后再发送。";

export async function prepareImage(blob) {
  if (!/^image\/(png|jpeg|webp|gif)$/.test(blob.type)) throw Error("请选择 PNG、JPEG、WebP 或 GIF 图片");
  if (blob.size > 20 * 1024 * 1024) throw Error("原始图片不能超过 20 MiB");
  const bitmap = await createImageBitmap(blob);
  try {
    const scale = Math.min(1, 1568 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext("2d");
    const png = blob.type === "image/png" && blob.size < 512 * 1024;
    if (!png) { context.fillStyle = "white"; context.fillRect(0, 0, canvas.width, canvas.height); }
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const url = canvas.toDataURL(png ? "image/png" : "image/jpeg", 0.85);
    if (url.length > 4 * 1024 * 1024) throw Error("处理后的图片超过 3 MiB");
    return url;
  } finally { bitmap.close(); }
}

export async function prepareNoteImage(src) {
  const url = new URL(src, location.href);
  if (url.origin !== location.origin || !/^\/sharingnotes\/data\/images\/[a-f0-9]{64}\.png$/.test(url.pathname)) throw Error("笔记图片地址无效");
  const response = await fetch(url, { credentials: "same-origin", redirect: "error" });
  if (!response.ok) throw Error("笔记图片读取失败，请重试");
  return prepareImage(await response.blob());
}
