// Content anchors shared by the reader and the Worker.
//
// Both sides derive the same "blocks" from the published Markdown: headings,
// paragraphs, list items, tables, display formulas, quotes and code. Every
// block has a canonical selectable text (inline formatting removed, formulas
// as their TeX source, source-citation links left out, whitespace collapsed).
// Offsets are UTF-16 indexes into that text. The browser maps native
// selections onto it; the Worker verifies and relocates anchors against the
// current published snapshot without a DOM.
import { Marked } from "./vendor/marked/marked.esm.js";

export const ANCHOR_CONTEXT = 32;
const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---------------------------------------------------------------- math text
export function canonicalMathExpression(value) {
  const subscriptDigits = { "₀":"0", "₁":"1", "₂":"2", "₃":"3", "₄":"4", "₅":"5", "₆":"6", "₇":"7", "₈":"8", "₉":"9" };
  let text = String(value || "").trim()
    .replace(/([A-Za-zΑ-Ωα-ω])([₀₁₂₃₄₅₆₇₈₉]+)/g, (_all, symbol, digits) => `${symbol}_${[...digits].map((digit) => subscriptDigits[digit]).join("")}`)
    // TeX commands consume following letters: πa must become \pi a, not \pia.
    .replace(/([θλπΔ])(?=[A-Za-z])/g, "$1 ")
    .replaceAll("θ", "\\theta").replaceAll("λ", "\\lambda")
    .replaceAll("π", "\\pi").replaceAll("Δ", "\\Delta")
    .replace(/\bn([012])\b/g, "n_$1")
    .replaceAll("²", "^2").replaceAll("³", "^3")
    .replaceAll("≈", "\\approx ").replaceAll("≤", "\\le ").replaceAll("≥", "\\ge ")
    .replaceAll("×", "\\times ").replaceAll("÷", "\\div ")
    .replace(/(^|[^\\\w])(arcsin|sin|cos|tan)\b/g, "$1\\$2")
    .replace(/(^|[^\\])sqrt\(([^()]+)\)/gi, "$1\\sqrt{$2}")
    .replace(/√\(([^()]+)\)/g, "\\sqrt{$1}")
    .replace(/(\d+(?:\.\d+)?)\s*(?:度|°)/g, "$1^{\\circ}");
  return text.replace(/\s+/g, " ").trim();
}
export function isObviousMath(value) {
  // Keep identifiers, assignments and ordinary code intact. Ambiguous ASCII
  // expressions need explicit $ delimiters; an underscore alone is not math.
  if (!/[≈≠≤≥±×÷√∑∫°]|\\(?:frac|sqrt|sin|cos|tan|arcsin)\b/.test(value)) return false;
  const operands = value.replace(/\\(?:frac|sqrt|sin|cos|tan|arcsin|theta|lambda|pi|Delta|approx|le|ge|times|div|circ)\b/g, "")
    .replace(/\b(?:arcsin|sin|cos|tan|sqrt)\b/g, "");
  return /[\dA-Za-zΑ-Ωα-ω]/.test(value)
    && !/[A-Za-z]{3,}|[A-Za-z0-9]_[A-Za-z]{2,}/.test(operands)
    && !/[^\s\dA-Za-zΑ-Ωα-ω₀-₉²³≈≠≤≥±×÷√∑∫°度_{}()\[\].,+\-*/=^<>]/.test(operands);
}
export function mathWithReferences(value) {
  // Source citations are Markdown links, not TeX. AI notes sometimes put
  // them inside \text{}, where the fragment's # becomes a TeX parameter.
  const reference = /\[([^\]\r\n]+)\]\((#source-\d+)\)/g;
  let text = String(value).replace(/\\(?:text|textrm|textnormal)\{([^{}]*)\}/g, (raw, body) => {
    const remainder = body.replace(reference, "").replace(/[\s,，、;；]/g, "");
    return !remainder && body !== body.replace(reference, "") ? body.match(reference).join(" ") : raw;
  });
  // KaTeX supports the array alignment but not TeX's intercolumn @ spacing.
  // Only remove spacing directives; @{=} and other inserted values are kept.
  text = text.replace(/\\begin\{array\}\{((?:[lcr|\s]|@\{\\(?:quad|qquad|enspace)\})+)\}/g,
    (_raw, columns) => `\\begin{array}{${columns.replace(/@\{\\(?:quad|qquad|enspace)\}/g, "")}}`);
  const links = [], seen = new Set();
  text = text.replace(reference, (_raw, label, href) => {
    if (!seen.has(href)) {
      links.push(`<a href="${href}">${escapeHtml(label)}</a>`);
      seen.add(href);
    }
    return "";
  }).trim().replace(/(?:\\(?:quad|qquad|enspace)\s*)+$/, "").trim();
  return { text, citations: links.length ? ` <span class="math-citations">${links.join("、")}</span>` : "" };
}
export function protectMarkdownMath(markdown, { markerPrefix = "" } = {}) {
  const tokens = [];
  const text = String(markdown || '');
  const fenced = new Uint8Array(text.length);
  const markerFor = (line) => {
    const match = /^( {0,3})(`{3,}|~{3,})([^\r\n]*)$/.exec(line);
    if (!match || (match[2][0] === '`' && match[3].includes('`'))) return null;
    return { char: match[2][0], length: match[2].length, rest: match[3] };
  };
  let fence = null, offset = 0;
  for (const line of text.split('\n')) {
    const start = offset, end = start + line.length;
    const marker = markerFor(line);
    if (fence) {
      fenced.fill(1, start, Math.min(text.length, end + 1));
      if (marker && marker.char === fence.char && marker.length >= fence.length && !marker.rest.trim()) fence = null;
    } else if (marker) {
      fenced.fill(1, start, Math.min(text.length, end + 1));
      fence = marker;
    }
    offset = end + 1;
  }
  // Mark CommonMark code spans before looking for formulas. Matching the
  // complete backtick run also handles ``multi-backtick`` and spans crossing
  // a line boundary without treating their contents as math.
  for (let i = 0; i < text.length;) {
    if (fenced[i] || text[i] !== '`') { i++; continue; }
    let length = 1;
    while (text[i + length] === '`') length++;
    let close = -1;
    for (let j = i + length; j < text.length; j++) {
      if (fenced[j] || text[j] !== '`') continue;
      let run = 1;
      while (text[j + run] === '`') run++;
      if (run === length) { close = j; break; }
      j += run - 1;
    }
    if (close < 0) { i += length; continue; }
    fenced.fill(1, i, close + length);
    i = close + length;
  }
  const formula = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\$(?!\$)[^$\n]+?\$|\\\([^\n]+?\\\))/g;
  let result = '', segment = 0;
  for (let i = 0; i <= text.length; i++) {
    if (i < text.length && !fenced[i]) continue;
    const plain = text.slice(segment, i);
    result += plain.replace(formula, (raw, _match, start) => {
      const display = raw.startsWith('$$') || raw.startsWith('\\[');
      const edge = display || raw.startsWith('\\(') ? 2 : 1;
      const value = raw.slice(edge, -edge);
      const marker = markerPrefix
        ? `${markerPrefix}${tokens.length}_END`
        : `MATH_TOKEN_${tokens.length}_END`;
      tokens.push({ marker, text: value, display, raw, start: segment + start });
      return marker;
    });
    if (i < text.length) result += text[i];
    segment = i + 1;
  }
  return { text: result, tokens };
}
export const BLOCK_MATH = { name: "blockMath", level: "block", start: (src) => src.search(/\$\$|\\\[/),
  tokenizer(src) {
    // End at the first closing delimiter, including when a citation or
    // punctuation follows it. Never consume later formulas to find a newline.
    const match = /^(?: {0,3}\$\$([\s\S]+?)\$\$| {0,3}\\\[([\s\S]+?)\\\])/.exec(src);
    if (match) return { type: "blockMath", raw: match[0], text: (match[1] || match[2]).trim() };
  } };
export const INLINE_MATH = { name: "inlineMath", level: "inline", start(src) { return src.search(/\$|\\\(/); },
  tokenizer(src) {
    const match = /^(?:\$\$([^\n]+?)\$\$|\$((?:\\.|[^$\n])+?)\$|\\\(([^\n]+?)\\\))/.exec(src);
    if (match) return { type: "inlineMath", raw: match[0], text: match[1] || match[2] || match[3], display: Boolean(match[1]) };
  } };
const lexer = new Marked({ gfm: true, breaks: false });
lexer.use({ extensions: [{ ...BLOCK_MATH, renderer: () => "" }, { ...INLINE_MATH, renderer: () => "" }] });
const mathSource = (value) => mathWithReferences(value).text;

// ---------------------------------------------------------------- text
const NAMED = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0", ensp: "\u2002", emsp: "\u2003", thinsp: "\u2009", middot: "·", times: "×", divide: "÷", hellip: "…", mdash: "—", ndash: "–", lsquo: "‘", rsquo: "’", ldquo: "“", rdquo: "”", deg: "°", plusmn: "±", copy: "©", reg: "®", micro: "µ" };
export function decodeEntities(value) {
  return String(value).replace(/&(#x[0-9a-f]+|#\d+|[a-z][a-z0-9]*);/gi, (raw, entity) => {
    if (entity[0] === "#") {
      const code = entity[1] === "x" || entity[1] === "X" ? parseInt(entity.slice(2), 16) : Number(entity.slice(1));
      return Number.isFinite(code) && code > 0 && code < 0x110000 ? String.fromCodePoint(code) : raw;
    }
    return NAMED[entity.toLowerCase()] ?? raw;
  });
}
export const cleanText = (value) => String(value || "").replace(/\s+/g, " ").trim();
/** Loose form used to match quotes written in Markdown by external AI. */
export function looseQuote(value) {
  return cleanText(String(value || "")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]*)\]\((?:#source-\d+)\)/g, "")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\*\*|__|`|\$/g, "")
    .replace(/<\/?[a-z][^>]*>/gi, ""));
}
export function hashText(value) {
  // FNV-1a, 32 bit; stable in browsers and Workers.
  let hash = 0x811c9dc5;
  const text = String(value);
  for (let i = 0; i < text.length; i++) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(36).padStart(7, "0");
}
function inlineText(tokens, ctx) {
  let out = "";
  for (const t of tokens || []) {
    switch (t.type) {
      case "text": out += t.tokens ? inlineText(t.tokens, ctx) : decodeEntities(t.text); break;
      case "escape": out += t.text; break;
      case "codespan":
        out += /^`[^`]/.test(t.raw) && !t.raw.includes("\n") && isObviousMath(t.text) ? mathSource(canonicalMathExpression(t.text)) : t.text;
        break;
      case "strong": out += isObviousMath(t.text) ? mathSource(canonicalMathExpression(t.text)) : inlineText(t.tokens, ctx); break;
      case "link":
        if (/^#source-/.test(t.href || "") && ctx.sources.has(String(t.href).slice(8))) break;
        out += inlineText(t.tokens, ctx);
        break;
      case "image": ctx.images.push(String(t.href || "")); break;
      case "br": out += " "; break;
      case "html": out += decodeEntities(String(t.text || t.raw).replace(/<[^>]*>/g, "")); break;
      case "inlineMath": out += mathSource(t.text); break;
      case "blockMath": out += " " + mathSource(t.text) + " "; break;
      case "space": out += " "; break;
      default:
        if (t.tokens) out += inlineText(t.tokens, ctx);
        else if (typeof t.text === "string") out += decodeEntities(t.text);
    }
  }
  return out;
}
export function inlineMarkdownText(value) {
  const tokens = lexer.Lexer.lexInline(String(value || ""), lexer.defaults);
  return cleanText(inlineText(tokens, { sources: new Set(), images: [] }));
}
function blockText(tokens, ctx, skipLists = false) {
  const parts = [];
  for (const t of tokens || []) {
    if (t.type === "list") { if (!skipLists) for (const item of t.items) parts.push(blockText(item.tokens, ctx)); continue; }
    if (t.type === "table") { parts.push(tableText(t, ctx)); continue; }
    if (t.type === "code") { parts.push(t.text); continue; }
    if (t.type === "blockMath") { parts.push(mathSource(t.text)); continue; }
    if (t.type === "html") { parts.push(decodeEntities(String(t.text || t.raw).replace(/<[^>]*>/g, ""))); continue; }
    if (["space", "hr", "def"].includes(t.type)) continue;
    if (t.type === "blockquote") { parts.push(blockText(t.tokens, ctx)); continue; }
    parts.push(t.tokens ? inlineText(t.tokens, ctx) : decodeEntities(t.text || ""));
  }
  return parts.join(" ");
}
function tableText(t, ctx) {
  const cells = [...t.header.map((c) => inlineText(c.tokens, ctx))];
  for (const row of t.rows) for (const c of row) cells.push(inlineText(c.tokens, ctx));
  return cells.join(" ");
}
const restoreMath = (text, math) => text.replace(/MATH_TOKEN_(\d+)_END/g, (raw, n) => (math[Number(n)] ? mathSource(math[Number(n)].text) : raw));

/**
 * Split published Markdown into render units and anchorable blocks.
 * units[i].raw is rendered on its own; units[i].shape tells the reader which
 * rendered elements carry which block id.
 */
export function noteBlocks(markdown, options) {
  const model = noteModel(options);
  const units = model.read(markdown);
  return { units, blocks: model.blocks, definitions: model.definitions };
}
/**
 * The same model, built from text that arrives in pieces (note-parts.js cuts
 * them so that this gives exactly what the whole note would). read() returns
 * the units of one more piece; `blocks` holds everything so far.
 */
export function noteModel({ sourceIds = [], listMarkdown = false } = {}) {
  const ctxBase = { sources: new Set([...sourceIds].map(String)) };
  const blocks = [], seen = new Map(), path = [];
  const model = { blocks, definitions: "", read };
  const add = (type, text, extra = {}) => {
    const clean = cleanText(text);
    const key = "b" + hashText(type + "\u0001" + clean);
    const n = (seen.get(key) || 0) + 1;
    seen.set(key, n);
    const block = { id: n > 1 ? key + "-" + n : key, type, text: clean, path: path.map((h) => h.text), index: blocks.length, ...extra };
    blocks.push(block);
    return block;
  };
  return model;
  function read(markdown) {
    const top = lexer.lexer(String(markdown || ""));
    const definitions = model.definitions = top.filter((t) => t.type === "def").map((t) => t.raw).join("\n");
    const units = [];
    for (const token of top) {
      const unit = { raw: token.raw, type: token.type, shape: null };
      units.push(unit);
      if (["space", "def", "hr"].includes(token.type)) continue;
      const protectedMath = protectMarkdownMath(token.raw);
      const inner = lexer.lexer((definitions ? definitions + "\n\n" : "") + protectedMath.text).filter((t) => !["space", "def"].includes(t.type));
      const first = inner[0];
      if (!first) continue;
      const ctx = () => ({ ...ctxBase, images: [] });
      const text = (fn) => { const c = ctx(); return { text: restoreMath(fn(c), protectedMath.tokens), images: c.images }; };
      if (first.type === "heading") {
        const { text: value } = text((c) => inlineText(first.tokens, c));
        while (path.length && path.at(-1).depth >= first.depth) path.pop();
        const block = add("heading", value, { depth: first.depth });
        path.push({ depth: first.depth, text: block.text });
        unit.shape = { id: block.id };
      } else if (first.type === "paragraph" && /^MATH_TOKEN_\d+_END$/.test(cleanText(first.text)) && protectedMath.tokens.length === 1 && protectedMath.tokens[0].display) {
        // A standalone $$…$$ line: protected before Marked, rendered as a formula block.
        unit.shape = { id: add("math", mathSource(protectedMath.tokens[0].text)).id };
      } else if (first.type === "paragraph") {
        const { text: value, images } = text((c) => inlineText(first.tokens, c));
        const onlyImage = !cleanText(value) && images.length;
        const block = add(onlyImage ? "image" : "paragraph", onlyImage ? images.join(" ") : value, images.length ? { images } : {});
        unit.shape = { id: block.id };
      } else if (first.type === "blockMath") {
        unit.shape = { id: add("math", mathSource(first.text)).id };
      } else if (first.type === "table") {
        unit.shape = { id: add("table", text((c) => tableText(first, c)).text).id };
      } else if (first.type === "code") {
        unit.shape = { id: add("code", first.text).id };
      } else if (first.type === "blockquote") {
        unit.shape = { id: add("quote", text((c) => blockText(first.tokens, c)).text).id };
      } else if (first.type === "list") {
        const items = (list) => list.items.map((item) => {
          const { text: value, images } = text((c) => blockText(item.tokens, c, true));
          const block = add("item", value, images.length ? { images } : {});
          const children = [], childPrefixes = [];
          const restore = (raw) => raw.replace(/MATH_TOKEN_(\d+)_END/g,
            (marker, index) => protectedMath.tokens[index]?.raw ?? marker);
          let prefix = listMarkdown ? item.raw.match(/^ *(?:[*+-]|\d{1,9}[.)])(?=\s|$)/)?.[0] || "" : "";
          for (const token of item.tokens) {
            if (token.type === "list") {
              children.push(items(token));
              if (listMarkdown) childPrefixes.push(restore(prefix));
            }
            if (listMarkdown) prefix += token.raw;
          }
          return { id: block.id, children, ...(listMarkdown ? { raw: restore(item.raw), childPrefixes } : {}) };
        });
        unit.shape = { list: items(first) };
      } else if (first.type === "html") {
        const value = cleanText(decodeEntities(String(first.raw).replace(/<[^>]*>/g, "")));
        if (value) unit.shape = { id: add("html", value).id };
      }
    }
    return units;
  }
}
export const WHOLE_BLOCK = new Set(["math", "table", "image", "code"]);

// ---------------------------------------------------------------- anchors
const commonSuffix = (a, b) => { let n = 0; while (n < a.length && n < b.length && a[a.length - 1 - n] === b[b.length - 1 - n]) n++; return n; };
const commonPrefix = (a, b) => { let n = 0; while (n < a.length && n < b.length && a[n] === b[n]) n++; return n; };
const samePath = (a = [], b = []) => a.length === b.length && a.every((v, i) => v === b[i]);

/** Build a complete anchor from a block and an in-block range. */
export function makeAnchor(model, block, start, end, { kind = "text", target = "" } = {}) {
  if (!block) throw Error("anchor_block");
  if (WHOLE_BLOCK.has(block.type) && kind === "text") kind = block.type === "image" ? "image" : "block";
  if (kind === "image" && !target) target = (block.images || [])[0] || "";
  if (kind !== "text") { start = 0; end = block.text.length; }
  start = Math.max(0, Math.min(block.text.length, start | 0));
  end = Math.max(start, Math.min(block.text.length, end | 0));
  // Trim whitespace at the edges so equal selections produce equal anchors.
  while (start < end && /\s/.test(block.text[start])) start++;
  while (end > start && /\s/.test(block.text[end - 1])) end--;
  if (start === end && kind === "text") throw Error("anchor_empty");
  return {
    v: 1, noteId: model.noteId || "", noteVersion: model.version || "", blockId: block.id, blockType: block.type, kind,
    start, end, quote: block.text.slice(start, end).slice(0, kind === "text" ? 2000 : 400),
    prefix: kind === "text" ? block.text.slice(Math.max(0, start - ANCHOR_CONTEXT), start) : "",
    suffix: kind === "text" ? block.text.slice(end, end + ANCHOR_CONTEXT) : "",
    path: block.path.slice(-6), textHash: kind === "text" ? "" : hashText(block.text), target: kind === "image" ? target : "",
  };
}
function exactMatch(anchor, block) {
  if (!block || block.type !== anchor.blockType && !(anchor.kind === "text" && !WHOLE_BLOCK.has(block.type))) return false;
  if (anchor.kind === "image") return (block.images || []).includes(anchor.target);
  if (anchor.kind === "block") return hashText(block.text) === anchor.textHash;
  return block.text.slice(anchor.start, anchor.end) === anchor.quote;
}
function occurrences(model, quote, filter = () => true) {
  const found = [];
  if (!quote) return found;
  for (const block of model.blocks) {
    if (!filter(block) || WHOLE_BLOCK.has(block.type)) continue;
    let at = block.text.indexOf(quote);
    while (at >= 0) { found.push({ block, start: at, end: at + quote.length }); at = block.text.indexOf(quote, at + 1); }
  }
  return found;
}
function scoreOccurrence(o, anchor) {
  const before = o.block.text.slice(0, o.start), after = o.block.text.slice(o.end);
  const p = commonSuffix(before, anchor.prefix || ""), s = commonPrefix(after, anchor.suffix || "");
  const total = (anchor.prefix || "").length + (anchor.suffix || "").length;
  return { ...o, prefixMatch: p, suffixMatch: s, context: total ? (p + s) / total : 1,
    full: p === (anchor.prefix || "").length && s === (anchor.suffix || "").length, sameSection: samePath(o.block.path, anchor.path) };
}
export const candidateView = (o) => ({ block_id: o.block.id, start: o.start, end: o.end, heading: o.block.path.at(-1) || "", path: o.block.path,
  before: o.block.text.slice(Math.max(0, o.start - 24), o.start), quote: o.block.text.slice(o.start, o.end), after: o.block.text.slice(o.end, o.end + 24) });

/**
 * Locate a stored anchor in the current note.
 * 1. Same block id and range still hold the quote: anchored.
 * 2. Otherwise search the quote, first within the original section, and use
 *    the surrounding text to break ties. Only a single reliable result is
 *    accepted.
 * 3. Missing or ambiguous: orphaned, keep the old quote for manual relocation.
 */
const looseTex = (value) => String(value || "")
  .replace(/\\(?:mathrm|text|textrm|textnormal|mathbf|boldsymbol|mathit|mathsf|operatorname)\s*\{([^{}]*)\}/g, "$1")
  .replace(/\\(?:left|right|,|;|!|quad|qquad|enspace)\b/g, " ")
  .replace(/[\s\u3000]+/g, " ")
  .trim();
const fuzzyTokens = (value) => {
  const clean = looseTex(value).toLowerCase();
  const set = new Set();
  for (const m of clean.matchAll(/[\u3400-\u9fff]{2,}/g)) {
    const run = m[0];
    for (let i = 0; i + 1 < run.length; i++) set.add(run.slice(i, i + 2));
  }
  for (const m of clean.matchAll(/[a-z0-9_]{2,}/g)) set.add(m[0]);
  return set;
};
function fuzzyRelocate(anchor, model) {
  const quote = anchor.quote || "";
  const qNorm = looseTex(quote);
  if (qNorm.length >= 6) {
    const subHits = model.blocks.filter((b) => !(WHOLE_BLOCK.has(b.type) && anchor.kind === "text") && looseTex(b.text).includes(qNorm));
    if (subHits.length === 1) {
      const b = subHits[0], at = b.text.indexOf(quote);
      if (at >= 0) return makeAnchor(model, b, at, at + quote.length);
      return { ...makeAnchor(model, b, 0, b.text.length), quote };
    }
  }
  const qSet = fuzzyTokens(quote);
  if (qSet.size < 8) return null;
  const pSet = fuzzyTokens((anchor.path || []).slice(-2).join(" "));
  const scored = [];
  for (const b of model.blocks) {
    if (anchor.kind === "block" && b.type !== anchor.blockType) continue;
    if (anchor.blockType === "heading" && b.type !== "heading") continue;
    const bSet = fuzzyTokens(b.text);
    let shared = 0;
    for (const t of qSet) if (bSet.has(t)) shared++;
    if (shared < 6) continue;
    const bpSet = fuzzyTokens(b.path.slice(-2).join(" ") + (b.type === "heading" ? " " + b.text : ""));
    let pShared = 0;
    for (const t of pSet) if (bpSet.has(t)) pShared++;
    const recall = shared / qSet.size;
    const precision = shared / Math.max(1, Math.min(bSet.size, qSet.size * 2.5));
    const pRatio = pSet.size ? pShared / pSet.size : 0;
    const score = recall * 0.65 + precision * 0.2 + pRatio * 0.15;
    scored.push({ b, shared, recall, pRatio, score });
  }
  scored.sort((x, y) => y.score - x.score || y.shared - x.shared);
  const top = scored[0], next = scored[1];
  if (!top) return null;
  const strong = (top.recall >= 0.7 && top.shared >= 6)
    || (top.recall >= 0.5 && top.shared >= 10 && top.pRatio >= 0.3)
    || (top.recall >= 0.6 && top.pRatio >= 0.5 && top.shared >= 6);
  const margin = !next || top.score - next.score >= 0.08 || top.shared >= next.shared + 3;
  if (!strong || !margin) return null;
  const b = top.b;
  if (WHOLE_BLOCK.has(b.type) || anchor.kind !== "text")
    return { ...makeAnchor(model, b, 0, b.text.length, { kind: b.type === "image" ? "image" : "block" }), quote };
  const at = quote.length >= 2 ? b.text.indexOf(quote) : -1;
  if (at >= 0 && b.text.indexOf(quote, at + 1) < 0) return makeAnchor(model, b, at, at + quote.length);
  return { ...makeAnchor(model, b, 0, b.text.length), quote };
}

export function resolveAnchor(anchor, model) {
  const byId = new Map(model.blocks.map((b) => [b.id, b]));
  const keep = (block, start, end) => ({ state: "anchored", anchor: { ...makeAnchor(model, block, start, end, { kind: anchor.kind, target: anchor.target }), path: block.path.slice(-6) } });
  const direct = byId.get(anchor.blockId);
  if (exactMatch(anchor, direct)) return keep(direct, anchor.start, anchor.end);
  if (anchor.kind === "block" || anchor.kind === "image") {
    const found = model.blocks.filter((b) => anchor.kind === "image" ? (b.images || []).includes(anchor.target) : b.type === anchor.blockType && hashText(b.text) === anchor.textHash);
    if (found.length === 1) return keep(found[0], 0, found[0].text.length);
    if (!found.length && anchor.kind === "block") {
      const fuzzy = fuzzyRelocate(anchor, model);
      if (fuzzy) return { state: "anchored", anchor: fuzzy };
    }
    return { state: "orphaned", reason: found.length ? "ambiguous" : "missing", candidates: found.slice(0, 5).map((b) => candidateView({ block: b, start: 0, end: Math.min(b.text.length, 60) })) };
  }
  const all = occurrences(model, anchor.quote).map((o) => scoreOccurrence(o, anchor));
  if (!all.length) {
    const fuzzy = fuzzyRelocate(anchor, model);
    if (fuzzy) return { state: "anchored", anchor: fuzzy };
    return { state: "orphaned", reason: "missing", candidates: [] };
  }
  const inSection = all.filter((o) => o.sameSection);
  const pool = inSection.length ? inSection : all;
  let pick = null;
  if (pool.length === 1) {
    const only = pool[0];
    // Unique outside the original section: accept only with real context
    // support or a distinctive quote, never a bare short term.
    if (inSection.length === 1 || only.context >= 0.5 || (all.length === 1 && anchor.quote.length >= 12 && only.context > 0)) pick = only;
  } else {
    const full = pool.filter((o) => o.full);
    if (full.length === 1) pick = full[0];
    else if (!full.length) {
      const ranked = [...pool].sort((a, b) => b.context - a.context);
      const [top, next] = ranked;
      // One side of the context fully intact (≥8 chars) is strong evidence
      // when no other occurrence comes close.
      const side = (o) => (o.prefixMatch >= 8 && o.prefixMatch === (anchor.prefix || "").length) || (o.suffixMatch >= 8 && o.suffixMatch === (anchor.suffix || "").length);
      if (top.context >= 0.75 && top.context - next.context >= 0.4) pick = top;
      else if (side(top) && !side(next) && top.context >= 0.5 && top.context - next.context >= 0.25) pick = top;
    }
  }
  if (pick) return keep(pick.block, pick.start, pick.end);
  return { state: "orphaned", reason: pool.length > 1 ? "ambiguous" : "moved", candidates: all.slice(0, 5).map(candidateView) };
}
/**
 * Find a quote written by an external AI. Formatting marks are ignored;
 * heading narrows the search to blocks under a matching heading.
 */
export function findQuote(model, { quote = "", heading = "", prefix = "", suffix = "" } = {}) {
  const wanted = cleanText(quote), loose = looseQuote(quote), head = cleanText(heading);
  const inSection = (b) => !head || b.path.some((h) => h.includes(head)) || (b.type === "heading" && b.text.includes(head));
  let found = occurrences(model, wanted, inSection);
  if (!found.length && loose && loose !== wanted) found = occurrences(model, loose, inSection);
  const wholeBlocks = model.blocks.filter((b) => WHOLE_BLOCK.has(b.type) && inSection(b) && (b.text === wanted || b.text === loose || (loose.length >= 6 && b.text.includes(loose))));
  if (!found.length && wholeBlocks.length) return wholeBlocks.length === 1 ? { anchor: makeAnchor(model, wholeBlocks[0], 0, wholeBlocks[0].text.length) } : { candidates: wholeBlocks.slice(0, 8).map((b) => candidateView({ block: b, start: 0, end: Math.min(60, b.text.length) })) };
  if (!found.length) return { candidates: [] };
  let pool = found.map((o) => scoreOccurrence(o, { prefix: cleanText(prefix), suffix: cleanText(suffix), path: [] }));
  if (pool.length > 1 && (prefix || suffix)) { const full = pool.filter((o) => o.full); if (full.length) pool = full; }
  if (pool.length === 1) return { anchor: makeAnchor(model, pool[0].block, pool[0].start, pool[0].end) };
  return { candidates: pool.slice(0, 8).map(candidateView) };
}
/** Parse a note JSON document into the anchor model. */
export function anchorModel(note) {
  const { blocks } = noteBlocks(note.markdown, { sourceIds: (note.sources || []).map((s) => s.id) });
  return { noteId: note.id, version: note.version, blocks };
}
export function sanitizeAnchor(value) {
  // Untrusted anchors from the browser or MCP: keep known fields only.
  const a = value && typeof value === "object" ? value : {};
  const str = (v, n) => String(v ?? "").slice(0, n);
  return { v: 1, noteId: str(a.noteId, 20), noteVersion: str(a.noteVersion, 80), blockId: str(a.blockId, 40), blockType: str(a.blockType, 16),
    kind: ["text", "block", "image"].includes(a.kind) ? a.kind : "text", start: Math.max(0, Number(a.start) | 0), end: Math.max(0, Number(a.end) | 0),
    quote: str(a.quote, 2000), prefix: str(a.prefix, ANCHOR_CONTEXT * 2), suffix: str(a.suffix, ANCHOR_CONTEXT * 2),
    path: Array.isArray(a.path) ? a.path.slice(-6).map((p) => str(p, 200)) : [], textHash: str(a.textHash, 16), target: str(a.target, 200) };
}

// ---------------------------------------------------------------- DOM side
// The functions below run only in the reader.
const SKIP = "[data-annot-ui],.ppt-jump,.math-citations,a[href^='#source-'],script,style,button";
const ATOM = ".katex,.math-pending";
const BREAKS = new Set(["P", "DIV", "LI", "UL", "OL", "TR", "TD", "TH", "TABLE", "THEAD", "TBODY", "PRE", "BLOCKQUOTE", "H1", "H2", "H3", "H4", "H5", "H6", "BR", "HR", "FIGURE", "FIGCAPTION"]);
/** Assign data-block-id attributes to the elements produced by one unit. */
export function assignUnit(fragment, unit, blocksById) {
  const shape = unit.shape;
  if (!shape) return;
  const elements = [...fragment.children];
  const tag = (el, id) => {
    if (!el || !id) return;
    el.dataset.blockId = id;
    const block = blocksById?.get(id);
    if (block) el.dataset.blockType = block.type;
  };
  if (shape.list) {
    const mapList = (listEl, items) => {
      if (!listEl) return;
      const lis = [...listEl.children].filter((c) => c.tagName === "LI");
      items.forEach((item, i) => {
        const li = lis[i];
        if (!li) return;
        tag(li, item.id);
        const nested = [...li.querySelectorAll("ul,ol")].filter((l) => l.parentElement.closest("li") === li);
        item.children.forEach((child, j) => mapList(nested[j], child));
      });
    };
    mapList(elements.find((e) => e.tagName === "UL" || e.tagName === "OL"), shape.list);
  } else tag(elements[0], shape.id);
}
/** Canonical text of a rendered block plus a char → DOM position map. */
export function domText(blockEl) {
  const chars = [], refs = [];
  let pending = false;
  const push = (c, ref) => {
    if (/\s/.test(c)) { pending = true; return; }
    if (pending && chars.length) { chars.push(" "); refs.push(null); }
    pending = false;
    chars.push(c);
    refs.push(ref);
  };
  const visit = (node) => {
    if (node.nodeType === 3) { const t = node.data; for (let i = 0; i < t.length; i++) push(t[i], { node, offset: i }); return; }
    if (node.nodeType !== 1) return;
    if (node !== blockEl && node.hasAttribute("data-block-id")) { pending = true; return; }
    if (node.matches(SKIP)) return;
    if (node.matches(ATOM)) {
      const tex = node.dataset.math ?? node.querySelector('annotation[encoding="application/x-tex"]')?.textContent ?? node.textContent;
      for (const c of String(tex)) push(c, { atom: node });
      return;
    }
    if (node.tagName === "IMG") return;
    const br = BREAKS.has(node.tagName) || node.classList.contains("katex-display");
    if (br) pending = true;
    for (const child of node.childNodes) visit(child);
    if (br) pending = true;
  };
  for (const child of blockEl.childNodes) visit(child);
  // Multi-unit characters from String iteration: keep code-unit indexes.
  const text = chars.join("");
  if (text.length !== refs.length) {
    const fixed = [];
    chars.forEach((c, i) => { for (let k = 0; k < c.length; k++) fixed.push(refs[i]); });
    return { text, refs: fixed };
  }
  return { text, refs };
}
function charInRange(range, ref) {
  if (ref.atom) return range.intersectsNode(ref.atom);
  try { return range.comparePoint(ref.node, ref.offset) >= 0 && range.comparePoint(ref.node, ref.offset + 1) <= 0; } catch { return false; }
}
/** Offsets of a DOM range inside a block's canonical text. */
export function selectionOffsets(blockEl, range, { text, refs } = domText(blockEl)) {
  let start = -1, end = -1;
  for (let i = 0; i < refs.length; i++) {
    const ref = refs[i];
    if (!ref) continue;
    if (!ref.atom && !range.intersectsNode(ref.node)) continue;
    if (charInRange(range, ref)) { if (start < 0) start = i; end = i + 1; }
  }
  // Partially selected formulas expand to the whole formula.
  if (start >= 0) {
    while (start > 0 && refs[start]?.atom && refs[start - 1]?.atom === refs[start].atom) start--;
    while (end < refs.length && refs[end - 1]?.atom && refs[end]?.atom === refs[end - 1].atom) end++;
  }
  return { text, start, end };
}
/** Keep the selected words and their rendered formulas distinct. */
export function selectionQuoteParts(blockEl, range) {
  const dom = domText(blockEl);
  const { text, start, end } = selectionOffsets(blockEl, range, dom);
  if (start < 0) return [];
  const parts = [];
  let prose = "", previousFormula = null;
  for (let i = start; i < end; i++) {
    const ref = dom.refs[i], formula = ref?.atom;
    if (formula) {
      if (formula === previousFormula) continue;
      if (prose) parts.push({ text: prose });
      prose = "";
      const tex = formula.dataset.math ?? formula.querySelector('annotation[encoding="application/x-tex"]')?.textContent;
      parts.push(tex ? { text: tex, math: true } : { text: formula.textContent });
      previousFormula = formula;
    } else if (ref || !previousFormula || dom.refs[i + 1]?.atom !== previousFormula) {
      prose += text[i];
      previousFormula = null;
    }
  }
  if (prose) parts.push({ text: prose });
  return parts;
}
/** DOM Range for canonical offsets (used for highlights). */
export function rangeForOffsets(blockEl, start, end, dom = domText(blockEl)) {
  const { refs } = dom;
  let a = start, b = end - 1;
  while (a < end && !refs[a]) a++;
  while (b >= a && !refs[b]) b--;
  if (a > b) return null;
  const range = blockEl.ownerDocument.createRange();
  const s = refs[a], e = refs[b];
  if (s.atom) range.setStartBefore(s.atom); else range.setStart(s.node, s.offset);
  if (e.atom) range.setEndAfter(e.atom); else range.setEnd(e.node, e.offset + 1);
  return range;
}
/**
 * Map an anchor onto the rendered block. When the rendered text differs from
 * the model text (unexpected markup), fall back to quote search with context.
 */
export function locateInBlock(blockEl, block, anchor) {
  const dom = domText(blockEl);
  if (anchor.kind !== "text") return { start: 0, end: dom.text.length, dom, whole: true };
  if (block && dom.text === block.text) return { start: anchor.start, end: anchor.end, dom };
  const found = [];
  let at = dom.text.indexOf(anchor.quote);
  while (at >= 0) { found.push(at); at = dom.text.indexOf(anchor.quote, at + 1); }
  if (!found.length) return { start: 0, end: dom.text.length, dom, whole: true };
  const best = found.map((s) => ({ s, score: commonSuffix(dom.text.slice(0, s), anchor.prefix || "") + commonPrefix(dom.text.slice(s + anchor.quote.length), anchor.suffix || "") }))
    .sort((x, y) => y.score - x.score)[0];
  return { start: best.s, end: best.s + anchor.quote.length, dom };
}
