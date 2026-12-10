import { loadingMarkup } from "./loading.js?v=qa-1";
import { selectionRects } from "./selection-paint.js?v=qa-1";
import { MarkOutbox, annotationDetailCurrent, mergeAnnotation } from "./annotation-state.js?v=ai-images-2";
// In-place AI annotations for the reader.
//
// Select a sentence → ask → the sentence keeps a quiet highlight and a small
// dot beside its line. Clicking the highlight (or the dot) opens the card with
// the question, answer, sources and a follow-up box right next to the
// sentence. The card scrolls with its marker and the browser remembers
// which card is open. Touch screens keep a one-line note below the paragraph.
// Account annotations are re-read when the note opens or the tab becomes
// visible again, so updates from another device appear without a reload.
import { accountReady, accountSync } from "./account-sync.js?v=guest-1";
import { renderMarkdownInto, renderQuoteParts, answerImageAssets } from "./render.js?v=quote-math-3";
import { normalizeAnswerMarkdown } from "./answer-markdown.js?v=7";
import { answerAction, copyAnswer } from "./ai-answer-actions.js?v=1";
import { downloadAnswerImage } from "./ai-answer-image.js?v=2";
import { decorateCitations } from "./ai-citations.js?v=ai-reader-18";
import { makeAnchor, selectionOffsets, selectionQuoteParts, rangeForOffsets, locateInBlock, domText, WHOLE_BLOCK } from "./note-anchors.js?v=quote-math-1";
import { ANNOTATION_INTENTS } from "./ai-protocol.js?v=ai-reader-7";
import { aiLiveUpdate, createAILiveView, interruptionMessage, requestAI } from "./ai-stream.js?v=ai-reader-16";
import { prepareImage, retryImageQuestion, reattachImageMessage, saveTurnImages, hydrateTurnImages, turnDisplayImages, displayImageQuestion, renderTurnImages } from "./ai-images.js?v=ai-images-2";
import { aiAttachmentAccept, aiAttachmentLimitCode, aiAttachmentLimitMessage, aiFileChip, aiSiteFileBudget, fileCountText, isImageFile, prepareAIFile, reattachFileMessage, retryFileQuestion, validateAIFileBudget } from "./ai-files.js?v=ai-reader-4";

const sync = accountSync();
const ICON = (name, extra = "") => `<svg class="ui-icon notion-icon ${extra}" aria-hidden="true" focusable="false"><use href="./vendor/notion-icons/sprite.svg?v=qa-ai-1#${name}"/></svg>`;
const SVG = {
  shrink: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true" focusable="false"><path d="m16 4-5 5m0-4v4h4M4 16l5-5m-4 0h4v4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  note: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M4 3.5h12v13H4zM7 7h6M7 10h6M7 13h4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/></svg>',
  highlight: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="m5 11 7-8 5 4-7 8zM5 11l-2 5 6-1M3 18h14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/></svg>',
  check: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M5 10.5l3.2 3.2L15 6.8" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  quiz: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M7.6 7.4a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1.1.9-1.1 1.6v.4M10 14.6v.1" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="10" cy="10" r="7.2" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>',
  trash: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M4.5 6h11M8 6V4.6h4V6M6 6l.7 9.4h6.6L14 6" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  share: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 12.5V3.8M6.6 7 10 3.6 13.4 7M5 10.5v4.2c0 .7.6 1.3 1.3 1.3h7.4c.7 0 1.3-.6 1.3-1.3v-4.2" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  send: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 15.5v-11M5.5 9 10 4.5 14.5 9" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  spark: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 2.8l1.6 4.4 4.6 1.6-4.6 1.6L10 14.8l-1.6-4.4-4.6-1.6 4.6-1.6z" fill="currentColor"/><path d="M15.4 13.2l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z" fill="currentColor" opacity=".6"/></svg>',
  pin: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 17s5-4.6 5-8.6A5 5 0 0 0 5 8.4C5 12.4 10 17 10 17z" fill="none" stroke="currentColor" stroke-width="1.5"/><circle cx="10" cy="8.4" r="1.8" fill="currentColor"/></svg>',
  courseware: '<svg class="ui-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M11 4.5h4.5V9M15.2 4.8 9 11M13.5 11.5v3a1.5 1.5 0 0 1-1.5 1.5h-6A1.5 1.5 0 0 1 4.5 14.5v-6A1.5 1.5 0 0 1 6 7h3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
};
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const el = (tag, cls = "", html = "") => { const n = document.createElement(tag); if (cls) n.className = cls; if (html) n.innerHTML = html; return n; };
const PRESETS = [["explain", "解释这段"], ["why", "为什么"], ["example", "举个例子"]];
const tabId = (() => {
  try {
    let id = sessionStorage.getItem("sn-tab-id");
    if (!id) { id = crypto.randomUUID().replaceAll("-", "").slice(0, 20); sessionStorage.setItem("sn-tab-id", id); }
    return id;
  } catch { return crypto.randomUUID().replaceAll("-", "").slice(0, 20); }
})();
function deviceLabel() {
  const ua = navigator.userAgent;
  const device = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android" : /Mac/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Linux|CrOS/.test(ua) ? "Linux" : "浏览器";
  const browser = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : "";
  return browser ? device + " · " + browser : device;
}
// Quotes are stored as the note's canonical text, where formulas keep their
// TeX source. Wherever the live sentence is not at hand (other notes, the
// relocation list) show a readable approximation instead of raw TeX.
const TEX_SYMBOLS = { sim: "∼", approx: "≈", times: "×", cdot: "·", le: "≤", leq: "≤", ge: "≥", geq: "≥", ne: "≠", neq: "≠", pm: "±", to: "→", rightarrow: "→", Rightarrow: "⇒", leftarrow: "←", infty: "∞", partial: "∂", nabla: "∇", hbar: "ℏ", propto: "∝", degree: "°", circ: "°",
  alpha: "α", beta: "β", gamma: "γ", Gamma: "Γ", delta: "δ", Delta: "Δ", epsilon: "ε", varepsilon: "ε", eta: "η", theta: "θ", lambda: "λ", Lambda: "Λ", mu: "μ", nu: "ν", pi: "π", rho: "ρ", sigma: "σ", Sigma: "Σ", tau: "τ", phi: "φ", varphi: "φ", Phi: "Φ", chi: "χ", psi: "ψ", omega: "ω", Omega: "Ω", quad: " ", qquad: " ", ",": " ", ";": " ", " ": " " };
export function plainQuote(value) {
  let text = String(value ?? "");
  if (!/[\\^_{}$]/.test(text)) return text;
  for (let i = 0; i < 3; i++) text = text
    .replace(/\\(?:text|textrm|textnormal|mathrm|mathbf|mathit|mathsf|boldsymbol|operatorname|rm|bf)\s*\{([^{}]*)\}/g, "$1")
    .replace(/\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g, "$1/$2")
    .replace(/\\sqrt\s*\{([^{}]*)\}/g, "√$1");
  return text
    .replace(/\\([A-Za-z]+|[,; ])/g, (raw, name) => TEX_SYMBOLS[name] ?? "")
    .replace(/[{}$]/g, "").replace(/\s+/g, " ").trim();
}
const timeLabel = (ms) => new Date(ms).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });

export function initAnnotations({ root, shell, getContext, knownNote, materialHref, getImageCourseware, toast, openNote, tools }) {
  const state = {
    meta: null, doc: null, model: null, byId: new Map(), list: [], related: [], epoch: 0,
    openCards: new Set(), scrollEnd: new Set(), groupOpen: "", relocating: null, pendingOpen: "", lastFetch: 0, user: "", mode: "margin",
  };
  let practice = null;
  const highlights = typeof CSS !== "undefined" && CSS.highlights && typeof Highlight !== "undefined";
  let rail = null, popLayer = null, toolbar = null, sheet = null, banner = null, snapshot = null, layoutFrame = 0;
  const column = root.closest(".reader-content");
  const page = document.documentElement;
  const viewport = window.visualViewport;
  const header = document.querySelector(".topbar");
  const popSize = new ResizeObserver(scheduleLayout);
  const requests = new Map();
  const attachmentDrafts = new Map();
  const retryImages = new Map();
  const retryFiles = new Map();
  let pendingTimer = 0;
  // Rendered answers survive re-renders: the card is rebuilt on every state
  // change, and re-typesetting markdown + KaTeX asynchronously made heights
  // jump (and scrolled a new pending turn out of view).
  const answerCache = new Map();
  const answerRendering = new WeakMap();
  const cardScroll = new Map();
  const inlineScroll = new Map();
  let restoreInlineScroll = false;
  const writes = new Map();
  const pendingDelete = new Map();
  const markRequests = new Set();
  const discardedDeletes = new Set();
  let draftStorage;
  try { draftStorage = sessionStorage; } catch {}
  const markOutbox = new MarkOutbox(draftStorage);
  let markNotice = null;
  let undo = null, undoTimer = 0;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");

  function openCardKey() {
    return state.user && state.meta
      ? "sharingnotes.annotation-open.v1." + encodeURIComponent(state.user) + "." + state.meta.id
      : "";
  }
  const relatedId = (id) => "related:" + id;
  function setOpenCard(id, open = true) {
    if (state.openCards.has(id) === open) return;
    if (open) state.openCards.add(id);
    else state.openCards.delete(id);
    if (practice) return;
    const key = openCardKey();
    if (!key) return;
    try {
      if (state.openCards.size) localStorage.setItem(key, JSON.stringify([...state.openCards]));
      else localStorage.removeItem(key);
    } catch {}
  }
  function restoreOpenCard() {
    const key = openCardKey();
    if (!key) return;
    try {
      const value = localStorage.getItem(key) || "";
      const ids = value.startsWith("[") ? JSON.parse(value) : [value];
      state.openCards = new Set(ids.filter((id) => typeof id === "string" && id));
    } catch {}
  }

  // -------------------------------------------------------------- data
  async function api(url, options = {}) {
    await accountReady();
    // Guests read without annotations; account features ask for a sign-in.
    if (!sync.user) throw Object.assign(Error("请先登录"), { code: sync.guest ? "guest" : undefined });
    const account = sync.user.id;
    const response = await fetch(url, {
      cache: "no-store", credentials: "same-origin", ...options,
      headers: { "X-Reader-Id": account, ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) },
    });
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) { await sync.pull(); throw Error("请重新登录"); }
    if (sync.user?.id !== account || (response.status === 409 && data.error === "account_changed")) throw Object.assign(Error("账号已切换，请重试"), { code: "account_changed" });
    if (!response.ok) throw Object.assign(Error(data.error || "批注读取失败"), { code: data.code, data, status: response.status });
    return data;
  }
  const post = (body, signal) => api("/sharingnotes/api/annotations", { method: "POST", body: JSON.stringify({ userId: sync.user.id, ...body }), signal });
  async function refresh({ force = false, pendingOnly = false } = {}) {
    if (!state.meta) return;
    if (!force && Date.now() - state.lastFetch < 4000) return;
    const epoch = state.epoch, noteId = state.meta.id;
    state.lastFetch = Date.now();
    try {
      const [data, related] = await Promise.all([
        api("/sharingnotes/api/annotations?note=" + noteId, { signal: AbortSignal.timeout(10000) }),
        pendingOnly ? null : api("/sharingnotes/api/annotations/related?note=" + noteId, { signal: AbortSignal.timeout(10000) }).catch(() => ({ related: [] })),
      ]);
      if (epoch !== state.epoch) return;
      const annotations = data.annotations.filter((a) => {
        if (!markOutbox.isDiscarded(state.user, a.requestId)) return true;
        void removeDiscardedMark(a, state.user);
        return false;
      });
      // Keep local pending items the server does not know yet.
      const local = state.list.filter((a) => a.local && !markOutbox.isDiscarded(state.user, a.requestId) &&
        !annotations.some((b) => b.id === a.id || (b.requestId && b.requestId === a.requestId)));
      // Update the objects in place: an ask() or a write in flight holds a
      // reference to its annotation and must keep seeing the live one.
      const known = new Map(state.list.map((a) => [a.id, a]));
      state.list = [...annotations.filter((a) => !pendingDelete.has(a.id)).map((a) => {
        const confirmed = markOutbox.confirm(state.user, a);
        const fresh = mergeDetail(a), cur = confirmed || known.get(a.id);
        if (!cur) return fresh;
        if (confirmed && cur.id !== a.id) {
          const open = state.openCards.has(cur.id);
          setOpenCard(cur.id, false);
          if (open) setOpenCard(a.id);
        }
        mergeInto(cur, fresh);
        return cur;
      }), ...local];
      if (related) state.related = related.related || [];
      render();
      const missing = state.list.filter((a) => state.openCards.has(a.id) && !a.local &&
        (!a.turns || !annotationDetailCurrent(details.get(a.id), a)));
      if (missing.length) void Promise.allSettled(missing.map((a) => loadDetail(a.id))).then(() => {
        if (epoch === state.epoch) render();
      });
      if (state.pendingOpen) {
        const id = state.pendingOpen;
        state.pendingOpen = "";
        const target = state.list.find((a) => a.id === id);
        if (target) {
          if (target.anchorState === "anchored") void expand(id, { scroll: true });
          else openSheet("note");
        }
      }
    } catch (error) {
      if (epoch === state.epoch && !["account_changed", "guest"].includes(error.code)) console.warn("annotations", error.message);
    }
  }
  function schedulePendingCheck() {
    if (pendingTimer || document.hidden) return;
    // In-flight requests deliver their own update. Reconcile turns that were
    // started in another tab or outlived an interrupted response.
    const pending = state.list.some((a) => !a.local && a.status === "pending"
      && !a.turns?.some((t) => requests.has(t.id)));
    if (!pending) return;
    pendingTimer = setTimeout(async () => {
      const epoch = state.epoch;
      await refresh({ force: true, pendingOnly: true });
      if (epoch === state.epoch) {
        pendingTimer = 0;
        schedulePendingCheck();
      }
    }, 5000);
  }
  const details = new Map();
  const noteDrafts = new Map();
  const markLabel = (a) => a.kind === "note" ? "笔记" : a.kind === "highlight" ? "高亮" : "批注";
  function mergeDetail(a) {
    const known = details.get(a.id);
    if (annotationDetailCurrent(known, a)) return { ...a, turns: known.turns, blockText: known.blockText };
    return a;
  }
  // Merge server data into the live object, keeping turns this tab is still
  // waiting for (a self-test or follow-up asked while the detail loaded).
  function mergeInto(cur, fresh) {
    mergeAnnotation(cur, fresh, requests, writes.has(cur.id));
  }
  async function loadDetail(id) {
    const epoch = state.epoch;
    const data = await api("/sharingnotes/api/annotations?id=" + id, { signal: AbortSignal.timeout(8000) });
    if (epoch !== state.epoch) return data.annotation;
    if (sync.user?.id && data.annotation?.turns?.length) {
      await hydrateTurnImages(sync.user.id, data.annotation.turns);
      if (epoch !== state.epoch) return data.annotation;
    }
    details.set(id, data.annotation);
    const cur = state.list.find((a) => a.id === id);
    if (cur) mergeInto(cur, data.annotation);
    return data.annotation;
  }

  // -------------------------------------------------------------- layout
  const blockEl = (id) => (id ? root.querySelector(`[data-block-id="${CSS.escape(id)}"]`) : null);
  const anchored = () => state.list.filter((a) => a.anchorState === "anchored" && a.anchor);
  const orphaned = () => state.list.filter((a) => a.anchorState === "orphaned");
  // Pointer screens: highlight + dot, card on demand. Touch: inline lines.
  function decideMode() {
    return innerWidth > 760 && !matchMedia("(pointer: coarse)").matches ? "margin" : "inline";
  }
  const expandable = () => anchored().filter((a) => a.kind !== "highlight");
  function groups() {
    const map = new Map();
    for (const a of expandable()) {
      const key = a.anchor.blockId;
      if (!blockEl(key)) continue;
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(a);
    }
    for (const list of map.values()) list.sort((x, y) => x.anchor.start - y.anchor.start || x.createdAt - y.createdAt);
    return map;
  }
  function clearUI() {
    popSize.disconnect();
    rail?.remove(); rail = null;
    popLayer?.remove(); popLayer = null;
    clearInlineUI();
  }
  function clearInlineUI() {
    for (const n of root.querySelectorAll("[data-annot-ui]")) n.remove();
    for (const n of root.querySelectorAll("[data-annot-target]")) n.removeAttribute("data-annot-target");
    for (const n of root.querySelectorAll("[data-annot-math]")) n.removeAttribute("data-annot-math");
    if (highlights) { CSS.highlights.delete("sn-annot"); CSS.highlights.delete("sn-annot-active"); }
    root.classList.remove("annot-hit");
  }
  function rangeOf(a) {
    const b = blockEl(a.anchor.blockId);
    if (!b) return null;
    const block = state.byId.get(a.anchor.blockId);
    const found = locateInBlock(b, block, a.anchor);
    if (found.whole) return null;
    return rangeForOffsets(b, found.start, found.end, found.dom);
  }
  function formulasIn(node, range) {
    const scope = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    const formula = scope?.closest(".katex");
    const candidates = formula ? [formula] : [...(scope?.querySelectorAll(".katex") || [])];
    return range ? candidates.filter((item) => range.intersectsNode(item)) : candidates;
  }
  let selectionLayer;
  function paintDraftMath(range) {
    selectionLayer?.remove();
    selectionLayer = null;
    root.classList.toggle("annot-unified-selection", !!range);
    if (range) {
      selectionLayer = el("div", "annot-selection-layer");
      selectionLayer.setAttribute("aria-hidden", "true");
      for (const rect of selectionRects(root, range)) {
        const mark = el("i");
        Object.assign(mark.style, { left: rect.left + "px", top: rect.top + "px", width: rect.width + "px", height: rect.height + "px" });
        selectionLayer.append(mark);
      }
      document.body.append(selectionLayer);
    }
    const selected = new Set(range ? formulasIn(range.commonAncestorContainer, range) : []);
    for (const node of root.querySelectorAll("[data-annot-math-draft]")) {
      if (!selected.has(node)) delete node.dataset.annotMathDraft;
    }
    for (const node of selected) node.dataset.annotMathDraft = "";
  }
  function paintHighlights(cached = false) {
    const all = [], active = [];
    const formulas = new Map();
    for (const a of anchored()) {
      const emphasized = state.openCards.has(a.id) || a.id === state.hover;
      let math = [];
      if (a.anchor.kind === "text") {
        const range = cached ? a._range : rangeOf(a);
        if (!range) continue;
        a._range = range;
        (emphasized ? active : all).push(range);
        math = formulasIn(range.commonAncestorContainer, range);
      } else if (a.anchor.blockType === "math") {
        const block = blockEl(a.anchor.blockId);
        if (block) math = formulasIn(block);
      }
      for (const formula of math) {
        if (emphasized || !formulas.has(formula))
          formulas.set(formula, emphasized ? "active" : "");
      }
    }
    for (const node of root.querySelectorAll("[data-annot-math]")) {
      if (!formulas.has(node)) node.removeAttribute("data-annot-math");
    }
    for (const [node, value] of formulas) {
      if (node.dataset.annotMath !== value) node.dataset.annotMath = value;
    }
    if (highlights) {
      CSS.highlights.set("sn-annot", new Highlight(...all));
      CSS.highlights.set("sn-annot-active", new Highlight(...active));
    }
  }
  const cards = () => [...(popLayer || root).querySelectorAll(".annot-card[data-id]:not([inert] *)")];
  const scrollKey = id => openCardKey() + "/" + id;
  function rememberCardScroll() {
    for (const card of cards()) {
      const body = card.querySelector(".annot-card-body");
      if (body.clientHeight && body.scrollHeight > body.clientHeight && body.querySelector(".annot-turn"))
        cardScroll.set(scrollKey(card.dataset.id), body.scrollTop);
    }
  }
  function render() {
    if (!state.meta) return;
    rememberCardScroll();
    const previous = new Map(cards().map((card) => {
      const input = card.querySelector(".annot-input");
      const focus = input && document.activeElement === input
        ? [input.selectionStart, input.selectionEnd, input.selectionDirection] : null;
      return [card.dataset.id, { text: input?.value, focus, scroll: card.querySelector(".annot-card-body").scrollTop }];
    }));
    renderInner();
    schedulePendingCheck();
    for (const card of cards()) {
      const id = card.dataset.id, before = previous.get(id);
      const input = card.querySelector(".annot-input"), body = card.querySelector(".annot-card-body");
      if (before && input && before.text !== undefined) input.value = before.text;
      if (before?.focus && input) {
        input.focus({ preventScroll: true });
        input.setSelectionRange(...before.focus);
      }
      if (!body.querySelector(".annot-turn")) continue;
      const top = state.scrollEnd.delete(id) ? undefined : cardScroll.get(scrollKey(id)) ?? before?.scroll;
      const restore = () => { body.scrollTop = top ?? body.scrollHeight; };
      restore();
      const initial = body.scrollTop;
      const pending = [...body.querySelectorAll(".annot-answer")].map(node => answerRendering.get(node)).filter(Boolean);
      const finish = () => {
        if (!body.isConnected) return;
        if (body.scrollTop === initial) restore();
        const key = openCardKey(), saved = inlineScroll.get(key);
        if (restoreInlineScroll && state.mode === "inline" && saved?.id === id) {
          restoreInlineScroll = false;
          inlineScroll.delete(key);
          window.scrollBy({ top: body.getBoundingClientRect().top - saved.top, behavior: "instant" });
        }
      };
      if (pending.length) void Promise.allSettled(pending).then(finish);
      else finish();
    }
  }
  function renderInner() {
    renderMarkNotice();
    state.mode = decideMode();
    if (state.mode === "margin") clearInlineUI();
    else clearUI();
    const map = groups();
    tools?.update(state.list.length, orphaned().length);
    for (const a of anchored()) if (a.anchor.kind !== "text") blockEl(a.anchor.blockId)?.setAttribute("data-annot-target", state.openCards.has(a.id) ? "active" : "");
    const relatedHere = state.related.filter((r) => blockEl(r.blockId) && !state.dismissed?.has(r.annotation.id));
    if (state.mode === "margin") {
      if (!rail && !map.size && !relatedHere.length) { paintHighlights(); return; }
      // Keep the layer and its dots mounted through card updates and transitions.
      if (!rail) {
        rail = el("div", "annot-layer");
        rail.dataset.annotUi = "";
        rail.setAttribute("role", "group");
        rail.setAttribute("aria-label", "批注");
        root.after(rail);
        popLayer = el("div", "annot-layer annot-pop-layer");
        popLayer.dataset.annotUi = "";
        shell.append(popLayer);
      }
      const markers = new Map([...rail.querySelectorAll(".annot-mark")].map((node) => [
        node.dataset.id || "related:" + node.dataset.related, node,
      ]));
      const added = [];
      for (const list of map.values()) {
        for (const a of list) {
          const existing = markers.get(a.id);
          const node = marker(a, existing);
          // A question asked just now pops its dot in; saved ones load quietly.
          if (!existing) { rail.append(node); if (a.local) added.push(node); }
          markers.delete(a.id);
        }
      }
      for (const r of relatedHere) {
        if (map.has(r.blockId)) continue;
        const id = "related:" + r.annotation.id, existing = markers.get(id);
        const node = relatedMarker(r, existing);
        if (!existing) rail.append(node);
        markers.delete(id);
      }
      for (const node of markers.values()) node.remove();
      const cards = new Map();
      for (const list of map.values()) for (const a of list) {
        if (state.openCards.has(a.id)) cards.set(a.id, { blockId: a.anchor.blockId, content: card(a) });
      }
      for (const r of relatedHere) {
        const id = relatedId(r.annotation.id);
        if (state.openCards.has(id) && !map.has(r.blockId)) cards.set(id, { blockId: r.blockId, content: relatedCard(r) });
      }
      const entering = updatePopovers(cards);
      paintHighlights();
      layout();
      if (!reduced.matches) for (const node of added) node.animate(
        [{ scale: 0, opacity: 0 }, { scale: 1.25, opacity: 1, offset: .6 }, { scale: 1 }],
        { duration: 360, easing: "cubic-bezier(.22,1,.36,1)" },
      );
      for (const pop of entering) {
        const side = pop.dataset.place === "side";
        pop.animate(
          [{ opacity: 0, scale: reduced.matches ? 1 : side ? .96 : .985 }, { opacity: 1, scale: 1 }],
          { duration: reduced.matches ? 120 : 230, easing: "cubic-bezier(.22,1,.36,1)" },
        );
      }
      return;
    } else {
      for (const [blockId, list] of map) placeInline(blockEl(blockId), noteFor(blockId, list));
      for (const r of relatedHere) if (!map.has(r.blockId)) placeInline(blockEl(r.blockId), relatedFor(r));
    }
    paintHighlights();
  }
  function placeInline(target, node) {
    if (!target) return;
    node.dataset.annotUi = "";
    if (target.tagName === "LI") target.append(node);
    else target.after(node);
  }
  function scheduleLayout() {
    if (!state.meta || (!rail && !toolbar) || layoutFrame) return;
    layoutFrame = requestAnimationFrame(() => {
      layoutFrame = 0;
      layout();
      positionToolbar();
      if (column?.getAnimations().some((animation) => animation.transitionProperty === "translate" &&
          (animation.pending || animation.playState === "running"))) scheduleLayout();
    });
  }
  function layout() {
    if (rail) layoutLayer();
  }

  // Dots sit just right of the text, centred on the asked line; the card goes
  // beside the sentence when the window has room, otherwise just below it.
  const SIDE_MIN = 240, SIDE_MAX = 372, SIDE_GAP = 34, WIDE_MAX = 760;
  function layoutLayer() {
    const L = rail.getBoundingClientRect();
    const nb = root.getBoundingClientRect(), cs = getComputedStyle(root);
    const textL = nb.left + parseFloat(cs.paddingLeft || 0) - L.left;
    const textR = nb.right - parseFloat(cs.paddingRight || 0) - L.left;
    const viewLeft = (viewport?.offsetLeft ?? 0) + 12;
    const viewRight = (viewport?.offsetLeft ?? 0) + (viewport?.width ?? page.clientWidth) - 16;
    const used = [];
    const markers = new Map();
    for (const m of rail.querySelectorAll(".annot-mark")) {
      const a = state.list.find((x) => x.id === m.dataset.id);
      const r = a?._range?.getClientRects()[0];
      let y;
      if (r) y = r.top + r.height / 2 - L.top;
      else { const b = blockEl(m.dataset.block)?.getBoundingClientRect(); y = b ? b.top + 14 - L.top : -9999; }
      const edge = viewRight - L.left;
      let x = Math.min(textR + 16, edge);
      while (used.some(([ux, uy]) => Math.abs(uy - y) < 10 && Math.abs(ux - x) < 11)) {
        if (x + 11 > edge) y += 12;
        else x += 11;
      }
      used.push([x, y]);
      const position = { x: Math.round(x), y: Math.round(y) };
      markers.set(m.dataset.id || relatedId(m.dataset.related), position);
      m.style.translate = position.x + "px " + position.y + "px";
    }
    const deck = popLayer.getBoundingClientRect();
    const left = Math.max(viewLeft - L.left, textL), right = Math.min(viewRight - L.left, textR);
    const cards = [];
    for (const pop of popLayer.querySelectorAll(".annot-pop:not([inert])")) {
      const marker = markers.get(pop.dataset.id);
      if (!marker) continue;
      const a = state.list.find((x) => x.id === pop.dataset.id);
      const rects = a?._range?.getClientRects();
      const last = rects?.[rects.length - 1] ?? blockEl(pop.dataset.block)?.getBoundingClientRect();
      const sideX = Math.max(textR + SIDE_GAP, marker.x + 18);
      const free = viewRight - L.left - sideX;
      const wide = state.wideCard === pop.dataset.id;
      const side = !wide && free >= SIDE_MIN;
      const width = side ? Math.min(SIDE_MAX, free) : Math.min(wide ? WIDE_MAX : 430, Math.max(0, right - left));
      pop.toggleAttribute("data-wide", wide);
      const toggle = pop.querySelector(".annot-expand");
      if (toggle) paintWideToggle(toggle, wide);
      const belowX = Math.max(left, Math.min(right - width, (last ? last.right - L.left : textR) - width + 40));
      const x = side ? sideX : belowX;
      // Both positions use note coordinates. Crossing the viewport edge never
      // clamps a card or moves it above the selected passage.
      const markerTop = L.top + marker.y;
      const belowTop = (last?.bottom ?? markerTop) + 10;
      const y = side ? markerTop : belowTop;
      pop.dataset.place = side ? "side" : "below";
      pop.style.setProperty("--annot-pop-origin-x", Math.max(0, Math.min(width, marker.x - x)) + "px");
      pop.style.width = Math.floor(width) + "px";
      pop.style.left = Math.round(x + L.left - deck.left) + "px";
      pop.style.top = Math.round(y - deck.top) + "px";
      cards.push({ pop, x, y, width });
    }
    cards.sort((a, b) => a.y - b.y);
    for (const [index, current] of cards.entries()) {
      const next = cards.slice(index + 1).find((candidate) =>
        candidate.x < current.x + current.width && candidate.x + candidate.width > current.x);
      const space = next ? next.y - current.y - 12 : Infinity;
      const cap = current.pop.hasAttribute("data-wide") ? Math.max(640, Math.min(900, innerHeight * 0.86)) : 640;
      current.pop.style.setProperty("--annot-pop-max-height", Math.min(cap, space >= 216 ? space : cap) + "px");
      current.pop.style.setProperty("--annot-pop-order", index + 1);
    }
  }
  function bringPopoverForward(id) {
    const target = popLayer?.querySelector('.annot-pop:not([inert])[data-id="' + CSS.escape(id) + '"]');
    if (!target) return;
    popLayer.querySelector(".annot-pop[data-foreground]")?.removeAttribute("data-foreground");
    target.dataset.foreground = "";
  }
  function updatePopovers(cards) {
    const entering = [];
    const existing = new Map([...popLayer.querySelectorAll(".annot-pop")].map((node) => [node.dataset.id, node]));
    for (const [id, node] of existing) {
      if (cards.has(id) || node.inert) continue;
      if (node.contains(document.activeElement)) {
        const related = id.startsWith("related:");
        const triggerId = CSS.escape(related ? id.slice(8) : id);
        rail.querySelector('.annot-mark[data-' + (related ? "related" : "id") + '="' + triggerId + '"]')?.focus({ preventScroll: true });
      }
      popSize.unobserve(node);
      node.inert = true;
      const pending = node.getAnimations().map((animation) => animation.finished);
      node.exit = pending;
      void Promise.allSettled(pending).then(() => {
        if (node.exit === pending && node.inert) node.remove();
      });
    }
    for (const [id, { blockId, content }] of cards) {
      const pop = existing.get(id) || el("div", "annot-pop");
      pop.exit = null;
      pop.inert = false;
      pop.dataset.id = id;
      pop.dataset.block = blockId;
      pop.replaceChildren(content);
      if (!pop.isConnected) {
        pop.addEventListener("pointerdown", () => bringPopoverForward(id));
        popLayer.append(pop);
        entering.push(pop);
      }
      popSize.observe(pop);
    }
    return entering;
  }

  function marker(a, b = el("button", "annot-mark")) {
    if (!b.dataset.id) {
      b.type = "button";
      b.dataset.id = a.id;
      b.onclick = () => (state.openCards.has(a.id) ? collapse(a.id) : void expand(a.id));
      b.addEventListener("pointerenter", () => bringPopoverForward(a.id));
      b.addEventListener("focus", () => bringPopoverForward(a.id));
      hoverLink(b, [a]);
    }
    b.dataset.block = a.anchor.blockId;
    b.dataset.status = a.status;
    b.toggleAttribute("data-resolved", !!a.resolved);
    const label = a.status === "pending" ? "正在回答" : plainQuote(summaryOf(a)).slice(0, 80);
    b.title = label;
    b.setAttribute("aria-label", "批注：" + label);
    b.setAttribute("aria-expanded", String(state.openCards.has(a.id)));
    return b;
  }
  function relatedMarker(r, b = el("button", "annot-mark is-related", ICON("history"))) {
    if (!b.dataset.related) {
      b.type = "button";
      b.dataset.related = r.annotation.id;
      b.title = "你在别的笔记问过类似问题";
      b.setAttribute("aria-label", b.title);
      b.onclick = () => toggleRelated(r.annotation.id);
      b.addEventListener("pointerenter", () => bringPopoverForward(relatedId(r.annotation.id)));
      b.addEventListener("focus", () => bringPopoverForward(relatedId(r.annotation.id)));
    }
    b.dataset.block = r.blockId;
    b.setAttribute("aria-expanded", String(state.openCards.has(relatedId(r.annotation.id))));
    return b;
  }
  function toggleRelated(id) {
    const key = relatedId(id);
    setOpenCard(key, !state.openCards.has(key));
    render();
    if (state.openCards.has(key)) bringPopoverForward(key);
  }
  function relatedCard(r) {
    const node = el("article", "annot-card annot-related-card");
    node.setAttribute("aria-label", "相关问题");
    const head = el("header", "annot-card-head", `<p class="annot-related-title">${ICON("history")}<span>你在别的笔记问过类似问题</span></p>`);
    const close = el("button", "annot-icon-button annot-close", ICON("close"));
    close.type = "button";
    close.setAttribute("aria-label", "收起");
    close.onclick = () => collapse(relatedId(r.annotation.id));
    head.append(close);
    const body = el("div", "annot-card-body annot-related-body");
    body.innerHTML = `<p class="annot-related-note">${esc(r.annotation.course ? r.annotation.course + " · " : "")}${esc(r.annotation.noteTitle)}</p><blockquote class="annot-quote">${esc(plainQuote(r.annotation.quote))}</blockquote>${r.annotation.question ? `<p class="annot-related-q">${esc(r.annotation.question)}</p>` : ""}${r.annotation.summary ? `<p class="annot-related-a">${esc(r.annotation.summary)}</p>` : ""}`;
    const row = el("footer", "annot-related-actions");
    const go = el("button", "annot-text-button", `打开${ICON("arrow-right")}`);
    go.type = "button";
    go.onclick = () => void openElsewhere(r.annotation.noteId, r.annotation.id);
    const hide = el("button", "annot-text-button is-quiet", "不再提示");
    hide.type = "button";
    hide.onclick = () => { (state.dismissed ||= new Set()).add(r.annotation.id); collapse(relatedId(r.annotation.id)); };
    row.append(go, hide);
    node.append(head, body, row);
    return node;
  }

  // -------------------------------------------------------------- notes
  function summaryOf(a) {
    if (a.local && a.status === "pending") return "";
    if (a.kind === "highlight") return "高亮 · " + (a.anchor?.quote || "");
    if (a.kind === "note") return "笔记 · " + (a.summary || "");
    return a.summary || a.question || a.anchor?.quote || "";
  }
  function noteFor(blockId, list) {
    const node = el("div", "annot-note");
    node.dataset.block = blockId;
    if (list.some((a) => state.openCards.has(a.id))) {
      node.classList.add("is-open");
      for (const a of list) node.append(state.openCards.has(a.id) ? card(a) : line(a, list.length > 1));
      return node;
    }
    if (list.length > 1 && state.groupOpen !== blockId) {
      const pending = list.some((a) => a.status === "pending");
      const chip = el("button", "annot-chip annot-group", `<span class="annot-stack">${list.slice(0, 3).map(() => "<i></i>").join("")}</span><span>${list.length} 条批注</span>${pending ? loadingMarkup : ""}`);
      chip.type = "button";
      chip.setAttribute("aria-expanded", "false");
      chip.onclick = () => { state.groupOpen = blockId; render(); };
      hoverLink(chip, list);
      node.append(chip);
      return node;
    }
    if (list.length > 1) node.classList.add("is-group");
    for (const a of list) node.append(line(a, list.length > 1));
    if (list.length > 1) {
      const fold = el("button", "annot-fold", "收起");
      fold.type = "button";
      fold.onclick = () => { state.groupOpen = ""; render(); };
      node.append(fold);
    }
    return node;
  }
  function hoverLink(node, list) {
    node.addEventListener("pointerenter", () => { state.hover = list[0]?.id; paintHighlights(); });
    node.addEventListener("pointerleave", () => { state.hover = ""; paintHighlights(); });
  }
  function line(a, showQuote) {
    const button = el("button", "annot-line");
    button.type = "button";
    button.dataset.id = a.id;
    button.dataset.status = a.status;
    if (a.resolved) button.dataset.resolved = "";
    const pending = a.status === "pending";
    const failed = a.status === "failed" || a.status === "stopped";
    button.innerHTML =
      (showQuote ? `<span class="annot-line-quote">${esc(plainQuote(a.anchor.quote).slice(0, 40))}</span>` : "") +
      `<span class="annot-line-text">${pending ? loadingMarkup : esc(summaryOf(a))}</span>` +
      (failed ? '<span class="annot-line-flag">未完成</span>' : a.origin === "mcp" ? `<span class="annot-line-origin" title="外部 AI 写入">${SVG.spark}</span>` : a.resolved ? `<span class="annot-line-origin" title="已解决">${SVG.check}</span>` : "");
    button.setAttribute("aria-expanded", "false");
    button.onclick = () => void expand(a.id);
    hoverLink(button, [a]);
    return button;
  }
  function relatedFor(r) {
    const node = el("div", "annot-note annot-related");
    node.dataset.block = r.blockId;
    const open = state.openCards.has(relatedId(r.annotation.id));
    const button = el("button", "annot-chip annot-related-chip", `${ICON("history")}<span class="annot-related-label">你在别的笔记问过类似问题</span>`);
    button.type = "button";
    button.setAttribute("aria-expanded", String(open));
    button.onclick = () => toggleRelated(r.annotation.id);
    node.append(button);
    if (open) {
      const body = el("div", "annot-related-body");
      body.innerHTML = `<p class="annot-related-note">${esc(r.annotation.course ? r.annotation.course + " · " : "")}${esc(r.annotation.noteTitle)}</p><blockquote class="annot-quote">${esc(plainQuote(r.annotation.quote))}</blockquote>${r.annotation.question ? `<p class="annot-related-q">${esc(r.annotation.question)}</p>` : ""}${r.annotation.summary ? `<p class="annot-related-a">${esc(r.annotation.summary)}</p>` : ""}`;
      const actions = el("div", "annot-related-actions");
      const go = el("button", "annot-text-button", `打开${ICON("arrow-right")}`);
      go.type = "button";
      go.onclick = () => void openElsewhere(r.annotation.noteId, r.annotation.id);
      const hide = el("button", "annot-text-button is-quiet", "不再提示");
      hide.type = "button";
      hide.onclick = () => { (state.dismissed ||= new Set()).add(r.annotation.id); collapse(relatedId(r.annotation.id)); };
      actions.append(go, hide);
      body.append(actions);
      node.append(body);
    }
    return node;
  }
  async function openElsewhere(noteId, annotationId) {
    if (state.meta?.id === noteId) return expand(annotationId, { scroll: true });
    state.pendingOpenNext = annotationId;
    await openNote(noteId, annotationId);
  }

  // -------------------------------------------------------------- card
  function markContent(a, body, redraw = () => {}) {
    body.append(el("p", "annot-origin", `${a.kind === "note" ? SVG.note : SVG.highlight}<span>${a.origin === "mcp" ? "外部 AI 创建的" : "我的"}${markLabel(a)}</span>`));
    if (a.local) {
      const content = el("div", "annot-answer markdown-body");
      void renderMarkdownInto(content, a.bodyMarkdown || "").then(scheduleLayout);
      body.append(content);
      return el("footer", "annot-actions", a.syncError ? "尚未同步，请重试" : "正在后台同步…");
    }
    if (a.kind === "note") {
      const content = el("div", "annot-answer markdown-body");
      void renderMarkdownInto(content, a.bodyMarkdown || "").then(scheduleLayout);
      body.append(content);
      const edit = el("button", "annot-pill", "编辑笔记");
      edit.type = "button";
      const openEditor = (focus = true) => {
        if (!noteDrafts.has(a.id)) noteDrafts.set(a.id, { text: a.bodyMarkdown || "", revision: a.revision });
        const draft = noteDrafts.get(a.id);
        const form = el("form", "annot-note-editor"), input = el("textarea", "annot-input");
        input.value = draft.text; input.rows = 5; input.maxLength = 20000; input.setAttribute("aria-label", "笔记内容");
        input.oninput = () => { draft.text = input.value; };
        const save = el("button", "annot-pill is-strong", "保存笔记"); save.type = "submit";
        const cancel = el("button", "annot-pill", "取消"); cancel.type = "button"; cancel.onclick = () => { noteDrafts.delete(a.id); render(); redraw(); };
        form.append(input, save, cancel); content.replaceWith(form); edit.remove(); if (focus) input.focus();
        form.onsubmit = async e => { e.preventDefault(); if (!input.value.trim() || save.disabled) return; save.disabled = true;
          try { const saved = await post({ action: "update", id: a.id, revision: draft.revision, bodyMarkdown: input.value }); Object.assign(a, saved.annotation); noteDrafts.delete(a.id); details.delete(a.id); await refresh({ force: true }); redraw(); }
          catch (error) {
            if (error.status === 409 && error.data?.annotation) {
              Object.assign(a, error.data.annotation);
              draft.revision = error.data.annotation.revision;
              details.delete(a.id);
              try { await refresh({ force: true }); } catch {}
              redraw();
              toast("云端内容已更新，请检查草稿后重试");
            } else toast(error.message);
            save.disabled = false;
          }
        };
      };
      edit.onclick = () => openEditor();
      body.append(edit);
      if (noteDrafts.has(a.id)) openEditor(false);
    }
    const footer = el("footer", "annot-actions"), remove = el("button", "annot-pill", `${SVG.trash}<span>删除${markLabel(a)}</span>`);
    remove.type = "button";
    remove.onclick = () => {
      // The undo lives outside the modal; close it so the button is not inert.
      if (sheet?.open) sheet.close();
      removeWithUndo(a);
    };
    footer.append(remove);
    return footer;
  }
  function paintWideToggle(button, wide) {
    const pressed = String(wide);
    if (button.getAttribute("aria-pressed") === pressed) return;
    button.innerHTML = wide ? SVG.shrink : ICON("expand");
    button.title = wide ? "缩小" : "放大卡片";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-pressed", pressed);
  }
  function card(a) {
    const node = el("article", "annot-card");
    node.dataset.id = a.id;
    node.toggleAttribute("data-practice", !!a.practice);
    node.setAttribute("aria-label", "批注");
    const head = el("header", "annot-card-head");
    const quote = el("button", "annot-quote");
    fillQuote(quote, a.anchor, a._range || (a.anchor.kind === "text" ? rangeOf(a) : null));
    quote.type = "button";
    quote.title = "定位到原文";
    quote.onclick = () => flash(a, true);
    const close = el("button", "annot-icon-button annot-close", ICON("close"));
    close.type = "button";
    close.setAttribute("aria-label", "收起批注");
    close.onclick = () => collapse(a.id);
    head.append(quote);
    if (!a.kind || a.kind === "annotation") {
      const wide = el("button", "annot-icon-button annot-expand");
      wide.type = "button";
      paintWideToggle(wide, state.wideCard === a.id);
      wide.onclick = () => {
        state.wideCard = state.wideCard === a.id ? "" : a.id;
        scheduleLayout();
      };
      head.append(wide);
    }
    head.append(close);
    node.append(head);
    const body = el("div", "annot-card-body");
    node.append(body);
    if (a.kind === "note" || a.kind === "highlight") {
      node.append(markContent(a, body));
      return node;
    }
    const turns = a.turns || [];
    if (!turns.length && a.local) turns.push({ id: a.turnId, question: a.question, status: a.status, answer: "" });
    if (!turns.length && !a.local) body.append(el("p", "annot-loading", loadingMarkup));
    for (const t of turns) body.append(turnView(a, t));
    if (a.origin === "mcp") body.prepend(el("p", "annot-origin", `${SVG.spark}<span>由外部 AI 写入</span>`));
    node.append(composer(a));
    node.append(actions(a));
    return node;
  }
  function fillQuote(node, anchor, range, fallback = "") {
    if (anchor.kind === "image") { node.textContent = "配图"; return; }
    const block = blockEl(anchor.blockId);
    let parts = range && block ? selectionQuoteParts(block, range) : [];
    if (fallback && anchor.blockType !== "math" && !parts.some((part) => part.math)) {
      parts = [{ text: fallback.slice(0, 80) }];
    } else if (!parts.length) {
      parts.push(anchor.blockType === "math"
        ? { text: anchor.quote, math: true }
        : { text: plainQuote(anchor.quote || fallback) });
    }
    renderQuoteParts(node, parts);
    node.classList.toggle("is-rendered", parts.some((part) => part.math));
  }
  function turnView(a, t) {
    const wrap = el("section", "annot-turn");
    const quiz = t.meta?.quiz;
    if (quiz && answerCache.has("quiz:" + t.id)) return answerCache.get("quiz:" + t.id);
    if (!quiz && t.status === "pending" && (t.intent || t.meta?.intent) === "quiz") {
      wrap.classList.add("is-quiz", "is-pending");
      wrap.append(el("p", "annot-quiz-label", `${SVG.quiz}<span>自测</span>`), answeringStatus(t));
      return wrap;
    }
    if (quiz) {
      answerCache.set("quiz:" + t.id, wrap);
      wrap.classList.add("is-quiz");
      wrap.append(el("p", "annot-quiz-label", `${SVG.quiz}<span>自测</span>`));
      const q = el("div", "annot-answer markdown-body");
      void renderMarkdownInto(q, normalizeAnswerMarkdown(quiz.question), []);
      wrap.append(q);
      const row = el("div", "annot-quiz-actions");
      const hint = el("button", "annot-pill", "提示");
      const reveal = el("button", "annot-pill is-strong", "看答案");
      hint.type = reveal.type = "button";
      const hintBox = el("p", "annot-quiz-hint"); hintBox.hidden = true; hintBox.textContent = quiz.hint || "先回到原句，想一想它的前提条件。";
      const answer = el("div", "annot-answer markdown-body annot-quiz-answer"); answer.hidden = true;
      hint.onclick = () => { hintBox.hidden = !hintBox.hidden; hint.setAttribute("aria-pressed", String(!hintBox.hidden)); scheduleLayout(); };
      reveal.onclick = async () => { if (!answer.childNodes.length) await renderMarkdownInto(answer, normalizeAnswerMarkdown(quiz.answer), []); answer.hidden = !answer.hidden; reveal.textContent = answer.hidden ? "看答案" : "收起答案"; scheduleLayout(); };
      row.append(hint, reveal);
      wrap.append(row, hintBox, answer);
      return wrap;
    }
    const displayImages = turnDisplayImages(t);
    const q = el("p", "annot-question");
    q.textContent = displayImageQuestion(t.question, displayImages.length > 0);
    wrap.append(el("p", "annot-role is-user", "我的问题"));
    if (q.textContent) wrap.append(q);
    const imageRow = renderTurnImages(displayImages, {
      compact: true,
      onLoad: () => { if (state.openCards.has(a.id)) scheduleLayout(); },
    });
    if (imageRow) wrap.append(imageRow);
    wrap.append(el("p", "annot-role", "AI 回答"));
    if (t.status === "pending") {
      wrap.append(answeringStatus(t));
      return wrap;
    }
    if (t.status === "failed" || t.status === "stopped") {
      const timedOut = t.errorCode === "site_ai_timeout";
      const failoverFailed = t.errorCode === "site_ai_failover_failed";
      const sent = timedOut || failoverFailed || ["site_ai_already_sent", "stream_interrupted"].includes(t.errorCode);
      const message = t.error || (timedOut ? "站点赠送 AI 响应超时，本次已计入额度"
        : failoverFailed ? "主备服务均未能完成回答，本次不计入个人用量"
        : t.errorCode === aiAttachmentLimitCode ? aiAttachmentLimitMessage
        : t.errorCode === "site_ai_input_limit" ? "问题太长，请缩短后重试"
        : t.errorCode === "stream_interrupted" ? interruptionMessage(t.reason)
        : sent ? "此请求已发送，请重新提问" : t.status === "stopped" ? "已停止"
        : t.errorCode === "timeout" ? "AI 响应超时，请重试" : "回答没有完成");
      if (t.partial) wrap.append(answerNode({ id: t.id + ":partial", answer: t.partial, meta: t.meta }, { incomplete: true }));
      const fail = el("div", "annot-failed ai-turn-status", `<span>${esc(message)}</span>`);
      const retry = el("button", "ai-turn-action", sent ? "重新提问" : "重试");
      retry.type = "button";
      retry.disabled = a.status === "pending";
      if (sent) retry.title = "重新提问会发起一次新的调用";
      retry.onclick = () => {
        const withoutImages = retryImageQuestion(t.question);
        const question = retryFileQuestion(withoutImages);
        const images = retryImages.get(t.id);
        const rejectedFiles = t.errorCode === aiAttachmentLimitCode;
        const questionTooLong = t.errorCode === "site_ai_input_limit";
        const files = rejectedFiles ? [] : retryFiles.get(t.id);
        const missingImages = withoutImages !== t.question && !images?.length;
        const missingFiles = question !== withoutImages && !files?.length;
        if (missingImages || missingFiles || rejectedFiles || questionTooLong) {
          const draft = attachmentDrafts.get(a.id) || { images: [], files: [] };
          const restoreImages = (rejectedFiles || questionTooLong) && images?.length && !draft.images.length;
          if (restoreImages) draft.images = [...images];
          if (questionTooLong && files?.length && !draft.files.length) draft.files = [...files];
          draft.message = [missingImages && reattachImageMessage,
            questionTooLong && message,
            rejectedFiles ? aiAttachmentLimitMessage : missingFiles && reattachFileMessage,
            restoreImages && "原图片已保留。"].filter(Boolean).join(" ");
          attachmentDrafts.set(a.id, draft);
          render();
          const input = cards().find(card => card.dataset.id === a.id)?.querySelector(".annot-input");
          if (input) {
            if (!input.value) {
              input.value = question;
              input.dispatchEvent(new Event("input"));
            }
            input.focus();
          }
          return;
        }
        void ask({
          annotation: a, question, turnId: sent ? "" : t.id, images, files,
          intent: t.intent || t.meta?.intent || (question === ANNOTATION_INTENTS.quiz ? "quiz" : a.intent || "custom"),
        });
      };
      fail.append(retry);
      wrap.append(fail);
      return wrap;
    }
    const answer = answerNode(t);
    wrap.append(answer);
    if (t.answer) {
      const actions = el("div", "ai-answer-actions");
      actions.append(copyAnswer(t.answer), answerAction("image", "分享为图片", () =>
        downloadAnswerImage(t.question, answer), "已下载"), answerAction("retry", "重新生成", async () => {
        if (/\n\[(?:文件|图片) ×\d+\]$/.test(t.question)) throw Error("请重新添加原附件后提问");
        if (a.turns.some(turn => turn.status === "pending")) throw Error("请等当前回答结束");
        await ask({ annotation: a, question: t.question, intent: t.intent || t.meta?.intent || a.intent });
      }));
      wrap.append(actions);
    }
    const sources = (t.meta?.sources || []).filter(Boolean);
    if (sources.length) {
      const row = el("div", "annot-sources");
      for (const s of sources) {
        const chip = el("a", "annot-source", "");
        chip.target = "_blank";
        chip.rel = "noopener";
        if (s.kind === "note") { chip.innerHTML = `<span class="annot-source-kind">笔记</span><span class="annot-source-label">${esc(s.label)}</span>`; chip.href = `?note=${encodeURIComponent(state.meta.id)}#block-${encodeURIComponent(s.blockId)}`; }
        else if (s.kind === "source") { chip.innerHTML = `<span class="annot-source-kind">课堂</span>S${esc(s.id)}`; chip.href = `?note=${encodeURIComponent(state.meta.id)}#source-${encodeURIComponent(s.id)}`; }
        else { chip.innerHTML = `<span class="annot-source-kind">相关课件</span><span class="annot-source-label">${esc(s.label)}${s.page ? " · p" + s.page : ""}</span>`; chip.href = materialHref(s.id, s.page); }
        row.append(chip);
      }
      wrap.append(row);
    }
    return wrap;
  }
  function answeringStatus(turn) {
    const view = createAILiveView(turn, "annot-answer", paintCitations);
    turn.liveView = view;
    return view;
  }
  function paintCitations(answer, turn) {
    decorateCitations(answer, {
      references: turn.meta?.references,
      currentNote: state.meta,
      knownNote,
    });
  }
  function answerNode(t, { incomplete = false } = {}) {
    const key = t.id + "\u0000" + (t.answer || "");
    let answer = answerCache.get(key);
    if (answer) return answer;
    answer = el("div", "annot-answer markdown-body");
    const rendering = renderMarkdownInto(answer, normalizeAnswerMarkdown(t.answer, { incomplete }), answerImageAssets(t.answer)).then(() => {
      paintCitations(answer, t);
      scheduleLayout();
    }).finally(() => answerRendering.delete(answer));
    answerRendering.set(answer, rendering);
    answerCache.set(key, answer);
    if (answerCache.size > 240) answerCache.delete(answerCache.keys().next().value);
    return answer;
  }
  function attachmentControls(form, input, send, draft, busy, updateLayout) {
    if (practice) return;
    const pick = el("button", "annot-attach ai-composer-icon", "+");
    pick.type = "button";
    pick.setAttribute("aria-label", "添加图片或文件");
    pick.title = pick.getAttribute("aria-label");
    const file = el("input");
    file.type = "file"; file.accept = aiAttachmentAccept; file.multiple = true; file.hidden = true;
    const previews = el("div", "annot-image-previews"), status = el("small", "annot-image-status");
    status.setAttribute("role", "status");
    const unavailable = () => sync.credentials?.ai?.configured
      ? "当前个人模型未开启图片支持。请在 AI 设置中启用支持视觉的模型，或发送纯文字。"
      : "站点 AI 暂无支持图片的模型，可以继续发送纯文字。";
    function paint() {
      previews.replaceChildren();
      pick.disabled = send.disabled = busy || draft.loading;
      draft.images.forEach((src, index) => {
        const item = el("span"), img = el("img"), remove = el("button", "ai-remove-thumb", "×");
        img.src = src; img.alt = "待发送图片 " + (index + 1);
        remove.type = "button"; remove.disabled = pick.disabled;
        remove.setAttribute("aria-label", "移除图片 " + (index + 1));
        remove.onclick = () => { draft.images.splice(index, 1); draft.message = ""; paint(); };
        item.append(img, remove); previews.append(item);
      });
      draft.files.forEach((file, index) => previews.append(aiFileChip(file, () => {
        draft.files.splice(index, 1); draft.message = ""; paint();
      }, pick.disabled)));
      previews.hidden = !previews.children.length;
      status.textContent = draft.message || "";
      status.hidden = !draft.message;
      if (form.isConnected) updateLayout();
    }
    async function add(files) {
      if (!files.length || busy || draft.loading) return;
      draft.loading = true; draft.message = ""; paint();
      try {
        const own = sync.credentials?.ai;
        const quota = own?.configured ? null : await api("/sharingnotes/api/ai/quota");
        for (const file of files) {
          const image = isImageFile(file);
          const budget = Number.isFinite(quota?.attachmentBudget) ? aiSiteFileBudget(quota.attachmentBudget, draft.images.length + Number(image)) : Infinity;
          if (image) {
            if (!(own?.configured ? own.vision : quota?.vision)) { draft.message = unavailable(); continue; }
            if (draft.images.length >= 4) throw Error("每个问题最多添加 4 张图片");
            validateAIFileBudget(draft.files, budget);
            draft.images.push(await prepareImage(file));
          } else {
            draft.files.push(await prepareAIFile(file, draft.files, budget));
          }
        }
      } catch (error) { draft.message = error.message; }
      finally { draft.loading = false; paint(); if (!form.isConnected) render(); }
    }
    pick.onclick = () => file.click();
    file.onchange = () => { void add([...file.files]); file.value = ""; };
    const receive = (event, transfer) => {
      const files = [...(transfer?.files || [])];
      if (files.length) { event.preventDefault(); void add(files); }
    };
    input.addEventListener("paste", event => receive(event, event.clipboardData));
    input.addEventListener("dragover", event => { if (event.dataTransfer?.types.includes("Files")) event.preventDefault(); });
    input.addEventListener("drop", event => receive(event, event.dataTransfer));
    form.prepend(previews, status, file);
    input.before(pick);
    paint();
  }
  function composer(a) {
    const form = el("form", "annot-composer");
    const input = el("textarea", "annot-input");
    input.rows = 1;
    input.placeholder = "接着问…";
    input.setAttribute("aria-label", "继续追问");
    const send = el("button", "annot-send", SVG.send);
    send.type = "submit";
    send.setAttribute("aria-label", "发送");
    const busy = (a.turns || []).some((t) => t.status === "pending") || a.status === "pending";
    const draft = attachmentDrafts.get(a.id) || { images: [], files: [] };
    attachmentDrafts.set(a.id, draft);
    send.disabled = busy;
    input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(140, input.scrollHeight) + "px"; scheduleLayout(); });
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); form.requestSubmit(); } });
    form.onsubmit = (e) => {
      e.preventDefault();
      const question = input.value.trim() || (draft.files.length ? "请解释附件内容" : draft.images.length ? "请解释图片内容" : "");
      if (!question || send.disabled) return;
      input.value = "";
      attachmentDrafts.delete(a.id);
      void ask({ annotation: a, question, intent: "custom", images: draft.images, files: draft.files });
    };
    form.append(input, send);
    attachmentControls(form, input, send, draft, busy, scheduleLayout);
    return form;
  }
  // Every action answers on the press itself; the server catches up in the
  // background and a failure puts things back with a note.
  function actions(a) {
    const row = el("footer", "annot-actions");
    // Short visible labels: phones show no hover tooltips.
    const make = (html, label, fn, extra = "", text = "") => { const b = el("button", "annot-icon-button has-label " + extra, html + `<span class="annot-action-label">${text}</span>`); b.type = "button"; b.setAttribute("aria-label", label); b.title = label; b.onclick = fn; row.append(b); return b; };
    const setIcon = (b, html) => b.replaceChildren(...new DOMParser().parseFromString(`<body>${html}</body>`, "text/html").body.childNodes, b.querySelector(".annot-action-label"));
    const quizBusy = (a.turns || []).some((t) => t.status === "pending" && (t.intent || t.meta?.intent) === "quiz");
    const quiz = make(SVG.quiz, quizBusy ? "正在出题" : "出一道自测题", () => {
      if (quiz.classList.contains("is-busy")) return;
      quiz.classList.add("is-busy");
      void ask({ annotation: a, question: ANNOTATION_INTENTS.quiz, intent: "quiz" });
    }, quizBusy ? "is-busy" : "", "自测题");
    quiz.disabled = a.status === "pending" || (a.turns || []).some((t) => t.status === "pending");
    if (quizBusy) quiz.setAttribute("aria-busy", "true");
    const done = make(SVG.check, "", () => setResolved(a, !a.resolved), "annot-done", "解决");
    paintDone(done, !!a.resolved);
    const link = make(ICON("link"), "复制批注链接", () => {
      const url = location.origin + "/sharingnotes/?note=" + a.noteId + "&annotation=" + a.id;
      link.classList.add("is-done");
      setIcon(link, SVG.check);
      toast("已复制批注链接");
      clearTimeout(link._t);
      link._t = setTimeout(() => { link.classList.remove("is-done"); setIcon(link, ICON("link")); }, 1600);
      copyText(url).catch(() => { link.classList.remove("is-done"); setIcon(link, ICON("link")); toast("复制失败，链接：" + url); });
    }, "", "链接");
    row.append(el("span", "annot-spacer"));
    make(SVG.trash, "删除批注", () => removeWithUndo(a), "is-danger", "删除");
    return row;
  }
  function paintDone(button, on) {
    button.classList.toggle("is-on", on);
    button.setAttribute("aria-pressed", String(on));
    button.title = on ? "标记为未解决" : "标记为已解决";
    button.setAttribute("aria-label", button.title);
    const text = button.querySelector(".annot-action-label");
    if (text) text.textContent = on ? "已解决" : "解决";
  }
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); return; } catch {}
    const area = el("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.cssText = "position:fixed;opacity:0;pointer-events:none";
    document.body.append(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (!ok) throw Error("copy");
  }
  // Writes to one annotation go out one at a time, each with the latest
  // revision; a revision conflict (another tab, a summary saved after the
  // answer) is retried with the server's revision instead of failing.
  function queueWrite(a, body) {
    const run = (writes.get(a.id) || Promise.resolve()).catch(() => {}).then(async () => {
      for (let attempt = 0; ; attempt++) {
        try {
          const data = await post({ ...body, id: a.id, revision: a.revision });
          a.revision = data.annotation.revision;
          a.updatedAt = data.annotation.updatedAt;
          const known = details.get(a.id);
          if (known) Object.assign(known, { revision: a.revision, resolved: data.annotation.resolved });
          return data.annotation;
        } catch (error) {
          if (error.status === 409 && error.data?.annotation && attempt < 2) { a.revision = error.data.annotation.revision; continue; }
          throw error;
        }
      }
    });
    writes.set(a.id, run);
    void run.finally(() => { if (writes.get(a.id) === run) writes.delete(a.id); }).catch(() => {});
    return run;
  }
  function reflectResolved(a) {
    const on = !!a.resolved;
    for (const b of document.querySelectorAll(`.annot-card[data-id="${CSS.escape(a.id)}"] .annot-done`)) paintDone(b, on);
    for (const n of root.parentElement.querySelectorAll(`.annot-mark[data-id="${CSS.escape(a.id)}"],.annot-line[data-id="${CSS.escape(a.id)}"]`)) n.toggleAttribute("data-resolved", on);
  }
  function setResolved(a, value) {
    const was = !!a.resolved;
    a.resolved = value;
    reflectResolved(a);
    toast(value ? "已标记为已解决" : "已恢复为待解决");
    if (a.practice) return;
    queueWrite(a, { action: "update", resolved: value }).catch((error) => {
      if (a.resolved !== value) return;
      a.resolved = was;
      reflectResolved(a);
      toast("没能保存，已恢复：" + error.message);
    });
  }
  // Delete at once with an undo; the request goes out when the undo window
  // closes (or right away if the page is being left).
  function removeWithUndo(a) {
    const noteId = a.noteId || state.meta?.id, at = state.list.indexOf(a);
    state.list = state.list.filter((x) => x !== a);
    setOpenCard(a.id, false);
    render();
    const restore = () => {
      if (state.meta?.id !== noteId || state.list.includes(a)) return;
      state.list.splice(Math.max(0, Math.min(at, state.list.length)), 0, a);
      render();
    };
    const commit = (keepalive = false) => {
      const entry = pendingDelete.get(a.id);
      if (!entry) return;
      clearTimeout(entry.timer);
      pendingDelete.delete(a.id);
      if (a.local) return;
      api("/sharingnotes/api/annotations", { method: "POST", keepalive, body: JSON.stringify({ userId: sync.user?.id, action: "delete", id: a.id }) })
        .catch((error) => { if (error.status === 404) return; restore(); toast("删除失败：" + error.message); });
    };
    pendingDelete.set(a.id, { commit, timer: setTimeout(commit, 5000) });
    showUndo("已删除" + markLabel(a), () => {
      const entry = pendingDelete.get(a.id);
      if (!entry) return;
      clearTimeout(entry.timer);
      pendingDelete.delete(a.id);
      restore();
    });
  }
  function flushDeletes() { for (const { commit } of [...pendingDelete.values()]) commit(true); }
  function showUndo(text, onUndo) {
    hideUndo(true);
    const app = document.getElementById("toast");
    if (app) app.hidden = true;
    undo = el("div", "annot-undo", `<span>${esc(text)}</span>`);
    undo.setAttribute("role", "status");
    const button = el("button", "annot-undo-button", "撤销");
    button.type = "button";
    button.onclick = () => { onUndo(); hideUndo(); };
    undo.append(button);
    document.body.append(undo);
    requestAnimationFrame(() => undo?.classList.add("is-shown"));
    clearTimeout(undoTimer);
    undoTimer = setTimeout(() => hideUndo(), 5000);
  }
  function hideUndo(now = false) {
    const node = undo;
    undo = null;
    if (!node) return;
    if (now || reduced.matches) { node.remove(); return; }
    node.classList.remove("is-shown");
    setTimeout(() => node.remove(), 240);
  }
  async function expand(id, { scroll = false } = {}) {
    const a = state.list.find((x) => x.id === id);
    if (!a) return;
    if (a.kind === "highlight") { if (scroll) flash(a, true); return; }
    setOpenCard(id);
    state.groupOpen = "";
    render();
    bringPopoverForward(id);
    if (scroll) flash(a, true);
    if (!a.local) {
      try {
        await loadDetail(id);
        if (state.openCards.has(id)) render();
      } catch (error) { toast(error.message); }
    }
    // Answers render asynchronously; fit once they have their height.
    if (!scroll && state.mode === "inline") setTimeout(() => { if (state.openCards.has(id)) fitCard(id); }, 280);
  }
  // Bring the whole card into view without pushing its sentence off screen.
  function fitCard(id) {
    const card = root.querySelector('.annot-card[data-id="' + CSS.escape(id) + '"]');
    if (!card) return;
    const r = card.getBoundingClientRect();
    const over = r.bottom - (innerHeight - 16);
    if (over > 0) window.scrollBy({ top: Math.min(over, Math.max(0, r.top - 76)), behavior: reduced.matches ? "instant" : "smooth" });
  }
  function collapse(id) {
    if (!state.openCards.has(id)) return;
    setOpenCard(id, false);
    if (state.wideCard === id) state.wideCard = "";
    state.scrollEnd.delete(id);
    render();
  }
  function flash(a, scroll) {
    const target = blockEl(a.anchor?.blockId);
    if (!target) return;
    if (scroll) target.scrollIntoView({ behavior: reduced.matches ? "instant" : "smooth", block: "center" });
    target.classList.remove("annot-flash");
    void target.offsetWidth;
    target.classList.add("annot-flash");
    setTimeout(() => target.classList.remove("annot-flash"), 1400);
  }

  // -------------------------------------------------------------- ask
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  function practiceReply(a, turn, question, intent) {
    const heading = state.byId.get(a.anchor.blockId)?.path?.at(-1) || state.meta.title;
    const quote = plainQuote(a.anchor.quote).slice(0, 120);
    if (intent === "quiz") return {
      status: "completed", answer: "",
      meta: { quiz: { question: `不看原文，用一句话复述「${heading}」里这句话的意思。`, hint: "先找出这句话的主语和它成立的条件。", answer: `示例答案：${quote}` } },
    };
    return { status: "completed", answer: `示例回复 · 你问的是「${heading}」里的这句：\n\n> ${quote}\n\n真实提问时，AI 会结合整篇笔记和课堂原文回答，并在下方列出依据。`, meta: null };
  }
  async function ask({ annotation = null, anchor = null, question, intent = "custom", turnId = "", images = [], files = [] }) {
    if (!state.meta || !sync.user) { toast("请先登录"); return; }
    const epoch = state.epoch, noteId = state.meta.id;
    let a = annotation;
    if (!a) {
      const id = crypto.randomUUID();
      a = { id, threadId: crypto.randomUUID(), requestId: id, noteId, anchor, question, summary: "", status: "pending", anchorState: "anchored", local: true, revision: 0, createdAt: Date.now(), turns: [], intent, practice: !!practice };
      state.list.push(a);
    }
    if (practice && !a.practice) a.statusBeforePractice ??= a.status;
    const id = turnId || crypto.randomUUID();
    if (requests.has(id)) return;
    const controller = new AbortController();
    requests.set(id, controller);
    // The Worker caps the upstream chain at 780 s. Leave time for context and persistence.
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(810000)]);
    a.turns = a.turns || [];
    let turn = a.turns.find((t) => t.id === id);
    if (!turn) { turn = { id, question: question + fileCountText(files.length), status: "pending", answer: "", meta: null, intent, images: images.length ? [...images] : undefined }; a.turns.push(turn); }
    else if (images.length) turn.images = [...images];
    turn.status = "pending";
    turn.draft = "";
    turn.phase = "waiting";
    turn.startedAt = Date.now();
    turn.intent = intent;
    if (images.length) {
      retryImages.set(id, images);
      if (!practice && sync.user?.id) void saveTurnImages(sync.user.id, id, images);
    }
    if (files.length) retryFiles.set(id, files);
    a.status = "pending";
    a.turnId = id;
    setOpenCard(a.id);
    state.scrollEnd.add(a.id);
    render();
    if (practice) {
      // The guide runs the real flow; only the reply is written locally.
      const guide = practice;
      turn.practice = true;
      await wait(reduced.matches ? 0 : 1100);
      requests.delete(id);
      if (epoch !== state.epoch || practice !== guide || !state.list.includes(a)) return;
      Object.assign(turn, practiceReply(a, turn, question, intent));
      a.status = "completed";
      if (!a.summary) a.summary = question.length > 24 ? question.slice(0, 23) + "…" : question;
      if (state.openCards.has(a.id)) state.scrollEnd.add(a.id);
      render();
      guide.onAnswer?.();
      return;
    }
    try {
      const personal = sync.credentials?.ai?.configured;
      const context = await getContext({ withSources: personal !== false, identityOnly: personal === false, signal });
      const data = await requestAI({
        userId: sync.user.id, mode: "annotation", intent, question, context, threadId: a.threadId, turnId: id, images, files,
        annotation: { id: a.id, requestId: a.requestId || a.id, anchor: a.anchor },
      }, {
        signal,
        onUpdate: (event) => {
          if (signal.aborted || epoch !== state.epoch) return;
          if (event.type === "references") {
            const { references, retrievedReferenceCount } = event;
            turn.meta = { ...turn.meta, references, retrievedReferenceCount };
          }
          aiLiveUpdate(turn, event, () => {
            const body = turn.liveView?.closest(".annot-card-body");
            const follow = body && body.scrollHeight - body.clientHeight - body.scrollTop < 48;
            turn.liveView?.update();
            if (follow) body.scrollTop = body.scrollHeight;
            if (state.openCards.has(a.id)) scheduleLayout();
          });
        },
      });
      signal.throwIfAborted();
      if (!data?.annotation && typeof data?.text !== "string") throw new TypeError("Missing AI response");
      if (data.annotation) {
        if (sync.user?.id && data.annotation.turns?.length) await hydrateTurnImages(sync.user.id, data.annotation.turns);
        if (epoch !== state.epoch) return;
        details.set(a.id, data.annotation);
        mergeInto(a, data.annotation);
      } else { turn.answer = data.text; turn.status = "completed"; turn.meta = data.meta; a.status = "completed"; }
      retryImages.delete(id);
      retryFiles.delete(id);
    } catch (error) {
      if (epoch !== state.epoch) return;
      const timeout = error.name === "TimeoutError";
      const interrupted = error instanceof TypeError || error.code === "pending" || (!error.code && error.status >= 500);
      if (timeout || interrupted) {
        // A lost response can still have been committed. Read the same turn
        // before offering a retry. A persisted pending turn is checked again.
        try {
          const saved = await loadDetail(a.id);
          if (saved.turns.some((t) => t.id === id)) return;
        } catch {}
      }
      const current = a.turns?.find((t) => t.id === id) || turn;
      current.status = "failed";
      current.errorCode = timeout ? "timeout" : error.code || "";
      if (error.code === aiAttachmentLimitCode) retryFiles.delete(id);
      current.partial = error.partial || turn.draft || "";
      current.error = timeout ? "等待 AI 回答超时，请重试" : error instanceof TypeError ? "网络中断，请重试" : error.message;
      a.status = "failed";
      if (error.code === "anchor_mismatch") {
        state.list = state.list.filter((x) => x !== a || !a.local);
        if (a.local) setOpenCard(a.id, false);
        toast("原文已更新，请重新选择");
      }
    } finally {
      window.dispatchEvent(new Event("ai-quota-changed"));
      requests.delete(id);
      if (epoch === state.epoch) {
        const body = cards().find(card => card.dataset.id === a.id)?.querySelector(".annot-card-body");
        if (body && body.scrollHeight - body.clientHeight - body.scrollTop < 48) state.scrollEnd.add(a.id);
        render();
      }
    }
  }

  // -------------------------------------------------------------- selection
  function currentSelection() {
    const sel = document.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
    const range = sel.getRangeAt(0);
    if (!root.contains(range.commonAncestorContainer)) return null;
    const startEl = (range.startContainer.nodeType === 3 ? range.startContainer.parentElement : range.startContainer)?.closest?.("[data-block-id]");
    if (!startEl || !root.contains(startEl) || startEl.closest("[data-annot-ui]")) return null;
    return { range, blockEl: startEl };
  }
  function anchorFromSelection({ range, blockEl: target }) {
    const block = state.byId.get(target.dataset.blockId);
    if (!block) return null;
    if (WHOLE_BLOCK.has(block.type)) return makeAnchor(state.model, block, 0, block.text.length);
    // Clamp to the first block: a selection spanning paragraphs anchors to
    // where it starts.
    const clamped = range.cloneRange();
    if (!target.contains(range.endContainer)) clamped.setEnd(target, target.childNodes.length);
    const { text, start, end } = selectionOffsets(target, clamped);
    if (start < 0 || end <= start) return null;
    if (text === block.text) return makeAnchor(state.model, block, start, end);
    // Rendered text differs from the model: find the quote with its context.
    const quote = text.slice(start, end);
    const at = block.text.indexOf(quote);
    if (at >= 0 && block.text.indexOf(quote, at + 1) < 0) return makeAnchor(state.model, block, at, at + quote.length);
    return makeAnchor(state.model, block, 0, block.text.length, { kind: "block" });
  }
  let selectionTimer = 0;
  let selectionPaintFrame = 0;
  let selectingWithPointer = false;
  function selectedHighlights(range) {
    return anchored().filter(a => {
      if (a.kind !== "highlight") return false;
      const block = blockEl(a.anchor.blockId);
      if (!block || !range.intersectsNode(block)) return false;
      const marked = a._range;
      return a.anchor.kind !== "text" || (marked &&
        range.compareBoundaryPoints(Range.START_TO_END, marked) > 0 &&
        range.compareBoundaryPoints(Range.END_TO_START, marked) < 0);
    });
  }
  function presentSelection() {
    const found = state.meta && currentSelection();
    if (!found) { if (!toolbar?.hasAttribute("data-highlight-click")) hideToolbar(); return; }
    const anchor = anchorFromSelection(found);
    if (!anchor) return;
    snapshot = { anchor, range: found.range.cloneRange(), quote: found.range.toString().trim() };
    const matching = state.relocating ? [] : selectedHighlights(found.range);
    const key = matching.map(a => a.id).join(" ");
    // Preserve the same buttons through selection-handle adjustments.
    if (toolbar?.dataset.highlightSelection === key && !toolbar.dataset.composing && !toolbar.classList.contains("is-shared")) positionToolbar();
    else showToolbar(matching);
    paintDraftMath(found.range);
  }
  function onSelection() {
    clearTimeout(selectionTimer);
    // The menu waits for release, but the unified selection must follow the
    // live drag too; otherwise native text/KaTeX backgrounds remain uneven.
    if (selectingWithPointer) {
      if (!selectionPaintFrame) selectionPaintFrame = requestAnimationFrame(() => {
        selectionPaintFrame = 0;
        if (state.meta && selectingWithPointer && !practice?.isDragging()) paintDraftMath(currentSelection()?.range);
      });
      return;
    }
    selectionTimer = setTimeout(() => {
      if (selectingWithPointer || practice?.isDragging() || toolbar?.dataset.composing || toolbar?.contains(document.activeElement)) return;
      presentSelection();
    }, 160);
  }
  function selectPracticeRange(range) {
    if (!practice?.canSelect() || !root.contains(range.commonAncestorContainer)) return;
    clearTimeout(selectionTimer);
    const selection = document.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    presentSelection();
  }
  // The toolbar leaves the way it came: it fades and settles toward the text.
  function hideToolbar({ instant = false } = {}) {
    const node = toolbar;
    toolbar = null;
    if (highlights) CSS.highlights.delete("sn-annot-draft");
    paintDraftMath();
    if (!node) return;
    if (instant || reduced.matches || !node.classList.contains("is-shown")) { node.remove(); return; }
    node.inert = true;
    node.getAnimations().forEach((animation) => animation.finish());
    node.classList.replace("is-shown", "is-leaving");
    setTimeout(() => node.remove(), 200);
  }
  function positionToolbar() {
    if (!toolbar || !snapshot) return;
    if (!toolbar.hasAttribute("data-highlight-click")) paintDraftMath(snapshot.range);
    const rect = (snapshot.range || snapshot.image).getBoundingClientRect();
    const touch = matchMedia("(pointer: coarse)").matches;
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft ?? 0, top = viewport?.offsetTop ?? 0;
    const width = viewport?.width ?? innerWidth;
    const bottom = top + (viewport?.height ?? innerHeight) - 12;
    const header = document.querySelector(".topbar")?.getBoundingClientRect().bottom ?? 0;
    const minY = Math.max(top + 12, header + 10);
    toolbar.style.setProperty("--annot-toolbar-width", Math.max(0, width - 24) + "px");
    toolbar.style.setProperty("--annot-toolbar-height", Math.max(0, bottom - minY) + "px");
    const w = toolbar.offsetWidth, h = toolbar.offsetHeight;
    const reader = root.getBoundingClientRect();
    const viewportRight = left + width - w - 12;
    const minX = Math.max(left + 12, Math.min(viewportRight, reader.left));
    const maxX = Math.max(minX, Math.min(viewportRight, reader.right - w));
    const x = Math.max(minX, Math.min(maxX, rect.left + (rect.width - w) / 2));
    const above = rect.top - h - 10, below = rect.bottom + 14;
    const aboveFits = above >= minY && above + h <= bottom;
    const belowFits = below >= minY && below + h <= bottom;
    // Keep the composer in the viewport if both sides of the selection are tight.
    let preferred = rect.top - minY >= bottom - rect.bottom ? above : below;
    if (aboveFits) preferred = above;
    if (belowFits && (touch || !aboveFits || toolbar.classList.contains("is-note-composing"))) preferred = below;
    const y = Math.max(minY, Math.min(bottom - h, preferred));
    // Grow from, and settle back toward, the selected text.
    const originX = Math.max(0, Math.min(w, rect.left + rect.width / 2 - x));
    toolbar.style.transformOrigin = `${Math.round(originX)}px ${y >= rect.bottom ? 0 : h}px`;
    toolbar.style.transform = `translate(${Math.round(x)}px,${Math.round(y)}px)`;
  }
  let toolbarFrame = 0;
  function scheduleToolbar() {
    if (toolbar && !toolbarFrame) toolbarFrame = requestAnimationFrame(() => {
      toolbarFrame = 0;
      positionToolbar();
    });
  }
  function cancelHighlightButton(a, showQuote = false) {
    const button = el("button", "annot-tool", SVG.highlight);
    const label = showQuote ? "取消高亮：" + a.anchor.quote : "取消高亮";
    button.append(el("span", "", esc(label)));
    button.type = "button";
    button.onclick = () => {
      hideToolbar();
      document.getSelection()?.removeAllRanges();
      if (!state.list.includes(a)) return;
      if (a.local) discardLocalMark(a);
      else removeWithUndo(a);
    };
    return button;
  }
  function showToolbar(matching = [], clicked = false) {
    hideToolbar();
    toolbar = el("div", "annot-toolbar");
    toolbar.dataset.annotUi = "";
    toolbar.setAttribute("role", "toolbar");
    toolbar.setAttribute("aria-label", clicked ? "高亮操作" : "选区操作");
    if (!clicked) toolbar.dataset.highlightSelection = matching.map(a => a.id).join(" ");
    if (clicked) {
      toolbar.dataset.highlightClick = "";
      toolbar.append(cancelHighlightButton(matching[0]));
    } else if (state.relocating) {
      const place = el("button", "annot-tool is-primary", `${SVG.pin}<span>放到这里</span>`);
      place.type = "button";
      place.onclick = () => void rebind(state.relocating, snapshot.anchor);
      toolbar.append(place);
    } else {
      const note = el("button", "annot-tool", `${SVG.note}<span>笔记</span>`);
      note.type = "button"; note.onclick = () => openComposer("note");
      const highlight = el("button", "annot-tool", `${SVG.highlight}<span>高亮</span>`);
      const highlightRequest = crypto.randomUUID();
      highlight.type = "button"; highlight.onclick = () => void createMark("highlight", snapshot.anchor, "", highlightRequest);
      toolbar.append(note,
        ...(matching.length ? matching.map(a => cancelHighlightButton(a, matching.length > 1)) : [highlight]),
        el("span", "annot-tool-sep"));
      for (const [intent, label] of PRESETS) {
        const b = el("button", "annot-tool", `${intent === "explain" ? SVG.spark : ""}<span>${label}</span>`);
        b.type = "button";
        b.dataset.intent = intent;
        b.onclick = () => { const anchor = snapshot.anchor; hideToolbar(); document.getSelection()?.removeAllRanges(); void ask({ anchor, question: ANNOTATION_INTENTS[intent], intent }); };
        toolbar.append(b);
      }
      const own = el("button", "annot-tool", "<span>自己提问</span>");
      own.type = "button";
      own.dataset.intent = "custom";
      own.onclick = () => openComposer();
      toolbar.append(own);
      const share = el("button", "annot-tool is-icon", SVG.share);
      share.type = "button";
      share.title = "发给 AI 客户端";
      share.setAttribute("aria-label", "把选区发给已连接的 AI 客户端");
      share.onclick = () => void shareSelection();
      toolbar.append(el("span", "annot-tool-sep"), share);
    }
    toolbar.addEventListener("pointerdown", (e) => { if (!e.target.closest("textarea")) e.preventDefault(); });
    document.body.append(toolbar);
    positionToolbar();
    requestAnimationFrame(() => toolbar?.classList.add("is-shown"));
  }
  // The pill grows into the composer from where it stands.
  function morphToolbar(change) {
    const node = toolbar;
    const from = node.getBoundingClientRect(), fromTransform = node.style.transform;
    change();
    if (reduced.matches || toolbar !== node) return;
    const to = node.getBoundingClientRect();
    node.animate([
      { transform: fromTransform, width: from.width + "px", height: from.height + "px", boxSizing: "border-box", overflow: "hidden" },
      { transform: node.style.transform, width: to.width + "px", height: to.height + "px", boxSizing: "border-box", overflow: "hidden" },
    ], { duration: 300, easing: "cubic-bezier(.22,1,.36,1)" });
    for (const child of node.children) child.animate(
      [{ opacity: 0, translate: "0 4px" }, { opacity: 1, translate: "0 0" }],
      { duration: 220, delay: 60, easing: "ease-out", fill: "backwards" },
    );
  }
  function openComposer(kind = "annotation") {
    if (!toolbar) return;
    morphToolbar(() => buildComposer(kind));
  }
  function buildComposer(kind = "annotation") {
    const anchor = snapshot.anchor;
    toolbar.dataset.composing = "true";
    toolbar.classList.add("is-composing");
    toolbar.classList.toggle("is-note-composing", kind === "note");
    toolbar.replaceChildren();
    // Focus leaves the text; keep the chosen words visibly marked.
    if (snapshot.range) {
      if (highlights) CSS.highlights.set("sn-annot-draft", new Highlight(snapshot.range));
      paintDraftMath(snapshot.range);
    }
    const quote = el("p", "annot-toolbar-quote");
    fillQuote(quote, anchor, snapshot.range, snapshot.range?.toString() || snapshot.quote);
    const form = el("form", "annot-composer is-floating");
    const input = el("textarea", "annot-input");
    input.rows = kind === "note" ? 4 : 1;
    input.placeholder = kind === "note" ? "写下你的笔记…" : "关于这句话，你想问什么？";
    input.setAttribute("aria-label", kind === "note" ? "笔记内容" : "向 AI 提问");
    input.maxLength = kind === "note" ? 20000 : 2000;
    const send = el("button", "annot-send", SVG.send);
    send.type = "submit";
    send.setAttribute("aria-label", kind === "note" ? "保存笔记" : "发送");
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.stopPropagation(); hideToolbar(); return; }
      const submit = kind === "note" ? e.ctrlKey || e.metaKey : !e.shiftKey;
      if (e.key === "Enter" && submit && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); form.requestSubmit(); }
    });
    input.addEventListener("input", () => {
      input.style.height = "auto";
      input.style.height = Math.min(140, input.scrollHeight) + "px";
      positionToolbar();
    });
    const requestId = crypto.randomUUID();
    const draft = { images: [], files: [] };
    form.onsubmit = async (e) => { e.preventDefault(); const q = input.value.trim() || (draft.files.length ? "请解释附件内容" : draft.images.length ? "请解释图片内容" : ""); if (!q || send.disabled) return;
      if (kind === "note") { send.disabled = true; await createMark("note", anchor, q, requestId); send.disabled = false; }
      else { hideToolbar(); document.getSelection()?.removeAllRanges(); void ask({ anchor, question: q, intent: "custom", images: draft.images, files: draft.files }); }
    };
    form.append(input, send);
    if (kind !== "note") attachmentControls(form, input, send, draft, false, positionToolbar);
    toolbar.append(quote, form);
    positionToolbar();
    input.focus({ preventScroll: true });
  }
  async function createMark(kind, anchor, bodyMarkdown = "", requestId = crypto.randomUUID()) {
    if (!state.meta || !sync.user || state.list.some((a) => a.requestId === requestId)) return;
    const a = { id: requestId, requestId, noteId: state.meta.id, kind, anchor, bodyMarkdown,
      summary: bodyMarkdown.split("\n")[0].slice(0, 200), status: "completed", anchorState: "anchored",
      local: true, revision: 0, createdAt: Date.now() };
    state.list.push(a);
    markOutbox.put(sync.user.id, a);
    hideToolbar(); document.getSelection()?.removeAllRanges();
    if (kind === "note") setOpenCard(a.id);
    render();
    void syncMark(a);
  }
  async function syncMark(a) {
    if (markRequests.has(a.requestId) || markOutbox.isDiscarded(sync.user.id, a.requestId)) return;
    markRequests.add(a.requestId);
    const account = sync.user.id;
    const active = () => state.user === account && state.meta?.id === a.noteId && state.list.includes(a);
    delete a.syncError;
    markOutbox.put(account, a);
    render();
    try {
      const data = await api("/sharingnotes/api/annotations", { method: "POST", signal: AbortSignal.timeout(15000), body: JSON.stringify({
        userId: sync.user.id, action: "create", kind: a.kind, anchor: a.anchor,
        noteId: a.noteId, bodyMarkdown: a.bodyMarkdown, requestId: a.requestId,
      }) });
      if (markOutbox.isDiscarded(account, a.requestId)) {
        void removeDiscardedMark(data.annotation, account);
        return;
      }
      markOutbox.remove(account, a.requestId);
      const oldId = a.id, wasOpen = state.openCards.has(oldId);
      // A concurrent refresh may already have read the saved copy.
      if (active()) {
        state.list = state.list.filter((item) => item === a || item.id !== data.annotation.id);
        setOpenCard(oldId, false);
      }
      Object.assign(a, data.annotation, { local: false });
      if (active()) {
        if (wasOpen) setOpenCard(a.id);
        details.set(a.id, data.annotation);
        toast(a.kind === "note" ? "笔记已同步" : "高亮已同步");
      }
    } catch (error) {
      // A list refresh can confirm the write even if its response was lost.
      if (a.local && !markOutbox.isDiscarded(account, a.requestId)) {
        a.syncError = error.message;
        markOutbox.put(account, a);
      }
    } finally {
      markRequests.delete(a.requestId);
      if (active()) render();
    }
  }
  async function removeDiscardedMark(a, account) {
    const key = account + ":" + a.id;
    if (discardedDeletes.has(key)) return;
    discardedDeletes.add(key);
    try {
      await api("/sharingnotes/api/annotations", { method: "POST", signal: AbortSignal.timeout(15000),
        body: JSON.stringify({ userId: account, action: "discard", id: a.id, requestId: a.requestId }) });
    } catch (error) {
      if (error.status === 409 && error.code === "conflict") {
        markOutbox.preserveSaved(account, a.requestId);
        if (state.user === account && state.meta?.id === a.noteId) {
          toast("云端内容已有更新，已保留");
          void refresh({ force: true });
        }
        return;
      }
      // Retain the discard identity on failure; the next read-back retries.
      if (error.status !== 404 && error.code !== "account_changed") console.warn("annotations", error.message);
    } finally { discardedDeletes.delete(key); }
  }
  function discardLocalMark(a) {
    markOutbox.discard(state.user, a);
    state.list = state.list.filter(item => item !== a);
    setOpenCard(a.id, false);
    render();
    void refresh({ force: true });
  }
  function renderMarkNotice() {
    markNotice?.remove(); markNotice = null;
    const local = state.list.filter((a) => a.local && (a.kind === "note" || a.kind === "highlight"));
    if (!local.length) return;
    markNotice = el("div", "annot-sync-notice");
    markNotice.setAttribute("role", "status");
    for (const a of local) {
      const row = el("div", "annot-sync-row");
      row.append(el("span", "", a.syncError ? `${markLabel(a)}未同步：${esc(a.syncError)}` : `${markLabel(a)}正在后台同步…`));
      if (a.syncError) {
        const retry = el("button", "annot-pill", "重试同步"); retry.type = "button";
        retry.onclick = () => void syncMark(a);
        const discard = el("button", "annot-pill", "放弃草稿"); discard.type = "button";
        discard.onclick = () => discardLocalMark(a);
        row.append(retry, discard);
      }
      markNotice.append(row);
    }
    shell.append(markNotice);
  }
  async function shareSelection() {
    const anchor = snapshot?.anchor;
    if (!anchor || !state.meta) return;
    try {
      const data = await post({ action: "share-context", tabId, label: deviceLabel(), noteId: state.meta.id, anchor });
      if (!toolbar) return;
      toolbar.classList.add("is-shared");
      toolbar.replaceChildren(el("div", "annot-shared", `<span class="annot-shared-mark">${SVG.check}</span><span class="annot-shared-text"><strong>已发给 AI</strong><span>在 AI 客户端里说“解释我选中的这段”</span></span><span class="annot-code" aria-label="共享码">${esc(data.code)}</span>`));
      positionToolbar();
      setTimeout(() => { if (toolbar?.classList.contains("is-shared")) hideToolbar(); }, 9000);
    } catch (error) { toast(error.message); }
  }

  // -------------------------------------------------------------- whole blocks
  // Images cannot be text-selected: hovering one offers courseware jump + ask toolbar.
  let imageActions = null;
  root.addEventListener("pointerover", (e) => {
    const img = e.target.closest?.("img.note-image");
    if (practice || !img || !state.meta || matchMedia("(pointer: coarse)").matches) return;
    const target = img.closest("[data-block-id]");
    if (!target) return;
    imageActions?.remove();
    imageActions = el("div", "annot-image-actions");
    imageActions.dataset.annotUi = "";
    const box = img.getBoundingClientRect(), base = target.getBoundingClientRect();
    imageActions.style.cssText = `top:${box.top - base.top + 10}px;left:${box.right - base.left - 10}px`;
    const courseware = getImageCourseware?.(img, target);
    if (courseware?.href) {
      const jump = el("a", "annot-image-ask annot-image-courseware", `${SVG.courseware}<span>${esc(courseware.label || "对应课件")}</span>`);
      jump.href = courseware.href;
      jump.target = "_blank";
      jump.rel = "noopener noreferrer";
      jump.title = courseware.title || courseware.label || "在新页面打开对应课件";
      jump.dataset.annotUi = "";
      jump.onclick = (event) => event.stopPropagation();
      imageActions.append(jump);
    }
    const ask = el("button", "annot-image-ask", `${ICON("ai")}<span>问这幅图</span>`);
    ask.type = "button";
    ask.dataset.annotUi = "";
    ask.onclick = (event) => {
      event.stopPropagation();
      const block = state.byId.get(target.dataset.blockId);
      const sha = (/([a-f0-9]{64})\.png/.exec(img.getAttribute("src") || "") || [])[1];
      const src = (block?.images || []).find((s) => sha && s.includes(sha)) || block?.images?.[0];
      if (!block || !src) return;
      snapshot = { anchor: makeAnchor(state.model, block, 0, block.text.length, { kind: "image", target: src }), image: img };
      showToolbar();
    };
    imageActions.append(ask);
    target.style.position ||= "relative";
    target.append(imageActions);
  });
  root.addEventListener("pointerleave", () => { setTimeout(() => { if (imageActions && !imageActions.matches(":hover")) { imageActions.remove(); imageActions = null; } }, 400); });

  // Prefer opening an annotation when it shares a range with a highlight.
  function hitAt(x, y, target) {
    if (target?.closest?.("[data-annot-ui],a,button,img")) return null;
    const marks = [...expandable(), ...anchored().filter(a => a.kind === "highlight")];
    const caret = document.caretPositionFromPoint?.(x, y) || document.caretRangeFromPoint?.(x, y);
    if (caret) {
      const node = caret.offsetNode || caret.startContainer, offset = caret.offset ?? caret.startOffset;
      const hit = marks.find((a) => {
        if (!a._range || !a._range.isPointInRange(node, offset)) return false;
        // The caret snaps to the nearest character: make sure the pointer is
        // really over the highlighted text, not beside the line.
        return [...a._range.getClientRects()].some((r) => x >= r.left - 1 && x <= r.right + 1 && y >= r.top - 1 && y <= r.bottom + 1);
      });
      if (hit) return hit;
    }
    const block = target?.closest?.("[data-annot-target]");
    return (block && marks.find((a) => a.anchor.blockId === block.dataset.blockId && a.anchor.kind !== "text")) || null;
  }
  root.addEventListener("click", (e) => {
    if (!document.getSelection()?.isCollapsed) return;
    const hit = hitAt(e.clientX, e.clientY, e.target);
    if (hit?.kind === "highlight" && !state.relocating) {
      snapshot = { range: hit._range, image: blockEl(hit.anchor.blockId) };
      showToolbar([hit], true);
    } else if (hit && !state.openCards.has(hit.id)) void expand(hit.id);
    else if (hit) bringPopoverForward(hit.id);
  });
  // A pointer cursor and a deeper tint over asked text: it reads as clickable.
  let hoverFrame = 0;
  root.addEventListener("pointermove", (e) => {
    if (state.mode !== "margin" || e.buttons || e.pointerType === "touch" || !state.list.length) return;
    cancelAnimationFrame(hoverFrame);
    hoverFrame = requestAnimationFrame(() => {
      const hit = hitAt(e.clientX, e.clientY, e.target);
      root.classList.toggle("annot-hit", !!hit);
      const id = hit?.id || "";
      if (id !== (state.hover || "")) {
        state.hover = id;
        paintHighlights(true);
        for (const m of root.parentElement.querySelectorAll(".annot-mark[data-id]")) m.classList.toggle("is-hover", m.dataset.id === id);
      }
    });
  });
  root.addEventListener("pointerleave", () => {
    cancelAnimationFrame(hoverFrame);
    root.classList.remove("annot-hit");
    if (state.hover) { state.hover = ""; paintHighlights(true); for (const m of root.parentElement.querySelectorAll(".annot-mark.is-hover")) m.classList.remove("is-hover"); }
  });
  addEventListener("pagehide", flushDeletes);
  document.addEventListener("visibilitychange", () => { if (document.hidden) flushDeletes(); });

  // -------------------------------------------------------------- relocation & sheet
  async function rebind(a, anchor) {
    try {
      await post({ action: "rebind", id: a.id, revision: a.revision, anchor });
      state.relocating = null;
      banner?.remove(); banner = null;
      hideToolbar();
      document.getSelection()?.removeAllRanges();
      toast("已重新定位");
      await refresh({ force: true });
      void expand(a.id);
    } catch (error) { toast(error.message); }
  }
  function startRelocate(a) {
    sheet?.close();
    state.relocating = a;
    banner?.remove();
    banner = el("div", "annot-banner", `${SVG.pin}<span>在正文中选中新的位置</span>`);
    const cancel = el("button", "annot-text-button", "取消");
    cancel.type = "button";
    cancel.onclick = () => { state.relocating = null; banner.remove(); banner = null; hideToolbar(); };
    banner.append(cancel);
    document.body.append(banner);
  }
  function ensureSheet() {
    if (sheet) return sheet;
    sheet = el("dialog", "annot-sheet");
    sheet.setAttribute("aria-labelledby", "annot-sheet-title");
    sheet.innerHTML = `<header class="annot-sheet-head"><h2 id="annot-sheet-title">批注</h2><div class="annot-segment" role="tablist"><button type="button" role="tab" data-view="note">本篇</button><button type="button" role="tab" data-view="open">待解决</button></div><button type="button" class="annot-icon-button annot-close" aria-label="关闭">${ICON("close")}</button></header><div class="annot-sheet-body"></div>`;
    sheet.querySelector(".annot-close").onclick = () => sheet.close();
    for (const b of sheet.querySelectorAll("[data-view]")) b.onclick = () => void showSheet(b.dataset.view);
    sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); });
    document.body.append(sheet);
    return sheet;
  }
  function openSheet(view = "note") { ensureSheet().showModal(); void showSheet(view); }
  function sheetItem(a, { showNote = false, onOpen, label = "" }) {
    const item = el("article", "annot-item" + (a.anchorState === "orphaned" ? " is-orphan" : "") + (a.resolved ? " is-resolved" : ""));
    item.innerHTML = `${showNote ? `<p class="annot-item-note">${esc(a.course ? a.course + " · " : "")}${esc(a.noteTitle)}</p>` : ""}<blockquote class="annot-quote">${esc(a.anchor?.kind === "image" ? "配图" : plainQuote(a.anchor?.quote || ""))}</blockquote><p class="annot-item-q">${esc(a.question || "")}</p>${a.summary ? `<p class="annot-item-a">${esc(a.summary)}</p>` : ""}`;
    const row = el("div", "annot-item-actions");
    if (a.anchorState === "orphaned" && !showNote) {
      const reloc = el("button", "annot-pill is-strong", `${SVG.pin}<span>重新定位</span>`);
      reloc.type = "button";
      reloc.onclick = () => startRelocate(a);
      if (a.kind === "note" || a.kind === "highlight") {
        const content = el("div", "annot-item-thread");
        const redraw = () => { if (sheet?.open && sheet.querySelector('[data-view="note"][aria-selected="true"]')) void showSheet("note"); };
        item.append(content);
        row.append(reloc, markContent(a, content, redraw));
        item.append(row);
        return item;
      }
      const view = el("button", "annot-pill", "查看问答");
      view.type = "button";
      view.onclick = async () => {
        const d = details.get(a.id) || (await loadDetail(a.id).catch(() => null));
        if (!d) return;
        const box = el("div", "annot-item-thread");
        for (const t of d.turns) box.append(turnView(a, t));
        view.replaceWith(box);
      };
      row.append(reloc, view);
    } else {
      const open = el("button", "annot-pill", `<span>${label || (showNote ? "打开" : "定位")}</span>${ICON("arrow-right")}`);
      open.type = "button";
      open.onclick = onOpen;
      row.append(open);
      if (a.kind === "highlight" && !a.local) {
        const remove = el("button", "annot-pill", "删除高亮");
        remove.type = "button";
        remove.onclick = () => { sheet.close(); removeWithUndo(a); };
        row.append(remove);
      }
    }
    item.append(row);
    return item;
  }
  async function showSheet(view) {
    const body = ensureSheet().querySelector(".annot-sheet-body");
    for (const b of sheet.querySelectorAll("[data-view]")) b.setAttribute("aria-selected", String(b.dataset.view === view));
    body.replaceChildren();
    if (view === "note") {
      if (!state.meta) { body.append(el("p", "annot-empty", "打开一篇笔记后，这里会列出本篇的批注。")); return; }
      const lost = orphaned(), here = anchored().sort((x, y) => (state.byId.get(x.anchor.blockId)?.index ?? 0) - (state.byId.get(y.anchor.blockId)?.index ?? 0));
      if (lost.length) {
        const sec = el("section", "annot-section is-warn");
        sec.append(el("h3", "", `待重新定位<span>${lost.length}</span>`), el("p", "annot-section-note", "课程笔记更新后，这些原句已改动或出现多处。个人笔记、高亮和问答仍然保留，可以查看、编辑或选择新位置。"));
        for (const a of lost) sec.append(sheetItem(a, {}));
        body.append(sec);
      }
      const sec = el("section", "annot-section");
      sec.append(el("h3", "", `本篇批注<span>${here.length}</span>`));
      if (!here.length) sec.append(el("p", "annot-empty", "选中正文里的一句话，就能在原处提问。"));
      for (const a of here) sec.append(sheetItem(a, { onOpen: () => { sheet.close(); void expand(a.id, { scroll: true }); } }));
      body.append(sec);
      return;
    }
    body.append(el("p", "annot-loading", loadingMarkup));
    try {
      const data = await api("/sharingnotes/api/annotations?status=open");
      body.replaceChildren();
      if (!data.annotations.length) { body.append(el("p", "annot-empty", "没有待解决的问题。")); return; }
      const byNote = new Map();
      for (const a of data.annotations) { if (!byNote.has(a.noteId)) byNote.set(a.noteId, []); byNote.get(a.noteId).push(a); }
      const intro = el("p", "annot-summary-line", `<strong>${data.annotations.length}</strong> 个问题还没弄懂，分布在 <strong>${byNote.size}</strong> 篇笔记`);
      body.append(intro);
      for (const [noteId, list] of byNote) {
        const sec = el("section", "annot-section");
        const first = list[0];
        sec.append(el("h3", "annot-note-head", `<span class="annot-note-course">${esc(first.course)}</span>${esc(first.noteTitle)}<span>${list.length}</span>`));
        for (const a of list) sec.append(sheetItem(a, { label: noteId === state.meta?.id ? "定位" : "打开", onOpen: () => { sheet.close(); void openElsewhere(noteId, a.id); } }));
        body.append(sec);
      }
    } catch (error) { body.replaceChildren(el("p", "annot-empty", esc(error.message))); }
  }

  // -------------------------------------------------------------- lifecycle
  document.addEventListener("selectionchange", onSelection);
  document.addEventListener("pointerdown", (e) => {
    // A mouse drag shows the toolbar once, on release. Touch selection keeps
    // the debounce: its handles do not report a pointer release.
    if (e.pointerType !== "touch" && e.button === 0 && root.contains(e.target) && !e.target.closest("[data-annot-ui]")) selectingWithPointer = true;
    if (!toolbar || toolbar.contains(e.target)) return;
    if (toolbar.dataset.composing || toolbar.hasAttribute("data-highlight-click")) hideToolbar();
    else {
      const previous = toolbar;
      setTimeout(() => { if (toolbar === previous && !currentSelection()) hideToolbar(); }, 0);
    }
  });
  function releaseSelection() {
    if (!selectingWithPointer) return;
    selectingWithPointer = false;
    if (state.meta && !practice?.isDragging()) paintDraftMath(currentSelection()?.range);
    onSelection();
  }
  document.addEventListener("pointerup", releaseSelection);
  document.addEventListener("pointercancel", releaseSelection);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && toolbar) hideToolbar(); });
  addEventListener("scroll", scheduleLayout, { passive: true });
  addEventListener("scroll", scheduleToolbar, { passive: true, capture: true });
  viewport?.addEventListener("resize", scheduleLayout);
  viewport?.addEventListener("scroll", scheduleLayout, { passive: true });
  addEventListener("resize", () => { if (!state.meta) return; positionToolbar(); const mode = decideMode(); if (mode !== state.mode) render(); else scheduleLayout(); });
  new ResizeObserver(() => scheduleLayout()).observe(root);
  if (header) new ResizeObserver(scheduleLayout).observe(header);
  new MutationObserver(scheduleLayout).observe(page, {
    attributes: true, attributeFilter: ["data-left-collapsed", "data-reading-fullscreen"],
  });
  for (const type of ["transitionrun", "transitionend", "transitioncancel"]) {
    column?.addEventListener(type, (event) => {
      if (event.target === column && event.propertyName === "translate") scheduleLayout();
    });
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    schedulePendingCheck();
    // Returning from another tab is itself an invalidation signal. A recent
    // read must not suppress this update with no later refresh scheduled.
    void refresh({ force: true });
  });
  window.addEventListener("online", () => void refresh({ force: true }));
  window.addEventListener("account-sync", () => {
    const id = sync.user?.id || "";
    if (id !== state.user) { retryImages.clear(); retryFiles.clear(); }
    if (state.user && id !== state.user) { const meta = state.meta, doc = state.doc, model = state.model; detach(); if (id && meta) attach(meta, doc, model); }
    state.user = id;
  });
  window.addEventListener("annotation-open", (e) => void openElsewhere(e.detail.noteId, e.detail.annotationId));

  function attach(meta, doc, model, { openId = "", restoreScroll = false } = {}) {
    detach();
    state.meta = meta; state.doc = doc; state.model = model;
    state.byId = new Map((model?.blocks || []).map((b) => [b.id, b]));
    state.user = sync.user?.id || state.user;
    state.pendingOpen = openId || state.pendingOpenNext || "";
    state.pendingOpenNext = "";
    restoreInlineScroll = restoreScroll && !state.pendingOpen;
    const epoch = state.epoch;
    void accountReady().then(() => {
      if (epoch !== state.epoch) return;
      state.user = sync.user?.id || "";
      restoreOpenCard();
      state.list.push(...markOutbox.items(state.user, meta.id));
      render();
      return refresh({ force: true });
    });
  }
  function detach() {
    if (state.meta) {
      rememberCardScroll();
      const key = openCardKey();
      if (key && state.mode === "inline") {
        inlineScroll.delete(key);
        for (const card of cards()) {
          const body = card.querySelector(".annot-card-body");
          const { top, bottom } = body.getBoundingClientRect();
          if (top < innerHeight / 2 && bottom > innerHeight / 2 && body.querySelector(".annot-turn")) {
            inlineScroll.set(key, { id: card.dataset.id, top });
            break;
          }
        }
      }
    }
    restoreInlineScroll = false;
    state.epoch++;
    imageActions?.remove(); imageActions = null;
    markNotice?.remove(); markNotice = null;
    cancelAnimationFrame(selectionPaintFrame); selectionPaintFrame = 0;
    clearTimeout(selectionTimer); selectionTimer = 0;
    selectingWithPointer = false;
    cancelAnimationFrame(layoutFrame); layoutFrame = 0;
    clearTimeout(pendingTimer); pendingTimer = 0;
    for (const request of requests.values()) request.abort();
    hideToolbar({ instant: true });
    clearUI();
    banner?.remove(); banner = null;
    state.meta = null; state.doc = null; state.list = []; state.related = []; state.openCards.clear(); state.scrollEnd.clear(); state.groupOpen = ""; state.relocating = null;
    state.wideCard = "";
    state.hover = "";
    details.clear();
    noteDrafts.clear();
    attachmentDrafts.clear();
    tools?.update(0, 0);
  }
  function endPractice() {
    if (!practice) return;
    practice = null;
    selectingWithPointer = false;
    for (const a of state.list) {
      if (a.practice || !a.turns?.some((t) => t.practice)) continue;
      a.turns = a.turns.filter((t) => !t.practice);
      if (a.statusBeforePractice) a.status = a.statusBeforePractice;
      delete a.statusBeforePractice;
    }
    const samples = state.list.filter((a) => a.practice);
    for (const a of samples) { state.openCards.delete(a.id); state.scrollEnd.delete(a.id); }
    state.list = state.list.filter((a) => !a.practice);
    clearTimeout(selectionTimer);
    hideToolbar();
    render();
  }
  return { beginPractice(callbacks) { practice = callbacks; }, selectPracticeRange, endPractice, attach, detach, refresh, openSheet, relayout: () => { if (state.meta) render(); } };
}
