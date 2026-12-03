const DELIMITER = /\\\\|\\\$|\\[()[\]]|\$\$?/g;
const CLOSER = { "$": "$", "$$": "$$", "\\(": "\\)", "\\[": "\\]" };
const TEX = /\\[A-Za-z]+|[_^]\{|[A-Za-z0-9)][_^][A-Za-z0-9]|\\$/;
const CJK = /([…\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+)/;

const balanced = (text) => {
  let depth = 0;
  for (const char of text.replace(/\\[{}]/g, "")) {
    if (char === "{") depth++;
    else if (char === "}" && --depth < 0) return false;
  }
  return depth === 0;
};

function addBare(parts, text) {
  for (const run of text.split(CJK)) {
    if (!run) continue;
    const [, lead, body, tail] = run.match(/^(\s*)([\s\S]*?)(\s*)$/);
    if (!CJK.test(run) && TEX.test(body)) {
      if (lead) parts.push({ text: lead });
      parts.push(balanced(body) && !/[\\_^]$/.test(body)
        ? { text: body, math: true, source: "\\(" + body + "\\)" }
        : { text: "…" });
      if (tail) parts.push({ text: tail });
    } else parts.push({ text: run });
  }
}

function scanTitle(value) {
  const text = String(value ?? "").trim(), parts = [];
  let last = 0, opening = null;
  for (const match of text.matchAll(DELIMITER)) {
    const token = match[0];
    if (opening) {
      if (token !== CLOSER[opening[0]]) continue;
      const body = text.slice(opening.index + opening[0].length, match.index).trim();
      last = match.index + token.length;
      parts.push(body && balanced(body) ? { text: body, math: true, source: text.slice(opening.index, last) } : { text: "…" });
      opening = null;
    } else if (Object.hasOwn(CLOSER, token)) {
      addBare(parts, text.slice(last, match.index));
      opening = match;
    }
  }
  if (opening) parts.push({ text: opening[0] === "$" ? text.slice(opening.index) : "…" });
  else addBare(parts, text.slice(last));
  return parts;
}

export function titleParts(value) {
  return scanTitle(value).map(({ text, math }) => math ? { text, math } : { text });
}

export function previewTitle(value, limit) {
  const parts = scanTitle(value);
  const length = parts.reduce((sum, part) => sum + (part.source || part.text).length, 0);
  if (length <= limit) return parts.map(part => part.source || part.text).join("");
  let preview = "";
  for (const part of parts) {
    const room = limit - 1 - preview.length;
    if (room <= 0) break;
    if (!part.math && part.text.length > room) {
      preview += part.text.slice(0, room).replace(/[\uD800-\uDBFF]$/, "");
      break;
    }
    const value = part.source || part.text;
    if (value.length > room) break;
    preview += value;
  }
  return preview.trimEnd().replace(/[：:，,；;…]+$/, "").trimEnd() + "…";
}
