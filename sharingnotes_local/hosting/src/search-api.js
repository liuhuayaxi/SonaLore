import { NoteReader, MAX_SEARCH_OFFSET, assertSearchOffset } from "./note-reader.js";
import { fetchData, fromD1 } from "./published-data.js";
import { openLibrary } from "./search-library.js";
import { authResponse } from "./auth.js";

const MAX_QUERY_LENGTH = 200;
const MAX_LIMIT = 50;

const isInputError = (message) =>
  message.startsWith("请输入要检索的关键词") ||
  message.startsWith("没有课程") ||
  message.startsWith("课程名");

function parseIntegerParam(url, name, { defaultValue, min, max }) {
  const raw = url.searchParams.get(name);
  if (raw === null) return defaultValue;
  if (!/^(?:0|[1-9]\d*)$/.test(raw)) throw Error("invalid_pagination");
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value < min || value > max) throw Error("invalid_pagination");
  return value;
}

/**
 * Handle `GET /api/search` for signed-in readers backed by D1/R2 search.
 *
 * Query parameters:
 *   - `q`: required search query (trimmed; truncated to 200 chars)
 *   - `course`: optional course filter
 *   - `chapter`: optional chapter filter (supports `__unassigned__`)
 *   - `sources`: `"0"` excludes classroom transcripts; default includes them
 *   - `limit`: 1..50 (default 20)
 *   - `offset`: 0..200 (default 0)
 *   - `ready=1`: no search yet, only have everything in memory for the next one
 *
 * Returns `{ error: "search_unavailable" }` (503) when D1 is inactive so the
 * frontend can fall back to the local search index.
 */
// `user` is null for an anonymous reader, who searches note text only:
// classroom transcripts stay behind sign-in whatever `sources` asks for.
// `library` is what worker.js began to open while the session was looked up.
export async function searchApi(request, env, user, ctx, library) {
  if (request.method !== "GET")
    return authResponse({ error: "method_not_allowed" }, 405, { Allow: "GET" });

  if (!env.LOCAL_READER && !fromD1(env))
    return authResponse({ error: "search_unavailable" }, 503);

  const url = new URL(request.url);
  if (url.searchParams.get("ready") === "1") {
    if (fromD1(env)) {
      const opened = await (library || openLibrary(env, ctx)).catch(() => null);
      if (user) await opened?.sources().catch(() => null);
    } else {
      // The local snapshot uses SQLite and the cached classroom source index.
      await Promise.allSettled([
        env.refreshSearch?.(),
        user && fetchData(env, url.origin, "/data/search-sources.json"),
      ]);
    }
    return new Response(null, { status: 204, headers: { "Cache-Control": "no-store" } });
  }
  const rawQuery = (url.searchParams.get("q") || "").trim();
  if (!rawQuery)
    return authResponse({ error: "query_required" }, 400);

  const query = rawQuery.slice(0, MAX_QUERY_LENGTH);
  const course = url.searchParams.get("course") || "";
  const chapter = url.searchParams.get("chapter") || "";
  const rawSources = url.searchParams.get("sources");
  const includeSources = Boolean(user) && rawSources !== "0" && rawSources !== "false";
  let limit, offset;
  try {
    limit = parseIntegerParam(url, "limit", { defaultValue: 20, min: 1, max: MAX_LIMIT });
    offset = parseIntegerParam(url, "offset", { defaultValue: 0, min: 0, max: MAX_SEARCH_OFFSET });
    assertSearchOffset(offset);
  } catch {
    return authResponse({ error: "invalid_pagination" }, 400);
  }

  try {
    const reader = new NoteReader(env, ctx, library);
    // Readers go to the section of a hit; only links given to others name its paragraph.
    const result = await reader.search({ query, course, chapter, limit, offset, includeSources, blocks: false });
    return authResponse(result);
  } catch (err) {
    const message = err?.message || "搜索出错";
    const status = isInputError(message) ? 400 : 503;
    return authResponse({ error: "search_error", message }, status);
  }
}
