// Repair the compact list form some models emit in prose. Apply only to
// generated answers so note Markdown and annotation anchors stay in sync.
import { marked } from "./vendor/marked/marked.esm.js";
import { repairCitationMarkdown } from "./ai-protocol.js?v=ai-reader-17";

// Keep inline literals intact while repairing adjacent prose.
const literal = /\$\$[\s\S]*?\$\$|(?<![\\$])\$[^$\r\n]+\$|\\\((?!\?note=)[^\r\n]*?\\\)|\\\[[\s\S]*?\\\]|\[[^\]\r\n]+\]\((?!\?note=[\w#-]+\])[^\r\n]*?\)/g;
const inlineItem = /([。！？；：.!?;:])(?:[ \t]+|\\n[ \t]*)[-*+][ \t]+(?=\*\*[^*\r\n]{1,48}\*\*[ \t]*[：:])/g;
const strong = /(?<![\\*])\*\*(?!\*)([^*\r\n]+?)\*\*(?!\*)/g;
const punctuation = /[\p{P}\p{S}]/u;
const adjacentWord = /[\p{L}\p{N}\p{M}\uE000\uE001]/u;
const unfinishedLink = /(?<!\\)\[(?:\\.|[^\[\]\\\r\n\0])*\](?:\\+(?=\(\?note=))?\((?:\\.|[^()\]\\\r\n\0])*$/;
const unfinishedCitation = /(?<!\\)\[(?:出自|课堂)[^\[\]\r\n\0]*$/;
const verbatim = ["code", "html", "def"];

function maskLiterals(source, token, replacement) {
  const ranges = [];
  // Marked removes list indentation and quote prefixes from child raw text.
  const locate = (raw, parent, start) => {
    const lines = [];
    for (const line of raw.match(/[^\n]*\n|[^\n]+$/g) || []) {
      const newline = line.endsWith("\n");
      const content = newline ? line.slice(0, -1) : line;
      const at = parent.indexOf(content, start);
      if (at < 0) return;
      const end = newline ? parent.indexOf("\n", at + content.length) + 1 : at + content.length;
      if (end < at + content.length || (newline && end === 0)) return;
      lines.push({ at, end, newline, length: line.length });
      start = end;
    }
    return lines;
  };
  function scan(node, map) {
    const children = node.items || node.tokens;
    if (node.type === "codespan" || verbatim.includes(node.type)) {
      ranges.push([map(0), map(node.raw.length - 1) + 1]);
    } else if (children) {
      let cursor = 0;
      for (const child of children) {
        const lines = locate(child.raw, node.raw, cursor);
        if (!lines?.length) continue;
        cursor = lines.at(-1).end;
        scan(child, (index) => {
          for (const { at, end, newline, length } of lines) {
            if (index < length) return map(newline && index === length - 1 ? end - 1 : at + index);
            index -= length;
          }
        });
      }
    }
  }
  scan(token, index => index);
  for (const { index, 0: value } of source.matchAll(literal)) ranges.push([index, index + value.length]);
  ranges.sort((a, b) => a[0] - b[0]);
  let result = "", cursor = 0;
  for (let i = 0; i < ranges.length; i++) {
    const [start, initialEnd] = ranges[i];
    let end = initialEnd;
    while (i + 1 < ranges.length && ranges[i + 1][0] < end) end = Math.max(end, ranges[++i][1]);
    if (start >= source.length) break;
    result += source.slice(cursor, start) + replacement(source.slice(start, end));
    cursor = end;
  }
  return result + source.slice(cursor);
}

function normalizeProse(source, token, repairFormatting) {
  // Match across inline formulas, links and code without editing their bytes.
  let prefix = "\uE000";
  while (source.includes(prefix)) prefix += "\uE000";
  const slots = [];
  const masked = maskLiterals(source, token, value => prefix + (slots.push(value) - 1) + "\uE001");
  const repaired = repairCitationMarkdown(masked);
  const normalized = repairFormatting ? repaired.replace(inlineItem, "$1\n- ").replace(strong, (match, body, offset, text) => {
    const label = body.trim();
    if (!label) return match;
    // CJK prose has no spaces between words. After a closing bracket CommonMark
    // needs a boundary before the next word, even though the label is explicit.
    const start = punctuation.test(label[0]) && adjacentWord.test(text[offset - 1] || "");
    const end = punctuation.test(label.at(-1)) && adjacentWord.test(text[offset + match.length] || "");
    return (start ? "&#8203;" : "") + "**" + label + "**" + (end ? "&#8203;" : "");
  }) : repaired;
  return normalized.replace(new RegExp(prefix + "(\\d+)\\uE001", "g"), (_, index) => slots[Number(index)]);
}

function trimIncompleteLink(token) {
  const raw = token.raw;
  const masked = maskLiterals(raw.trimEnd(), token, value => "\0".repeat(value.length));
  const match = unfinishedLink.exec(masked) || unfinishedCitation.exec(masked);
  return match ? raw.slice(0, match.index).trimEnd() : raw;
}

function endsVerbatim(token) {
  if (verbatim.includes(token.type)) return true;
  const children = token.type === "blockquote" ? token.tokens :
    token.type === "list" ? token.items.at(-1)?.tokens : null;
  const last = children?.findLast(({ type }) => type !== "space");
  return !!last && endsVerbatim(last);
}

export function normalizeAnswerMarkdown(markdown, { incomplete = false } = {}) {
  const tokens = marked.lexer(String(markdown ?? ""));
  const last = incomplete ? tokens.findLastIndex(({ type }) => type !== "space") : -1;
  return tokens
    .map((token, index) => {
      if (token.type === "table" || verbatim.includes(token.type)) return token.raw;
      const raw = index === last && !endsVerbatim(token) ? trimIncompleteLink(token) : token.raw;
      return normalizeProse(raw, token, token.type === "paragraph");
    })
    .join("");
}
