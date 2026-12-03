// Cross-note retrieval for the reader AI chat. The sidebar answers from the
// open note and pulls in other notes the question names or points to; the
// homepage chat ("全部笔记") always searches the whole catalog.
import { NoteReader } from "./note-reader.js";
import { fold, foldWithMap } from "./search-text.js";
import { noteBlocks, protectMarkdownMath } from "../../docs/note-anchors.js";
import { decodeTranscript } from "../../docs/cipher.js";

const encoder = new TextEncoder();
const decoder = new TextDecoder();
export const byteLength = (text) => encoder.encode(text).length;
export function clipBytes(text, limit) {
  const data = encoder.encode(text);
  if (data.length <= limit) return text;
  let end = Math.max(0, limit);
  while (end > 0 && (data[end] & 0xc0) === 0x80) end--;
  return decoder.decode(data.subarray(0, end));
}

// Words that refer to "another note" rather than to course content.
const REFERENCE = /(别的|其他|其它|另一|另外|另几|之前|以前|前面|上一?节|上一?次|上一?讲|下一?节|下一?讲|那篇|哪篇|哪几篇|哪节|几篇|所有|全部|各节|各篇|往期|跨)(的)?(笔记|课|节|讲|章|篇|内容)|笔记(里|中)(还|也|有没有|哪里)|(第\s*[0-9一二三四五六七八九十百]+\s*(章|讲|节|周|次课))|\d{1,2}\s*[月./-]\s*\d{1,2}\s*日?/u;
const FILLER = /什么是|是什么|为什么|为何|怎么样|怎么|如何|哪些|哪个|哪里|是否|请问|有关|关于|帮我|帮忙|一下|讲讲|讲一下|解释|说明|总结|介绍|对比|比较|区别|联系|结合|根据|参考|看看|告诉我|能不能|可不可以|有没有|别的|其他|其它|另一篇|另外|之前|以前|前面|上一?节课?|上一?次课?|那篇|哪篇|这篇|本篇|所有|全部|笔记里|笔记中|笔记|内容|课程|里面|什么|中的|的|了|吗|呢|吧|啊|一个|我们|提到|涉及|用到|有关系/gu;

// English function words and instructions that never identify course content.
const ENGLISH_FILLER = /^(a|an|the|is|are|was|were|be|been|am|do|does|did|what|which|who|whom|how|why|when|where|whose|with|without|of|to|in|on|at|by|for|from|as|and|or|but|not|it|its|this|that|these|those|there|here|please|repeat|again|answer|answers|reply|short|one|two|sentence|sentences|word|words|can|could|would|should|will|you|me|my|your|we|our|give|tell|explain|describe|say|about|into|than|then|also|just|only|some|any|use|uses|used|typical|typically)$/i;
// Follow-ups that lean on what was said before ("重复一下", "它的单位呢", "Repeat the frequency").
const FOLLOW_UP = /^(那|那么|它|它们|这|这个|这些|那个|那些|上面|刚才|前面|继续|再|还有|然后|所以|同样|换句话|也就是)|它|这个|那个|上面|上述|刚才|前面(说|讲|提)|再(说|讲|解释|重复|列|写|给)|重复|继续|接着|\b(repeat|again|above|previous|earlier)\b/iu;
// Questions about earlier conversations rather than about notes.
const OTHER_CONVERSATION = /(之前|以前|上次|上回|那次|早先|昨天|前几天|别的|其他|其它|另一个|另外的?|历史)(的)?(对话|聊天|会话|问答|提问|问题)|(我|之前|以前|上次|曾经|早先|昨天)(也)?(问过|聊过|提过|说过|讨论过|问的|问了)|(你|之前|以前|上次)(说过|讲过|回答过|答过|提到过)|(之前|以前|上次|上回|那次|早先|昨天|前几天)((你|我|我们|咱们)(问|说|聊|讲|提|讨论|回答|解释)|(问|说|聊|提|讨论))(的|过|到|了)|记得.{0,8}(问|说|聊|讲)/u;

