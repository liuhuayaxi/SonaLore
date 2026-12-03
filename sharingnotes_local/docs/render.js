import { Marked, Renderer } from "./vendor/marked/marked.esm.js";
import DOMPurify from "./vendor/dompurify/purify.es.mjs";
import { safeImageFile } from './core.js?v=qa-1';
import {yieldTask} from './cipher.js?v=search-1';
import { canonicalMathExpression, isObviousMath, mathWithReferences, protectMarkdownMath, BLOCK_MATH, INLINE_MATH, noteBlocks, assignUnit } from './note-anchors.js?v=quote-math-1';
export { protectMarkdownMath };
export const classroomCitation = /\[课堂\s*S(\d+)([^\]\n]{0,40})\]/g;

const escape = (value) => String(value).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let markerSequence = 0;
function mathMarkerPrefix() {
  try { return `MATH_TOKEN_${crypto.randomUUID()}_`; }
  catch { return `MATH_TOKEN_${Date.now()}_${++markerSequence}_`; }
}
function restoreMathNodes(root, tokens, preview = false) {
  if (!tokens.length) return;
  const byMarker = new Map(tokens.map((token) => [token.marker, token]));
  const pattern = new RegExp(tokens.map((token) => token.marker.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "g");
  const walker = root.ownerDocument.createTreeWalker(root, 4);
  const nodes = [];
  for (let node; (node = walker.nextNode()); ) if (pattern.test(node.data)) {
    pattern.lastIndex = 0;
    nodes.push(node);
  }
  for (const node of nodes) {
    const fragment = root.ownerDocument.createDocumentFragment();
    let at = 0;
    node.data.replace(pattern, (marker, offset) => {
      if (offset > at) fragment.append(node.ownerDocument.createTextNode(node.data.slice(at, offset)));
      const formula = node.ownerDocument.createElement("template");
      const token = byMarker.get(marker);
      formula.innerHTML = mathHtml(token.text, token.display, preview);
      fragment.append(formula.content);
      at = offset + marker.length;
      return marker;
    });
    if (at < node.data.length) fragment.append(node.ownerDocument.createTextNode(node.data.slice(at)));
    node.replaceWith(fragment);
  }
}
function mathHtml(text, displayMode, preview = false) {
  const math = mathWithReferences(text);
  const citations = preview ? "" : math.citations;
  if(!window.katex)return `<span class="math-pending" data-math="${escape(math.text)}" data-display="${displayMode}">${escape(math.text)}</span>`+citations;
  // data-math keeps the TeX source on the rendered formula, so annotation
  // offsets are the same before and after KaTeX runs.
  try { return window.katex.renderToString(math.text, { displayMode, throwOnError: false, trust: false, strict: "ignore", maxExpand: 500 }).replace('<span class="katex">', `<span class="katex" data-math="${escape(math.text)}">`) + citations; }
  catch { return `<code>${escape(math.text)}</code>` + citations; }
}
const awaitingKaTeX = new WeakSet();
function hydrateWhenMathLoads(root) {
  if (window.katex || awaitingKaTeX.has(root) || !root.querySelector(".math-pending")) return;
  const script = root.ownerDocument.getElementById("katex-lib");
  if (!script) return;
  awaitingKaTeX.add(root);
  script.addEventListener("load", () => {
    awaitingKaTeX.delete(root);
    void hydrateMath(root);
  }, { once: true });
}
export function renderQuoteParts(root, parts) {
  const fragment = root.ownerDocument.createDocumentFragment();
  for (const part of parts) {
    if (part.math) {
      const template = root.ownerDocument.createElement("template");
      template.innerHTML = mathHtml(part.text, false);
      fragment.append(template.content);
    } else fragment.append(part.text);
  }
  root.replaceChildren(fragment);
  hydrateWhenMathLoads(root);
}
const markdownRenderer = (renderMath) => new Marked({ gfm: true, breaks: false, extensions: [
  // Render legacy AI formula formatting without changing token.raw. Fenced
  // and indented code never enter these inline renderers.
  { name: "codespan", renderer(token) {
    return /^`[^`]/.test(token.raw) && !token.raw.includes("\n") && isObviousMath(token.text)
      ? renderMath(canonicalMathExpression(token.text), false) : false;
  } },
  { name: "strong", renderer(token) {
    return isObviousMath(token.text) ? renderMath(canonicalMathExpression(token.text), false) : false;
  } },
  { ...BLOCK_MATH, renderer: (token) => renderMath(token.text, true) },
  { ...INLINE_MATH, renderer: (token) => renderMath(token.text, token.display) },
] });
const marked = markdownRenderer(mathHtml);

export function lexMarkdown(markdown) {
  return marked.lexer(String(markdown || ""));
}

