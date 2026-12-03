import { normalizeAnswerMarkdown } from "./answer-markdown.js?v=7";
import { hydrateMath, lexMarkdown, renderMarkdown } from "./render.js?v=quote-math-3";

export function liveMarkdownPrefix(text) {
  const markers = /(?<!\\)(^ {0,3}(?:`{3,}|~{3,})[^\n]*|`+|\$\$|\\\[|\\\((?!\?note=)|\$(?![\s$])|(?<!\*)\*\*(?!\*))/gm;
  let end = 0, strong = -1;
  const finish = preview => {
    if (strong < 0) return preview;
    const content = preview.slice(strong + 2);
    if (content.includes("\n")) return preview;
    return content.trim() ? preview.trimEnd() + "**" : preview.slice(0, strong);
  };
  for (const match of text.matchAll(markers)) {
    const start = match.index, marker = match[0];
    if (start < end) continue;
    if (marker === "**") {
      strong = strong < 0 ? start : -1;
      continue;
    }
    const from = start + marker.length;
    const tail = text.slice(from);
    const fence = /^ {0,3}(`{3,}|~{3,})/.exec(marker)?.[1];
    if (fence && (fence[0] !== "`" || !marker.trimStart().slice(fence.length).includes("`"))) {
      const close = new RegExp("^ {0,3}" + fence[0] + "{" + fence.length + ",}[ \\t]*(?=\\n|$)", "gm");
      close.lastIndex = from + 1;
      const found = close.exec(text);
      if (!found) return text;
      end = close.lastIndex;
      continue;
    }
    const display = marker === "$$" || marker === "\\[";
    const line = display ? tail : tail.split("\n", 1)[0];
    const closing = marker === "\\[" ? "\\]" : marker === "\\(" ? "\\)" : marker;
    const at = line.indexOf(closing);
    if (at > 0) {
      end = from + at + closing.length;
      continue;
    }
    if (!display && line.length !== tail.length) continue;
    return finish(text.slice(0, start));
  }
  return finish(text.replace(/(^|\n) {0,3}(?:#{1,6}|~{1,2})[ \t]*$/, "$1"));
}

export function createLiveMarkdown(root) {
  const tail = document.createElement("div");
  root.append(tail);
  if (!window.katex) {
    document.getElementById("katex-lib")?.addEventListener("load", () => void hydrateMath(root), { once: true });
  }
  let committed = 0, previous = null;
  const html = (source, incomplete = false) => renderMarkdown(normalizeAnswerMarkdown(source, { incomplete }));
  return draft => {
    if (draft === previous) return;
    if (committed && !draft.startsWith(previous)) {
      root.replaceChildren(tail);
      committed = 0;
    }
    previous = draft;
    const source = draft.slice(committed);
    const preview = liveMarkdownPrefix(source);
    const tokens = lexMarkdown(preview);
    let last = tokens.length - 1;
    while (last >= 0 && tokens[last].type === "space") last--;
    if (last > 0 && !source.includes("\r")) {
      const complete = tokens.slice(0, last).map(token => token.raw).join("");
      if (source.startsWith(complete)) {
        const template = document.createElement("template");
        template.innerHTML = html(complete);
        root.insertBefore(template.content, tail);
        committed += complete.length;
        tail.innerHTML = html(preview.slice(complete.length), true);
        return;
      }
    }
    tail.innerHTML = html(preview, true);
  };
}