export function mentionsOtherNotes(question) {
  return REFERENCE.test(String(question || ""));
}
export const mentionsClassroom = question => /老师.{0,14}(说|讲|原话|原文|提到)|课堂.{0,5}(原文|转写|录音)|教师.{0,14}(说|讲)|讲课原文/u.test(question);
function namedDates(question) {
  const text = String(question).normalize("NFKC");
  const dates = [];
  for (const match of text.matchAll(/(?<![\d./-])(?:(\d{4})\s*[年./-]\s*)?(\d{1,2})\s*([月./-])\s*(\d{1,2})(?![\d./-])(?:\s*([日号]))?/gu)) {
    const [label, year, m, separator, d, suffix] = match;
    const month = Number(m), day = Number(d);
    if (month < 1 || month > 12 || day < 1 || day > new Date(Date.UTC(Number(year || 2000), month, 0)).getUTCDate()) continue;
    if (!year && separator !== "月" && !suffix &&
      /^\s*(?:[\dA-Za-zµμ%°℃]|赫兹|千赫|兆赫|吉赫|伏特|安培|瓦特|米|秒)/u.test(text.slice(match.index + label.length))) continue;
    dates.push([year, month, day]);
  }
  return dates;
}
export function lessonPeriods(question) {
  const text = String(question);
  const hasNamedDate = namedDates(text).length > 0;
  const periods = new Set();
  for (const { 0: period, index } of text.matchAll(/上节课|上一节|上(?:一)?次课|最近(?:的)?一节|昨天|今天|本周/gu)) {
    const calendar = /^(昨天|今天|本周)$/.test(period);
    if (hasNamedDate && calendar) {
      const next = text.slice(index + period.length);
      const before = text.slice(0, index);
      if (!/^\s*(?:的?(?:课|课堂|笔记|讲的)|[和与跟及、])/u.test(next) &&
        !(/[和与跟及、]\s*$/u.test(before) && namedDates(before).length)) continue;
    }
    periods.add(calendar ? period : "上节课");
  }
  return [...periods];
}

const courseKey = value => fold(value || "").toLowerCase().replace(/微型计算机|微计算机|微型机/g, "微机");
const WEAK_COURSE_MATCH = 1;
function aliasScore(query, alias, weight) {
  if (!query.includes(alias)) return 0;
  return query.replaceAll(alias + "意义", "").includes(alias) ? weight : WEAK_COURSE_MATCH;
}

function courseScore(course, query) {
  const name = courseKey(course);
  const base = course.normalize("NFKC").trim().replace(/(?:\s*\([^()]*\)|\s+[A-Za-z])+$/u, "");
  const roots = courseKey(base).split(/与|及/u).filter(part => part.length >= 2);
  let score = name.length >= 2 ? aliasScore(query, name, 4 * name.length) : 0;
  for (const root of roots) {
    const short = root.replace(/(?:原理|课|学)$/u, "");
    for (const alias of [root, short]) {
      if (alias.length >= 2) score = Math.max(score, aliasScore(query, alias, 2 * alias.length));
    }
    for (let length = root.length - 1; length >= 2; length--) {
      score = Math.max(score, aliasScore(query, root.slice(0, length), length));
    }
  }
  return score;
}
const lessonDate = meta => /^\d{4}-\d{2}-\d{2}(?=$|[T\s])/.exec(meta.date || "")?.[0] || "";
function matchesNamedDate(date, [year, month, day]) {
  const [y, m, d] = date.split("-");
  return (!year || y === year) && Number(m) === month && Number(d) === day;
}