export function answerImageAssets(markdown) {
  const images = new Set();
  marked.walkTokens(lexMarkdown(markdown), token => {
    if (token.type === "image" && safeImageFile(token.href)) images.add(token.href);
  });
  return [...images].map(src => ({ src }));
}

export function renderCitationPreview(root, markdown) {
  const markerPrefix = mathMarkerPrefix();
  const { text, tokens } = protectMarkdownMath(markdown, { markerPrefix });
  const preview = markdownRenderer((text, display) => {
    const marker = `${markerPrefix}${tokens.length}_END`;
    tokens.push({ text, display, marker });
    return marker;
  });
  root.innerHTML = DOMPurify.sanitize(preview.parse(text), {
    ALLOWED_TAGS: ["p", "br", "strong", "em", "del", "code", "pre", "ul", "ol", "li", "blockquote",
      "table", "thead", "tbody", "tr", "th", "td"],
    ALLOWED_ATTR: [],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
  });
  restoreMathNodes(root, tokens, true);
  hydrateWhenMathLoads(root);
}

export function renderMarkdown(markdown, assets = []) {
  const imageAssets = new Map((Array.isArray(assets) ? assets : []).map(asset => [asset.src, asset]));
  const imageElements = [];
  const renderer = new Renderer();
  renderer.image = (token) => {
    const asset = imageAssets.get(token.href);
    if (!asset || !safeImageFile(token.href)) return `<span class="image-unavailable">〔配图未包含在当前发布版本中〕</span>`;
    const dimensions = Number.isInteger(asset.width) && Number.isInteger(asset.height) && asset.width > 0 && asset.height > 0
      ? ` width="${asset.width}" height="${asset.height}"` : '';
    const position = imageElements.length;
    const src = (asset.absolute ? "/sharingnotes/" : "") + token.href + "?cache=private";
    imageElements.push(`<img class="note-image" src="${escape(src)}" alt="${escape(token.text || '课堂配图')}"${dimensions} loading="lazy" decoding="async" tabindex="0">`);
    return `<span data-note-image="${position}"></span>`;
  };
  const protectedMath = protectMarkdownMath(markdown, { markerPrefix: mathMarkerPrefix() });
  let safe = DOMPurify.sanitize(marked.parse(protectedMath.text, { renderer }), {
    FORBID_TAGS: ["style", "iframe", "form", "input", "img", "audio", "video", "source", "object", "embed"], FORBID_ATTR: ["autofocus"],
  });
  const template = document.createElement("template");
  template.innerHTML = safe;
  restoreMathNodes(template.content, protectedMath.tokens);
  safe = template.innerHTML;
  return safe.replace(/<span data-note-image="(\d+)"><\/span>/g, (_raw, index) => imageElements[Number(index)] || '');
}
export async function renderMarkdownInto(root,markdown,assets=[],current=()=>true,{sourceIds=null}={}){
  // Notes render one top-level block at a time so every rendered element can
  // carry its content anchor (data-block-id). Chat answers skip anchoring.
  if(!sourceIds){
    const tokens=lexMarkdown(markdown);
    const definitions=tokens.filter(t=>t.type==='def').map(t=>t.raw).join('\n');
    let chunk='',count=0;root.replaceChildren();
    for(const token of tokens){
      chunk+=token.raw;
      if(chunk.length<10000&&++count<16)continue;
      if(!current())return;
      const template=document.createElement('template');template.innerHTML=renderMarkdown(definitions+'\n'+chunk,assets);root.append(template.content);chunk='';count=0;
      await yieldTask();
    }
    if(chunk&&current()){const template=document.createElement('template');template.innerHTML=renderMarkdown(definitions+'\n'+chunk,assets);root.append(template.content);}
    return null;
  }
  const model=noteBlocks(markdown,{sourceIds});
  const byId=new Map(model.blocks.map(b=>[b.id,b]));
  root.replaceChildren();
  let fragment=document.createDocumentFragment(),size=0;
  for(const unit of model.units){
    if(['space','def'].includes(unit.type))continue;
    const template=document.createElement('template');template.innerHTML=renderMarkdown(model.definitions+'\n'+unit.raw,assets);
    assignUnit(template.content,unit,byId);fragment.append(template.content);
    size+=unit.raw.length;
    if(size>=10000){if(!current())return null;root.append(fragment);fragment=document.createDocumentFragment();size=0;await yieldTask();}
  }
  if(!current())return null;
  root.append(fragment);
  return model;
}

export async function hydrateMath(root){
 if(!window.katex)return;let count=0;for(const node of root.querySelectorAll('.math-pending')){const template=document.createElement('template');template.innerHTML=mathHtml(node.dataset.math,node.dataset.display==='true');node.replaceWith(template.content);if(++count%16===0)await yieldTask();}
}
