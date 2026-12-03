import { citationHeading, citedPassage, namedReference } from "./ai-protocol.js?v=ai-reader-17";
import { domText } from "./note-anchors.js?v=quote-math-2";
import { titleParts } from "./ai-title-parts.js?v=2";
import { classroomCitation, renderCitationPreview, renderQuoteParts } from "./render.js?v=quote-math-3";

const plainCitation = new RegExp(/\[出自[：:\s]*([^\]\n]+)\]|《([^》\n]+)》/.source + "|" + classroomCitation.source, "g");

export function citationTarget(href, label, currentId) {
  const localSource = /^#source-\d+$/.test(href);
  if (!href.startsWith("?note=") && !localSource) return null;
  const url = new URL(href, "https://citation.invalid");
  const id = localSource ? currentId : url.searchParams.get("note");
  if (!id) return null;
  const hash = url.hash.slice(1);
  const source = /^source-(\d+)$/.exec(hash)?.[1] || /课堂\s*S(\d+)/.exec(label)?.[1] || "";
  const section = /^block-b[\da-z]{7}(?:-\d+)?$/.test(hash) ? hash : source ? "source-" + source : "";
  const heading = url.searchParams.get("heading") || citationHeading(label);
  return { id, section, heading };
}

function marker(target, label, number) {
  const wrapper = document.createElement("sup");
  const button = document.createElement("button"), card = document.createElement("a");
  wrapper.className = "ai-citation";
  wrapper.dataset.href = target.href;
  wrapper.dataset.number = number;
  button.type = "button";
  button.className = "ai-citation-number";
  button.textContent = number;
  button.setAttribute("aria-label", `引用 ${number}：${label}`);
  button.setAttribute("aria-expanded", "false");
  card.className = "ai-citation-card";
  card.setAttribute("popover", "auto");
  card.href = target.href;
  card.target = "_blank";
  card.rel = "noopener";
  for (const [tag, text] of [["strong", target.title || label], ["small", [target.course, target.date].filter(Boolean).join(" · ")],
    ["span", target.sectionLabel]]) {
    if (!text) continue;
    const field = document.createElement(tag);
    field.textContent = text;
    card.append(field);
  }
  if (target.snippetMarkdown) {
    const excerpt = document.createElement("div");
    excerpt.className = "ai-citation-snippet";
    renderCitationPreview(excerpt, target.snippetMarkdown);
    card.append(excerpt);
  } else if (target.snippet) {
    const excerpt = document.createElement("span");
    // Older saved passages contain only canonical text, including bare TeX.
    if (target.legacyPassage) renderQuoteParts(excerpt, titleParts(target.snippet));
    else excerpt.textContent = target.snippet;
    card.append(excerpt);
  }
  let timer;
  const hide = () => {
    clearTimeout(timer);
    card.hidePopover();
    button.setAttribute("aria-expanded", "false");
  };
  const show = () => {
    clearTimeout(timer);
    const rect = button.getBoundingClientRect();
    const width = Math.min(300, innerWidth - 16);
    card.style.width = width + "px";
    card.style.left = Math.max(8, Math.min(rect.left, innerWidth - width - 8)) + "px";
    card.style.top = rect.bottom + 5 + "px";
    card.showPopover();
    if (card.getBoundingClientRect().bottom > innerHeight - 8)
      card.style.top = Math.max(8, rect.top - card.offsetHeight - 5) + "px";
    button.setAttribute("aria-expanded", "true");
  };
  for (const item of [button, card]) {
    item.addEventListener("pointerenter", e => { if (e.pointerType === "mouse") show(); });
    item.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") timer = setTimeout(hide, 160); });
  }
  button.onclick = () => {
    if (card.matches(":popover-open") && matchMedia("(hover: none)").matches) hide();
    else { show(); card.focus(); }
  };
  card.onblur = hide;
  card.ontoggle = () => button.setAttribute("aria-expanded", String(card.matches(":popover-open")));
  wrapper.onkeydown = e => {
    if (e.key !== "Escape" || !card.matches(":popover-open")) return;
    e.stopPropagation();
    e.preventDefault();
    hide();
    button.focus();
  };
  card.onclick = hide;
  wrapper.append(button, card);
  return wrapper;
}

export function decorateCitations(root, { references = [], retrievedReferenceCount, currentNote, knownNote = () => false }) {
  const numbers = new Map(), used = new Set();
  let last = currentNote?.id ? currentNote : retrievedReferenceCount === 1 && references.length === 1 ? references[0] : null;
  for (const existing of root.querySelectorAll(".ai-citation[data-href]"))
    numbers.set(existing.dataset.href, Number(existing.dataset.number));
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
      if (node.matches("pre, code, .katex, .ai-citation > *")) return NodeFilter.FILTER_REJECT;
      return node.matches("a[href], .ai-citation[data-href]") ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
    },
  });
  const parts = [];
  for (let node; (node = walker.nextNode()); ) parts.push(node);
  const create = (ref, section, heading) => {
    if (!ref?.id) return;
    const source = section.startsWith("source-") && section.slice(7);
    const passage = !source && citedPassage(ref, section.slice(6), heading);
    section = passage ? "block-" + passage.blockId : source ? section : "";
    const href = "?note=" + encodeURIComponent(ref.id) + (section ? "#" + section : "");
    if (!numbers.has(href)) numbers.set(href, numbers.size + 1);
    used.add(ref.id);
    const sectionLabel = passage?.heading || (source ? "课堂 S" + source : "");
    const label = [ref.title || "查看笔记", sectionLabel].filter(Boolean).join(" · ");
    return marker({ ...ref, href, section, sectionLabel,
      snippetMarkdown: passage?.snippetMarkdown,
      legacyPassage: !!passage?.snippet && passage.type !== "code",
      snippet: passage?.snippet || ref.sources?.find(item => item.id === source)?.snippet }, label, numbers.get(href));
  };
  for (const node of parts) {
    if (!root.contains(node)) continue;
    if (node.nodeType === Node.ELEMENT_NODE) {
      if (node.matches(".ai-citation")) {
        const id = citationTarget(node.dataset.href, "")?.id;
        if (id) {
          used.add(id);
          last = references.find(ref => ref.id === id) || (currentNote?.id === id ? currentNote : { id });
        }
        continue;
      }
      const href = node.getAttribute("href"), label = domText(node).text;
      const target = citationTarget(href, label, currentNote?.id);
      const classroom = /^课堂\s*S\d+$/.test(label);
      if (!target) {
        if (classroom && /^#source-\d+$/.test(href)) node.replaceWith(label);
        continue;
      }
      const { id, section, heading } = target;
      const ref = references.find(ref => ref.id === id) || (currentNote?.id === id && currentNote) || (knownNote(id) && { id });
      const result = create(ref, section, heading);
      if (result) { last = ref; node.replaceWith(result); }
      else node.replaceWith(classroom ? label : "未核实的笔记引用");
    } else if (!node.parentElement.closest("a")) {
      const value = node.textContent, replacements = [];
      let at = 0;
      for (const match of value.matchAll(plainCitation)) {
        const label = (match[1] || match[2] || "").replace(/^《|》$/g, "");
        const ref = match[3] ? last : namedReference(references, label.split(" · 「")[0]);
        const result = create(ref, match[3] ? "source-" + match[3] : "", citationHeading(label));
        if (!result && !match[3]) continue;
        if (result) last = ref;
        replacements.push(value.slice(at, match.index), result || "课堂 S" + match[3] + match[4]);
        at = match.index + match[0].length;
      }
      if (replacements.length) node.replaceWith(...replacements, value.slice(at));
    }
  }
  return used;
}