export async function recentLessonNotes(env, { question, periods = lessonPeriods(question), noteId, now = Date.now(), reader = new NoteReader(env) }) {
  if (!periods.length) return [];
  try {
    const catalog = await reader.catalog();
    const query = courseKey(question);
    const matches = (catalog.courses || []).map(course => ({ course, score: courseScore(course, query) }))
      .filter(match => match.score).sort((a, b) => b.score - a.score);
    const openCourse = catalog.notes.find(meta => meta.id === noteId)?.course;
    const includeGlobal = !openCourse && !matches.some(({ score }) => score > WEAK_COURSE_MATCH);
    const courses = [...new Set([openCourse, ...matches.map(({ course }) => course)].filter(Boolean))].slice(0, 3);
    if (!courses.length && query.includes("微机")) return [];
    const beijing = new Date(now + 8 * 3600000);
    const day = offset => new Date(beijing.getTime() - offset * 86400000).toISOString().slice(0, 10);
    const today = day(0);
    const limit = 4;
    const scoped = catalog.notes.filter(meta => {
      const date = lessonDate(meta);
      return date && date <= today && (includeGlobal || courses.includes(meta.course));
    }).sort((a, b) => lessonDate(b).localeCompare(lessonDate(a)) ||
      String(b.lessonAt || b.date).localeCompare(String(a.lessonAt || a.date)));
    const byCourse = (notes, count) => {
      if (!courses.length) return notes.slice(0, count);
      const candidates = includeGlobal && notes.length ? [...new Set([notes[0].course, ...courses])] : courses;
      const groups = candidates.slice(0, 3).map(course => notes.filter(meta => meta.course === course).slice(0, count));
      return Array.from({ length: count }, (_, index) => groups.flatMap(group => group[index] ? [group[index]] : [])).flat();
    };
    const ranges = periods.map(period => {
      if (period === "上节课") return byCourse(scoped, 1);
      const last = period === "昨天" ? day(1) : today;
      const first = period === "本周" ? day((beijing.getUTCDay() + 6) % 7) : last;
      return byCourse(scoped.filter(meta => {
        const date = lessonDate(meta);
        return date >= first && date <= last;
      }), limit);
    });
    for (const date of namedDates(question))
      ranges.push(byCourse(scoped.filter(meta => matchesNamedDate(lessonDate(meta), date)), limit));
    const ids = new Set();
    for (let i = 0; i < limit && ids.size < limit; i++) {
      for (const range of ranges) {
        if (range[i]) ids.add(range[i].id);
        if (ids.size === limit) break;
      }
    }
    return (await Promise.allSettled([...ids].map(id => reader.note(id))))
      .flatMap(result => result.status === "fulfilled" ? [result.value] : []);
  } catch {
    return [];
  }
}
// An English pronoun ("that", "it") only marks a follow-up when the question names at most one topic word.
const ENGLISH_POINTER = /\b(it|its|that|this|them|those|these|same)\b/i;
export function isFollowUp(question) {
  const text = String(question || ""), words = questionKeywords(text).split(" ").filter(Boolean);
  return FOLLOW_UP.test(text) || !words.length || (ENGLISH_POINTER.test(text) && words.length < 2);
}
export const mentionsOtherConversations = (question) => OTHER_CONVERSATION.test(String(question || ""));
// Follow-up words that are never the topic of a question.
const FOLLOW_UP_WORD = /^(那|那么|它|它们|这|这个|这些|那个|那些|上面|上述|刚才|前面|继续|接着|再|再说|再讲|再解释|再重复|再列|再写|再给|重复|还有|然后|所以|同样)$/u;
// Terms for matching earlier questions: the topic without the "我之前问过"
// phrase or follow-up words, with Chinese runs split into character pairs.
// A quoted follow-up word is the topic ("我之前问过「重复」吗").
const QUOTED = /[「『“‘"'《]([^」』”’"'》]+)[」』”’"'》]/gu;
export function recallTerms(question) {
  const text = String(question || "");
  const quoted = new Set([...text.matchAll(QUOTED)].flatMap((m) => questionKeywords(m[1]).split(" ")));
  const topic = text.replace(new RegExp(OTHER_CONVERSATION.source, "gu"), " ");
  const terms = new Set();
  for (const word of questionKeywords(topic).split(" ").filter((w) => w && (quoted.has(w) || !FOLLOW_UP_WORD.test(w)))) {
    const key = fold(word).toLowerCase(), chars = [...key];
    if (/[\u3400-\u9fff]/u.test(key) && chars.length > 2)
      for (let i = 0; i < chars.length - 1; i++) terms.add(chars[i] + chars[i + 1]);
    else terms.add(key);
  }
  return [...terms];
}

// Recent questions of the current conversation, newest first.
const priorQuestions = (history = []) => history.filter((m) => m.role === "user").map((m) => String(m.content || "")).reverse().slice(0, 3);
/**
 * Search words for a question read in its conversation: the question's own
 * words first, then words of the conversation's recent questions, so a
 * follow-up like "Repeat the frequency with the unit." still searches 8254.
 */
export function conversationQuery(question, history = []) {
  const seen = new Set(), words = [];
  for (const text of [question, ...priorQuestions(history)])
    for (const word of questionKeywords(text).split(" ").filter(Boolean)) {
      const key = fold(word).toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      words.push(word);
      if (words.length === 8) return words.join(" ");
    }
  return words.join(" ");
}
/** Question plus the conversation's recent questions, for choosing passages. */
export const retrievalText = (question, history = []) => [question, ...priorQuestions(history)].join("\n");

/** Content words of a natural-language question, as a space-separated search query. */
export function questionKeywords(question) {
  const cleaned = String(question || "").slice(0, 300)
    .replace(/[，。、；：？！“”‘’（）《》【】「」…,.;:?!"'()\[\]{}<>]/gu, " ")
    .replace(FILLER, " ");
  const seen = new Set(), words = [];
  for (const raw of cleaned.split(/\s+|(?<=[\u3400-\u9fff])[和与跟或](?=[\u3400-\u9fff])/u)) {
    const word = raw.replace(/^[是和与及跟或在把对从]+|[有是和与及跟或在中里]+$/gu, "");
    const key = fold(word).toLowerCase();
    if ([...key].length < 2 || seen.has(key) || ENGLISH_FILLER.test(word)) continue;
    seen.add(key);
    words.push(word);
    if (words.length === 6) break;
  }
  return words.join(" ");
}

// Titles, chapters and dates the question names verbatim.
function namedNotes(catalog, question, exclude, minTitleLength = 4) {
  const folded = fold(question);
  const dates = namedDates(question);
  const found = [];
  for (const meta of catalog.notes) {
    if (meta.id === exclude) continue;
    const title = fold(meta.title || "");
    const chapter = (meta.chapters || []).map((c) => fold(c)).some((c) => [...c].length >= 4 && folded.includes(c));
    const date = lessonDate(meta);
    const dated = date && dates.some(named => matchesNamedDate(date, named));
    const titled = [...title].length >= minTitleLength && folded.includes(title);
    if (!titled && !chapter && !dated) continue;
    const course = folded.includes(fold(meta.course || "")) ? 2 : 0;
    found.push({ meta, score: 10 * titled + 4 * chapter + 6 * dated + course });
  }
  return found.sort((a, b) => b.score - a.score);
}

/**
 * Notes besides `noteId` that the question should draw on. Returns at most
 * `limit` `{ meta, note }` pairs, most relevant first; never throws.
 */
export async function relatedNotes(env, { question, noteId = "", library = false, history = [], threadNotes = [], limit = library ? 4 : 3, reader = new NoteReader(env) }) {
  try {
    const catalog = await reader.catalog();
    const named = namedNotes(catalog, question, noteId);
    const ids = named.map(({ meta }) => meta.id);
    // A follow-up first reuses the notes this conversation already drew on.
    const followUp = history.length > 0 && isFollowUp(question);
    const earlier = threadNotes.filter((id) => id !== noteId);
    // A follow-up keeps some of the conversation's notes but leaves room for new search hits.
    const kept = followUp ? Math.ceil(limit / 2) : 0;
    ids.push(...earlier.slice(0, kept));
    const classroom = mentionsClassroom(question);
    if (library || named.length || classroom || mentionsOtherNotes(question) || (followUp && !noteId)) {
      const query = conversationQuery(question, history);
      if (query) {
        try {
          const result = await reader.search({ query, limit: limit + 2, includeSources: classroom });
          // Drop hits that match far fewer of the query's words than the best one.
          const strength = (hit) => (hit.matched?.length ?? 1) + 0.5 * (hit.partial?.length || 0);
          const hits = result.results.filter((hit) => hit.id !== noteId);
          const best = Math.max(0, ...hits.map(strength));
          for (const hit of hits) if (strength(hit) * 2 >= best) ids.push(hit.id);
        } catch {}
      }
    }
    if (followUp || library) ids.push(...earlier.slice(kept));
    const picked = [];
    for (const id of [...new Set(ids)]) {
      if (picked.length === limit) break;
      try { picked.push(await reader.note(id)); } catch {}
    }
    return picked;
  } catch {
    return [];
  }
}

function questionTerms(question) {
  const query = String(question || "").slice(0, 200);
  const folded = fold(query).toLowerCase(), set = new Set();
  for (const run of folded.replace(/[^\u3400-\u9fff]+/g, "|").split("|").filter(Boolean))
    for (let i = 0; i + 1 < run.length; i++) set.add(run.slice(i, i + 2));
  for (const part of query.split(/\s+/))
    for (const word of fold(part).match(/[a-z][a-z0-9]{2,}/g) || []) set.add(word);
  return [...set].slice(0, 40);
}

export async function rankedTranscripts(documents, question, linkedSources, { topic = question, primaryNoteId = "", lesson = false } = {}) {
  const requested = new Set(Array.from(String(topic || "").normalize("NFKC")
    .matchAll(/(?:课堂(?:原文|转写|录音)?\s*|\b)S\s*(\d+)\b/gi), match => match[1]));
  const named = requested.size ? namedNotes({ notes: documents.map(({ meta }) => meta) }, topic, "", 2) : [];
  const explicitNoteId = !named.length ? (lesson && documents.length === 1 ? documents[0].meta.id : primaryNoteId)
    : named[0].score !== named[1]?.score ? named[0].meta.id : "";
  const keywords = questionTerms(String(question || "").slice(0, 300)
    .replace(/课堂原文|课堂转写|课堂录音|当时|老师|原话|原文|是怎么说|说过|说|请找|去找|给我|这个题目/gu, " ")
    .replace(FILLER, " "));
  const candidates = documents.flatMap(({ meta, note }) => (note.sources || []).flatMap(source => {
    const id = String(source.id);
    return /^\d+$/.test(id) && source.cipher ? [{ noteId: meta.id, id, cipher: source.cipher }] : [];
  }));
  const hits = [];
  for (let i = 0; i < candidates.length; i += 16) {
    const batch = await Promise.all(candidates.slice(i, i + 16).map(async ({ noteId, id, cipher }) => {
      let text;
      try { text = (await decodeTranscript(cipher, noteId, "source-" + id, "note")).trim(); }
      catch { return; }
      if (!text) return;
      let best, score = 0;
      for (let start = 0; start < text.length; start += 240) {
        const slice = text.slice(start, start + 360), folded = foldWithMap(slice);
        const positions = keywords.map(word => folded.text.indexOf(word)).filter(at => at >= 0);
        if (positions.length > score) {
          const from = Math.max(0, folded.map[Math.min(...positions)] - 25);
          best = slice.slice(from, from + 190);
          score = positions.length;
        }
      }
      const linked = linkedSources.has(noteId + ":" + id);
      const requestedId = requested.has(id);
      const explicit = requestedId && noteId === explicitNoteId;
      if (best || explicit || ((linked || lesson) && !requestedId)) return { noteId, id, text: best || text.slice(0, 360), score, linked, explicit };
    }));
    hits.push(...batch.filter(Boolean));
  }
  return hits.sort((a, b) => Number(b.explicit) - Number(a.explicit) || b.score - a.score || Number(b.linked) - Number(a.linked));
}

function citationMathRanges(raw) {
  const { tokens } = protectMarkdownMath(raw);
  if (!raw.includes("\n")) return tokens;
  for (const match of raw.matchAll(/\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]/g)) {
    if (match[0].includes("\n")) tokens.push({ start: match.index, raw: match[0] });
  }
  return tokens.sort((a, b) => a.start - b.start || b.raw.length - a.raw.length);
}

function mathBoundary(tokens, end, limit = end) {
  for (const { start, raw } of tokens) {
    if (start >= end) break;
    const close = start + raw.length;
    if (end < close) return close <= limit ? close : start;
  }
  return end;
}

function citationPreview(block, raw, tokens, truncated) {
  const max = 640;
  if (block.type === "math") return raw.length <= max ? raw : "…";
  if (!tokens.length) return;
  const end = mathBoundary(tokens, Array.from(raw).slice(0, 110).join("").length, Math.min(raw.length, max));
  if (!truncated && end === raw.length) return raw;
  if (block.type === "table") {
    let rowEnd = raw.lastIndexOf("\n", end);
    const firstRowStart = raw.indexOf("\n", raw.indexOf("\n") + 1) + 1;
    if (firstRowStart > 0 && rowEnd < firstRowStart) {
      const nextBreak = raw.indexOf("\n", firstRowStart);
      const firstRowEnd = nextBreak < 0 ? raw.length : nextBreak;
      if (firstRowEnd <= max) rowEnd = firstRowEnd;
    }
    if (!truncated && rowEnd === raw.length) return raw;
    const table = raw.slice(0, Math.max(0, rowEnd));
    return table.includes("\n") ? table + "\n\n…" : "…";
  }
  return raw.slice(0, end).trimEnd() + "…";
}

export function citationExcerpts(note, question, focus, budget) {
  const { units, blocks } = noteBlocks(note.markdown, { sourceIds: (note.sources || []).map(source => source.id), listMarkdown: true });
  const byId = new Map(blocks.map(block => [block.id, block]));
  const quote = focus?.quote?.slice(0, 180), keywords = questionTerms(question);
  const scoreOf = raw => {
    const lower = raw.toLowerCase();
    return (quote && raw.includes(quote) ? 100 : 0) + keywords.filter(word => lower.includes(word)).length;
  };
  const ranked = [];
  for (const [index, unit] of units.entries()) {
    if (!unit.shape) continue;
    const block = byId.get(unit.shape.id || unit.shape.list?.[0]?.id);
    if (!block) continue;
    const raw = unit.raw.trim();
    ranked.push({ index, block, raw, score: scoreOf(raw), list: unit.shape.list });
  }
  const order = (a, b) => a.index - b.index || (a.itemIndex ?? 0) - (b.itemIndex ?? 0);
  const rank = (a, b) => b.score - a.score || order(a, b);
  ranked.sort(rank);
  let left = budget + 2;
  const selected = [];
  const include = (entry) => {
    const anchor = `【引用锚点 #block-${entry.block.id}】\n`;
    const room = left - byteLength(anchor) - 2;
    if (room <= 0) return false;
    const bytes = byteLength(entry.raw);
    if (bytes > room && (entry.block.type !== "paragraph" || room < 50)) return false;
    const tokens = citationMathRanges(entry.raw);
    const end = bytes <= room ? entry.raw.length : mathBoundary(tokens, clipBytes(entry.raw, room).length);
    const raw = entry.raw.slice(0, end).trimEnd();
    if (!raw) return false;
    const snippetMarkdown = citationPreview(entry.block, raw, tokens, end < entry.raw.length);
    selected.push({ ...entry, text: anchor + raw, snippetMarkdown });
    left -= byteLength(anchor + raw) + 2;
    return true;
  };
  for (let i = 0; i < ranked.length; i++) {
    const entry = ranked[i];
    if (include(entry) || !entry.list) continue;
    const items = entry.list.map((item, itemIndex) => {
      const raw = item.raw.trim(), score = scoreOf(raw);
      return { index: entry.index, itemIndex, block: byId.get(item.id), raw, score };
    });
    const matches = items.filter(item => item.score > 0);
    const candidates = matches.length ? matches : items;
    if (candidates.length) {
      const remaining = ranked.splice(i + 1);
      ranked.push(...remaining.concat(candidates).sort(rank));
    }
  }
  selected.sort(order);
  return {
    text: selected.map(entry => entry.text).join("\n\n"),
    passages: selected.map(({ block, snippetMarkdown }) => ({
      blockId: block.id, type: block.type,
      heading: (block.type === "heading" ? block.text : block.path.at(-1) || "").slice(0, 100),
      snippet: block.text.slice(0, 110),
      ...(snippetMarkdown ? { snippetMarkdown } : {}),
    })),
  };
}

/** Prompt-ready excerpts of related notes, splitting `budget` bytes by rank. */
export const lessonNoteLabel = ({ course, date, title }) => [course, date, title].filter(Boolean).join(" · ");

export function relatedExcerpts(related, question, budget, { lesson = false } = {}) {
  const out = [];
  let left = budget;
  related.forEach(({ meta, note }, index) => {
    const title = lesson ? lessonNoteLabel(meta) : [meta.course, meta.title, meta.date].filter(Boolean).join(" · ");
    // Matches the "### title（笔记 id：…）" header buildAIPrompt renders, plus separators.
    const header = byteLength(`### ${title}（笔记 id：${meta.id}）\n\n\n`);
    const share = Math.floor(left / (related.length - index));
    if (share < header + 100) return;
    const { text, passages } = citationExcerpts(note, question, null, share - header);
    if (!text.trim()) return;
    out.push({ id: meta.id, title, text, passages });
    left -= byteLength(text) + header;
  });
  return out;
}

export const referenceList = (related, excerpts = []) =>
  related.map(({ meta }) => {
    const passages = excerpts.find(note => note.id === meta.id)?.passages || [];
    return { id: meta.id, title: meta.title || "", course: meta.course || "", date: meta.date || "",
      ...(passages.length ? { passages } : {}) };
  });

/** Prompt-ready recalled turns within `budget` UTF-8 bytes, newest-best first. */
export function memoryExcerpts(memory, budget) {
  const out = [];
  let left = budget;
  for (const turn of memory) {
    const date = new Date(turn.createdAt || 0);
    const when = `${date.getUTCMonth() + 1}/${date.getUTCDate()}`;
    const question = clipBytes(String(turn.question || ""), 400);
    const room = left - byteLength(`### ${when} 问：${question}\n答：\n\n`) - 16;
    if (room < 120) break;
    const answer = clipBytes(String(turn.answer || ""), Math.min(1500, room));
    out.push({ when, question, answer });
    left -= byteLength(`### ${when} 问：${question}\n答：${answer}\n\n`);
  }
  return out;
}
