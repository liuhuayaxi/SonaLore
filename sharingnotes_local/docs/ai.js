import { accountSync, accountReady } from "./account-sync.js?v=guest-1";
import { loadingIndicator } from "./loading.js?v=qa-1";
import { renderMarkdownInto, renderQuoteParts, answerImageAssets } from "./render.js?v=quote-math-3";
import { normalizeAnswerMarkdown } from "./answer-markdown.js?v=7";
import { aiLiveUpdate, createAILiveView, interruptionMessage, requestAI } from "./ai-stream.js?v=ai-reader-16";
import { answerAction, copyAnswer } from "./ai-answer-actions.js?v=2";
import { downloadAnswerImage } from "./ai-answer-image.js?v=2";
import { AI_SELECTION_LIMIT, aiContinuationAttachmentMessage, aiQuestionUsedAttachments, citedReferences } from "./ai-protocol.js?v=ai-reader-17";
import { decorateCitations } from "./ai-citations.js?v=ai-reader-18";
import { selectedNoteImages, prepareImage, prepareNoteImage, retryImageDraft, retryImageQuestion, reattachImageMessage, saveTurnImages, hydrateTurnImages, turnDisplayImages, displayImageQuestion, renderTurnImages } from "./ai-images.js?v=ai-images-2";
import { aiAttachmentAccept, aiAttachmentLimitCode, aiAttachmentLimitMessage, aiFileChip, aiSiteFileBudget, fileCountText, isImageFile, prepareAIFile, reattachFileMessage, retryFileQuestion, validateAIFileBudget } from "./ai-files.js?v=ai-reader-4";
import { selectionQuoteParts } from "./note-anchors.js?v=quote-math-1";
import { fillTitle } from "./ai-title.js?v=ai-page-4";
export {
  extractAIText,
  buildAIPrompt,
  AI_SYSTEM_PROMPT,
} from "./ai-protocol.js?v=qa-ai-4";
export const defaultAISettings = {
  type: "chat-completions",
  baseUrl: "https://api.openai.com/v1",
  apiKey: "",
  model: "gpt-4o-mini",
};
export function normalizeAISettings(value = {}) {
  let baseUrl = defaultAISettings.baseUrl;
  try {
    const url = new URL(value.baseUrl);
    if (url.protocol === "https:") baseUrl = url.href.replace(/\/+$/, "");
  } catch {}
  return {
    vision: value.vision === true,
    type: value.type === "responses" ? "responses" : "chat-completions",
    baseUrl,
    apiKey: typeof value.apiKey === "string" ? value.apiKey.trim() : "",
    model:
      typeof value.model === "string" && value.model.trim()
        ? value.model.trim()
        : defaultAISettings.model,
  };
}
export function isSubmitKey(event, composing = false) {
  return (
    event.key === "Enter" &&
    !event.shiftKey &&
    !event.isComposing &&
    !composing &&
    event.keyCode !== 229
  );
}
export async function askAI(
  _settings,
  question,
  context,
  fetcher = fetch,
  { signal, history = [], userId, threadId, turnId, images = [], files, onUpdate, scope, continueFrom } = {},
) {
  let streamed;
  const data = await requestAI({ userId, question, context, history, threadId, turnId, images, files, continueFrom, ...(scope ? { scope } : {}) }, {
    signal, fetcher, onUpdate: onUpdate && (event => {
      if (event.type === "references") streamed = event;
      onUpdate(event);
    }),
  });
  if (onUpdate && data.references) {
    const byId = new Map(streamed?.references.map(ref => [ref.id, ref]));
    const references = data.references.map(ref => {
      const previous = byId.get(ref.id);
      if (!previous?.passages?.length) return ref;
      const passages = new Map(previous.passages.map(passage => [passage.blockId, passage]));
      for (const passage of ref.passages || []) passages.set(passage.blockId, passage);
      return { ...ref, passages: [...passages.values()] };
    });
    const completed = new Set(references.map(ref => ref.id));
    for (const ref of citedReferences(streamed?.references, data.text)) {
      if (!completed.has(ref.id) && ref.passages?.length) references.push(ref);
    }
    onUpdate({ type: "references", references, retrievedReferenceCount: data.retrievedReferenceCount ?? streamed?.retrievedReferenceCount, note: data.note ?? streamed?.note });
  }
  return data.text;
}
export function initAI({
  getContext,
  getSummary = () => ({}),
  openNote = async () => false,
  hasNote = () => false,
  setLayoutOpen = () => {},
  openPage = () => {},
  closePage = () => {},
} = {}) {
  const $ = (id) => document.getElementById(id),
    drawer = $("ai-drawer"),
    messages = $("ai-messages"),
    sync = accountSync();
  const scrollByThread = new Map();
  const conversationsByNote = new Map();
  const retryImages = new Map();
  const retryFiles = new Map();
  let renderedThread = null;
  const rememberScroll = () => {
    if (!practice && renderedThread && drawer.open && messages.clientHeight)
      scrollByThread.set(renderedThread, messages.scrollTop);
  };
  const atBottom = () => messages.clientHeight > 0 &&
    messages.scrollHeight - messages.scrollTop - messages.clientHeight < 48;
  messages.addEventListener("scroll", rememberScroll, { passive: true });
  const mobile = matchMedia("(max-width:760px)");
  let returnHome = false;
  let practice = null;
  let busy = false,
    controller = null,
    composing = false,
    shown = false,
    draftQuote = null,
    noteId = "",
    busyNoteId = null,
    generation = 0,
    renderVersion = 0,
    view = "chat",
    selected = null,
    turns = [],
    older = null,
    pollTimer = 0,
    openingNote = false,
    page = false,
    listCursor = null,
    historyStatus = "",
    boundAccount = sync.user?.id || "";
  let quota = null, quotaRequest = null, quotaFailed = false,
    boundConfigured = sync.credentials?.ai.configured;
  const formatUnits = new Intl.NumberFormat("zh-CN");
  let uploads = [], attachments = [], imageBusy = false, pendingImageQuote = null;
  const supportsImages = () => sync.credentials?.ai.configured ? sync.credentials.ai.vision === true : quota?.vision === true;
  const imageUnavailable = () => !sync.credentials ? "AI 设置正在读取，请稍后再试"
    : sync.credentials.ai.configured ? "当前个人模型未开启图片支持。请在 AI 设置中启用支持视觉的模型，或发送纯文字。"
    : !quota ? "请先刷新 AI 额度，再试着添加图片。"
    : "站点 AI 暂无支持图片的模型，可以继续发送纯文字。";
  const showImageUnavailable = () => { $("ai-image-status").textContent = imageUnavailable(); };
  function renderImages() {
    const box = $("ai-images");
    box.replaceChildren();
    const noteImages = draftQuote?.images || [];
    [...noteImages, ...uploads].slice(0, 4).forEach((src, index) => {
      const wrap = document.createElement("span"), img = document.createElement("img"), remove = document.createElement("button");
      img.src = src; img.alt = "待发送图片 " + (index + 1);
      remove.type = "button"; remove.textContent = "×"; remove.disabled = busy || imageBusy;
      remove.className = "ai-remove-thumb";
      remove.setAttribute("aria-label", "移除图片 " + (index + 1));
      remove.onclick = () => { if (index < noteImages.length) draftQuote.images.splice(index, 1); else uploads.splice(index - noteImages.length, 1); renderImages(); };
      wrap.append(img, remove); box.append(wrap);
    });
    attachments.forEach((file, index) => box.append(aiFileChip(file, () => {
      attachments.splice(index, 1);
      renderImages();
    }, busy || imageBusy)));
    box.hidden = !box.children.length;
  }
  async function attach(files) {
    if (!files.length || busy || imageBusy || practice) return;
    imageBusy = true; refreshContext();
    $("ai-image-status").textContent = "";
    const account = sync.user?.id, note = noteId;
    try {
      for (const file of files) {
        const image = isImageFile(file);
        if (image && !supportsImages()) { showImageUnavailable(); continue; }
        if (image && (draftQuote?.images?.length || 0) + uploads.length >= 4) throw Error("每个问题最多添加 4 张图片");
        if (!image && !sync.credentials?.ai.configured && !quota) await refreshQuota();
        const imageCount = (draftQuote?.images?.length || 0) + uploads.length + Number(image);
        const budget = quota?.mode === "site" && Number.isFinite(quota.attachmentBudget)
          ? aiSiteFileBudget(quota.attachmentBudget, imageCount) : Infinity;
        if (image) validateAIFileBudget(attachments, budget);
        const prepared = image ? await prepareImage(file) : await prepareAIFile(file, attachments, budget);
        if (sync.user?.id !== account || noteId !== note) return;
        (image ? uploads : attachments).push(prepared);
      }
    } catch (error) { $("ai-image-status").textContent = error.message; }
    finally { imageBusy = false; renderImages(); refreshContext(); }
  }
  $("ai-image-input").accept = aiAttachmentAccept;
  $("ai-attach").onclick = () => $("ai-image-input").click();
  $("ai-image-input").onchange = event => { void attach([...event.target.files]); event.target.value = ""; };
  $("ai-question").addEventListener("paste", event => {
    const files = [...(event.clipboardData?.files || [])];
    if (files.length) { event.preventDefault(); void attach(files); }
  });
  $("ai-question").addEventListener("dragover", event => { if (event.dataTransfer?.types.includes("Files")) event.preventDefault(); });
  $("ai-question").addEventListener("drop", event => {
    const files = [...(event.dataTransfer?.files || [])];
    if (files.length) { event.preventDefault(); void attach(files); }
  });
  // Without an open note (homepage) the chat covers every note: each question
  // is answered from the notes the server retrieves for it. A conversation is
  // not tied to the note it began on and can continue anywhere.
  const libraryChat = () => !getSummary().noteId;
  // Where a thread was started: on the homepage ("主页"), beside a note, or as a margin annotation.
  const threadSource = (thread) =>
    thread.kind === "annotation" ? "annotation" : thread.noteId ? "note" : "library";
  const SOURCE_LABEL = { library: "主页", note: "笔记旁", annotation: "批注" };
  function threadButton(thread) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ai-history-item";
    button.dataset.thread = thread.id;
    button.dataset.source = threadSource(thread);
    const title = document.createElement("strong"),
      meta = document.createElement("span"),
      badge = document.createElement("em");
    badge.className = "ai-source-badge";
    badge.textContent = SOURCE_LABEL[button.dataset.source];
    const annotation = thread.kind === "annotation";
    fillTitle(title, annotation ? thread.quote || thread.title : thread.title, annotation ? "批注 · " : "");
    const when = new Date(thread.updatedAt).toLocaleString("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
    meta.textContent = thread.noteId
      ? (thread.course ? thread.course + " · " : "") + thread.noteTitle + " · " + when
      : "全部笔记 · " + when;
    if (thread.kind === "annotation") {
      // Annotation threads live beside the text; open them there.
      button.classList.add("is-annotation");
      meta.textContent = "在原文旁继续 · " + meta.textContent;
    }
    button.append(badge, title, meta);
    button.onclick = () => thread.kind === "annotation" ? openAnnotation(thread) : void loadThread(thread.id, { fromHistory: true });
    if (annotation) return button;
    const row = document.createElement("div");
    row.className = "ai-history-card";
    const actions = document.createElement("div");
    actions.className = "ai-history-actions";
    const setShared = (shared) => {
      for (const card of drawer.querySelectorAll(".ai-history-card")) {
        if (card.firstElementChild.dataset.thread === thread.id)
          card.querySelector(".ai-history-copy").hidden = !shared;
      }
    };
    const copy = answerAction("link", "复制链接", async () => {
      const text = threadShare(thread.id).then(link => {
        setShared(Boolean(link));
        if (!link) throw Error("分享链接已失效");
        return link;
      });
      if (navigator.clipboard?.write && typeof ClipboardItem !== "undefined") {
        const item = new ClipboardItem({ "text/plain": text.then(link => new Blob([link], { type: "text/plain" })) });
        await Promise.all([text, navigator.clipboard.write([item])]);
      } else {
        const link = await text;
        await navigator.clipboard.writeText(link);
      }
    }, "已复制");
    copy.classList.add("ai-history-copy");
    copy.hidden = !thread.hasShare;
    actions.append(answerAction("share", "分享对话", () => shareThread(thread.id, setShared)), copy);
    row.append(button, actions);
    return row;
  }
  async function threadShare(threadId, method = "GET") {
    const result = await api("/sharingnotes/api/ai/share" + (method === "GET" ? "?thread=" + encodeURIComponent(threadId) : ""), {
      method, ...(method === "GET" ? {} : {
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ threadId }),
      }),
    });
    return result.link ? new URL(result.link, location.origin).href : "";
  }
  async function shareThread(threadId, setShared) {
    const dialog = document.createElement("dialog");
    dialog.className = "ai-share-dialog";
    const title = document.createElement("h2"), status = document.createElement("p");
    title.id = "ai-share-title";
    title.textContent = "分享对话";
    dialog.setAttribute("aria-labelledby", title.id);
    status.className = "ai-share-status";
    status.setAttribute("role", "status");
    status.textContent = "正在检查分享状态…";
    const detail = document.createElement("p");
    detail.textContent = "持有链接的人可以查看此对话已完成的问答和引用笔记。上传的附件仅你可见，课堂原文和课件需要登录。你随时可以取消分享。";
    const input = document.createElement("input");
    input.setAttribute("aria-label", "公开链接");
    input.readOnly = true;
    input.onclick = () => input.select();
    const field = document.createElement("div"), actions = document.createElement("div");
    field.className = "ai-share-link";
    actions.className = "ai-share-actions";
    const action = (label, style, callback) => {
      const control = document.createElement("button");
      control.type = "button";
      control.className = style;
      control.textContent = label;
      control.onclick = callback;
      return control;
    };
    const update = async method => {
      const controls = [create, revoke, copy, inlineCopy];
      controls.forEach(control => { control.disabled = true; });
      try {
        const link = await threadShare(threadId, method);
        setShared(Boolean(link));
        if (!dialog.open) return;
        status.textContent = method === "DELETE" ? "已取消分享，原链接已失效。" : "";
        input.value = link;
        field.hidden = !link;
        create.hidden = Boolean(link);
        copy.hidden = revoke.hidden = !link;
      } catch (error) { status.textContent = error.message; }
      finally { controls.forEach(control => { control.disabled = false; }); }
    };
    const copyLink = async () => {
      try { await navigator.clipboard.writeText(input.value); status.textContent = "已复制公开链接"; }
      catch { input.select(); status.textContent = "请手动复制链接"; }
    };
    const create = action("创建公开链接", "primary-button", () => update("POST")),
      revoke = action("取消分享", "quiet-button ai-share-revoke", () => update("DELETE")),
      copy = action("复制链接", "primary-button", copyLink),
      inlineCopy = answerAction("copy", "复制公开链接", copyLink, "复制公开链接"),
      closeShare = answerAction("close", "关闭", () => dialog.close());
    closeShare.classList.add("ai-share-close");
    closeShare.autofocus = true;
    field.hidden = create.hidden = revoke.hidden = copy.hidden = true;
    field.append(input, inlineCopy);
    actions.append(revoke, create, copy);
    dialog.append(title, closeShare, detail, field, status, actions);
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    document.body.append(dialog);
    dialog.showModal();
    await update("GET");
  }
  function openAnnotation({ noteId, annotationId }) {
    if (!hasNote(noteId)) {
      $("ai-status").textContent = "这条批注对应的笔记未发布或已下线。";
      return;
    }
    $("ai-status").textContent = "";
    close({ navigate: false });
    window.dispatchEvent(new CustomEvent("annotation-open", { detail: { noteId, annotationId } }));
  }
  const wide = matchMedia("(min-width: 761px)");
  const sidebarToggle = $("ai-sidebar-toggle"), sidebar = $("ai-sidebar");
  const readingSurface = drawer.querySelectorAll(".ai-messages, .ai-state-row, .ai-quota-row, .ai-composer");
  const sidebarKey = "sharingnotes.ai-sidebar-collapsed";
  let sidebarCollapsed = false;
  let mobileSidebarCollapsed = true;
  try {
    sidebarCollapsed = localStorage.getItem(sidebarKey) === "true";
    mobileSidebarCollapsed = localStorage.getItem(sidebarKey + ".mobile") !== "false";
  } catch {}
  let sidebarFilter = "all",
    sidebarCursor = null,
    sidebarLoad = 0;
  function markSidebar() {
    for (const node of $("ai-thread-list").querySelectorAll(".ai-history-item")) {
      const card = node.closest(".ai-history-card") || node;
      card.hidden = sidebarFilter !== "all" && node.dataset.source !== sidebarFilter;
      node.setAttribute("aria-current", String(node.dataset.thread === selected?.id));
    }
    for (const node of $("ai-sidebar").querySelectorAll("[data-source]:not(.ai-history-item)"))
      node.setAttribute("aria-pressed", String(node.dataset.source === sidebarFilter));
  }
  function syncHistoryPanel() {
    const expanded = page && !(wide.matches ? sidebarCollapsed : mobileSidebarCollapsed);
    sidebarToggle.hidden = !page;
    if (page && !expanded && sidebar.contains(document.activeElement))
      sidebarToggle.focus({ preventScroll: true });
    sidebar.hidden = !page;
    sidebar.inert = !expanded;
    drawer.dataset.historyOpen = String(expanded);
    sidebarToggle.setAttribute("aria-expanded", String(expanded));
    sidebarToggle.title = expanded ? "收起 AI 历史" : "展开 AI 历史";
    sidebarToggle.setAttribute("aria-label", sidebarToggle.title);
    for (const node of readingSurface) node.inert = expanded && !wide.matches;
    return expanded;
  }
  function setHistoryCollapsed(collapsed) {
    if (wide.matches) sidebarCollapsed = collapsed;
    else mobileSidebarCollapsed = collapsed;
    try { localStorage.setItem(wide.matches ? sidebarKey : sidebarKey + ".mobile", String(collapsed)); } catch {}
    void refreshSidebar();
  }
  function closeMobileHistory() {
    if (page && !wide.matches && !mobileSidebarCollapsed) setHistoryCollapsed(true);
  }
  async function refreshSidebar(append = false) {
    if (!syncHistoryPanel()) {
      sidebarLoad++;
      return;
    }
    if (practice) return;
    if (!sync.user) {
      // A page opened straight from its URL can render before the account.
      await accountReady();
      if (!sync.user || !shown || practice || sidebar.inert) return;
    }
    const own = ++sidebarLoad, list = $("ai-thread-list");
    try {
      const data = await api(
        "/sharingnotes/api/ai/history?shares=1" + (append && sidebarCursor ? "&cursor=" + encodeURIComponent(sidebarCursor) : ""),
      );
      if (own !== sidebarLoad) return;
      if (!append) list.replaceChildren();
      list.querySelector(".ai-history-more")?.remove();
      for (const thread of data.threads) list.append(threadButton(thread));
      sidebarCursor = data.cursor;
      if (data.cursor) {
        const more = document.createElement("button");
        more.type = "button";
        more.className = "quiet-button ai-history-more";
        more.textContent = "加载更多";
        more.onclick = () => void refreshSidebar(true);
        list.append(more);
      }
      if (!list.children.length) {
        const empty = document.createElement("p");
        empty.className = "ai-sidebar-empty";
        empty.textContent = "暂无对话";
        list.append(empty);
      }
      markSidebar();
    } catch {}
  }
  function paintCitations(node, turn) {
    const current = getSummary();
    return decorateCitations(node, {
      references: turn.meta?.references,
      retrievedReferenceCount: turn.meta?.retrievedReferenceCount,
      currentNote: { id: turn.meta?.note ?? current.noteId, title: current.title },
      knownNote: hasNote,
    });
  }
  function appendReferences(node, turn) {
    const inline = paintCitations(node, turn);
    const references = citedReferences(turn.meta?.references || [], turn.answer || "").filter(ref => !inline.has(ref.id));
    if (!references.length) return;
    const list = document.createElement("nav");
    list.className = "ai-references";
    list.setAttribute("aria-label", "参考笔记");
    const label = document.createElement("span");
    label.textContent = "参考笔记";
    list.append(label);
    for (const ref of references) {
      const link = document.createElement("a");
      link.href = "?note=" + encodeURIComponent(ref.id);
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = [ref.course, ref.title, ref.date].filter(Boolean).join(" · ");
      list.append(link);
    }
    node.append(list);
  }
  function setDraftQuote(quote = null) {
    if (!quote) pendingImageQuote = null;
    if (quote?.text === draftQuote?.text && JSON.stringify(quote?.images) === JSON.stringify(draftQuote?.images)) return;
    draftQuote = quote;
    $("ai-selection").hidden = !quote;
    renderQuoteParts($("ai-selection-text"), quote?.parts || []);
    renderImages();
  }
  function captureQuote() {
    const selection = document.getSelection();
    if (!getSummary().noteId || !selection?.rangeCount || selection.isCollapsed) return;
    const range = selection.getRangeAt(0);
    const body = $("note-body");
    if (!body.contains(range.commonAncestorContainer)) return;
    const element = (node) => node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    const from = element(range.startContainer)?.closest("[data-block-id]");
    const to = element(range.endContainer)?.closest("[data-block-id]");
    const ancestor = element(range.commonAncestorContainer);
    const blocks = from && from === to ? [from] : [
      ...(from && from.contains(ancestor) ? [from] : []),
      ...ancestor.querySelectorAll("[data-block-id]"),
    ];
    const parts = [];
    for (const block of blocks) {
      if (!range.intersectsNode(block)) continue;
      const excerpt = selectionQuoteParts(block, range);
      if (!excerpt.length) continue;
      if (parts.length) parts.push({ text: "\n" });
      parts.push(...excerpt);
    }
    if (!parts.length) parts.push({ text: selection.toString().trim() });
    const limited = [];
    let remaining = AI_SELECTION_LIMIT;
    for (const part of parts) {
      const chars = Array.from(part.text);
      if (part.math && chars.length + 2 > remaining) break;
      const text = chars.slice(0, remaining).join("");
      if (text) limited.push({ ...part, text });
      remaining -= (part.math ? 2 : 0) + Math.min(chars.length, remaining);
      if (remaining === 0) break;
    }
    const text = limited.map(part => part.math ? "$" + part.text + "$" : part.text).join("").trim();
    const selectedImages = selectedNoteImages(body, range);
    const images = supportsImages() ? selectedImages : [];
    if (uploads.length + images.length > 4) {
      uploads = uploads.slice(0, 4 - images.length);
      $("ai-image-status").textContent = "最多 4 张图片，已优先保留选区配图";
    }
    setDraftQuote(text || images.length ? { text, parts: limited, images } : null);
    if (!sync.credentials?.ai.configured && !quota && selectedImages.length)
      pendingImageQuote = { text, parts: limited, images: selectedImages };
  }
  document.addEventListener("selectionchange", () => {
    if (shown && view === "chat") captureQuote();
  });
  $("ai-clear-selection").onclick = () => {
    document.getSelection()?.removeAllRanges();
    setDraftQuote();
    $("ai-question").focus({ preventScroll: true });
  };
  function refreshQuota() {
    const account = sync.user?.id;
    if (quotaRequest) return quotaRequest;
    if (!account || !sync.credentials || sync.credentials.ai.configured) return;
    const pending = fetch("/sharingnotes/api/ai/quota", { signal: AbortSignal.timeout(15000) })
      .then(async (response) => {
        if (!response.ok) throw Error("quota");
        const data = await response.json();
        if (quotaRequest !== pending) return;
        quota = data;
        if (data.vision && pendingImageQuote) setDraftQuote(pendingImageQuote);
        quotaFailed = false;
      })
      .catch(() => {
        if (quotaRequest === pending) quotaFailed = true;
      })
      .finally(() => {
        if (quotaRequest !== pending) return;
        quotaRequest = null;
        refreshContext();
      });
    quotaRequest = pending;
    quotaFailed = false;
    refreshContext();
    return pending;
  }
  const fields = {
    type: $("ai-api-type"),
    baseUrl: $("ai-base-url"),
    apiKey: $("ai-api-key"),
    model: $("ai-model"),
    vision: $("ai-vision"),
  };
  function updateKeyHint() {
    const saved = sync.credentials?.ai;
    const base = fields.baseUrl.value.trim();
    const changed = saved && URL.canParse(base) && URL.canParse(saved.baseUrl)
      && new URL(base).hostname !== new URL(saved.baseUrl).hostname;
    fields.apiKey.placeholder = changed
      ? "填写新服务商的 API Key"
      : saved?.configured ? "已保存" : "填写 API Key";
  }
  fields.baseUrl.addEventListener("input", updateKeyHint);
  function renderSettings() {
    const data = sync.credentials;
    for (const field of Object.values(fields)) field.disabled = !data;
    for (const id of ["ai-settings-save", "ai-settings-clear"])
      $(id).disabled = !data || settingsBusy;
    for (const key of ["type", "baseUrl", "model"])
      fields[key].value = data?.ai?.[key] || defaultAISettings[key];
    fields.vision.checked = data?.ai?.vision === true;
    fields.apiKey.value = "";
    updateKeyHint();
    $("ai-settings-status").replaceChildren(!data
      ? loadingIndicator("读取 AI 设置")
      : data.ai.configured
        ? "已配置"
        : "未配置");
  }
  let settingsBusy = false;
  async function saveSettings(clear = false) {
    if (settingsBusy) return;
    settingsBusy = true;
    const button = $(clear ? "ai-settings-clear" : "ai-settings-save");
    for (const id of ["ai-settings-save", "ai-settings-clear"])
      $(id).disabled = true;
    button.setAttribute("aria-busy", "true");
    button.replaceChildren(loadingIndicator(clear ? "清除 AI 设置" : "保存 AI 设置"));
    $("ai-settings-status").textContent = "";
    try {
      await accountReady();
      const userId = sync.user?.id;
      if (!userId) throw Error("请重新登录");
      const ai = {
        type: fields.type.value,
        baseUrl: fields.baseUrl.value,
        model: fields.model.value,
        vision: fields.vision.checked,
        apiKey: fields.apiKey.value,
      };
      fields.apiKey.value = "";
      const save = (revision) => fetch("/sharingnotes/api/credentials", {
        method: "PUT",
        cache: "no-store",
        headers: { "Content-Type": "application/json" },
        signal: AbortSignal.timeout(15000),
        body: JSON.stringify({
          userId,
          revision,
          ...(clear ? { clearAI: true } : { ai }),
        }),
      });
      let response = await save(sync.credentials?.revision || 0);
      let data = await response.json();
      if (clear && response.status === 409 && data.conflict && sync.user?.id === userId) {
        // Another open tab can advance the revision
        // while these settings are open. Clear the current account once more.
        response = await save(data.revision);
        data = await response.json();
      }
      if (response.status === 401) {
        await sync.pull();
        throw Error("请重新登录");
      }
      if (response.status === 409) {
        if (data.conflict && sync.user?.id === userId) sync.credentials = data;
        else await sync.pull();
        throw Error("配置已更新，请重试");
      }
      if (!response.ok) throw Error(data.error || "保存失败");
      if (sync.user?.id !== userId) throw Error("账号已切换，请重新打开设置");
      sync.credentials = data;
      quota = quotaRequest = null;
      quotaFailed = false;
      renderSettings();
      $("ai-settings-status").textContent = clear
        ? "个人 API 已清除"
        : data.ai.configured
          ? "已保存"
          : "已保存 · 待填写密钥";
      refreshContext();
      if (shown) refreshQuota();
    } catch (error) {
      $("ai-settings-status").textContent =
        error.name === "TimeoutError"
          ? "请求超时，请重试"
          : error.message === "Failed to fetch"
            ? "连接失败，请重试"
            : error.message;
    } finally {
      settingsBusy = false;
      for (const id of ["ai-settings-save", "ai-settings-clear"])
        $(id).disabled = false;
      button.removeAttribute("aria-busy");
      $("ai-settings-save").textContent = "保存";
      $("ai-settings-clear").textContent = "清除";
    }
  }

  const newSelection = () => ({
    id: crypto.randomUUID(),
    noteId: getSummary().noteId || "",
    noteTitle: getSummary().title || "",
    persisted: false,
  });
  function statusContent() {
    const summary = getSummary();
    return busy
      ? ""
      : !sync.user || !sync.credentials
        ? sync.state === "重试"
          ? "配置读取失败，请重试"
          : loadingIndicator("读取 AI 设置")
        : !sync.credentials?.ai.configured && !quota?.available
              ? quota?.message || (quotaFailed ? "额度读取失败，请刷新" : loadingIndicator("读取 AI 额度"))
              : "";
  }
  function refreshContext({ syncNote = true } = {}) {
    const summary = getSummary(),
      next = summary.noteId || "";
    const dockedScroll = page && next && drawer.open && renderedThread
      ? { thread: renderedThread, top: messages.scrollTop } : null;
    const busyChanged = !busy && busyNoteId !== null && next !== busyNoteId;
    if (!practice && syncNote && (next !== noteId || busyChanged)) {
      // While an answer streams, noteId follows the reader so the surrounding
      // UI stays current, but selected/turns still belong to the note where
      // the question started. Reconcile that deferred transition once the
      // answer is done.
      const left = busyNoteId ?? noteId;
      rememberScroll();
      noteId = next;
      uploads = [];
      attachments = [];
      setDraftQuote();
      // A running answer keeps going when the reader moves to another page,
      // and a homepage conversation left for a note (a citation, or while it
      // was answering) is still there when the reader comes back.
      const keep = openingNote || busy || (!next && returnHome);
      returnHome = keep && !!next && (!left || returnHome);
      if (!keep) {
        if (selected && (selected.persisted || selected.fresh || turns.length))
          conversationsByNote.set(left, { selected, turns, older });
        const saved = conversationsByNote.get(next);
        generation++;
        busy = false;
        selected = saved?.selected || newSelection();
        turns = saved?.turns || [];
        older = saved?.older || null;
        conversationsByNote.delete(next);
        busyNoteId = null;
        if (view === "chat") {
          void renderTurns();
          if (next && shown) void restoreRecent();
        }
      } else if (busy && busyNoteId === null) {
        busyNoteId = left;
      }
    }
    if (!busy && busyNoteId !== null && next === busyNoteId) busyNoteId = null;
    $("ai-note-title").textContent = libraryChat()
      ? "全部笔记 · 按问题检索相关笔记"
      : summary.title || "未打开笔记";
    if (page && summary.noteId) setPage(false);
    if (drawer.open && drawer.classList.contains("is-library") !== !summary.noteId) {
      setLayoutOpen(!!summary.noteId);
      void refreshSidebar();
    }
    drawer.classList.toggle("is-library", !summary.noteId);
    $("ai-question").placeholder = libraryChat() ? "问任何课程问题，会自动检索相关笔记" : "输入问题，可提到其他笔记";
    $("ai-status").replaceChildren(view === "history" ? historyStatus : statusContent());
    const personal = sync.credentials?.ai.configured;
    $("ai-attach").hidden = practice || view === "history";
    $("ai-attach").disabled = busy || imageBusy;
    renderImages();
    const quotaLabel = $("ai-quota-label");
    const quotaVisible = quota?.mode === "site" && (quota.available || /_(calls|tokens)$/.test(quota.code));
    quotaLabel.textContent = personal ? "使用个人 API" : quotaVisible
      ? "站点赠送 · 今日剩余 " + formatUnits.format(Math.max(0, quota.calls.limit - quota.calls.used)) +
        " 次 / " + formatUnits.format(Math.max(0, quota.tokens.limit - quota.tokens.used)) + " Token · 0:00 重置" : "";
    quotaLabel.hidden = !quotaLabel.textContent || view === "history";
    $("ai-refresh-quota").hidden = view === "history" || !sync.credentials || Boolean(personal);
    $("ai-refresh-quota").disabled = Boolean(quotaRequest) || busy;
    // Keep the draft field editable while an answer is streaming. Sending a
    // second request is still blocked by the send button and submit guard,
    // while the reader can prepare the next question without waiting.
    $("ai-question").disabled = view === "history";
    $("ai-send").disabled =
      busy || imageBusy || $("ai-question").disabled || !(practice || personal || quota?.available);
    $("ai-history-button").disabled = busy || !!practice;
    $("ai-new-chat").disabled = busy;
    $("ai-sidebar-new").disabled = busy;
    $("ai-history-button").title = view === "history" ? "返回对话" : "历史会话";
    $("ai-history-button").setAttribute(
      "aria-pressed",
      String(view === "history"),
    );
    $("ai-open-note").hidden =
      view === "history" ||
      !selected?.noteId ||
      selected.noteId === summary.noteId;
    $("ai-title").textContent = view === "history" ? "历史记录" : "AI 提问";
    $("ai-messages").setAttribute(
      "aria-live",
      view === "history" ? "off" : "polite",
    );
    $("ai-form").hidden = view === "history";
    $("ai-stop").hidden = !busy;
    $("ai-send").hidden = busy;
    if (dockedScroll && dockedScroll.thread === renderedThread) messages.scrollTop = dockedScroll.top;
  }
  async function api(url, options = {}) {
    await accountReady();
    if (!sync.user) throw Error("请重新登录");
    const account = sync.user.id;
    const response = await fetch(url, {
      cache: "no-store",
      credentials: "same-origin",
      signal: AbortSignal.timeout(15000),
      ...options,
      headers: { "X-Reader-Id": account, ...(options.headers || {}) },
    });
    if (response.status === 401) {
      await sync.pull();
      throw Error("请重新登录");
    }
    const data = await response.json();
    if (response.status === 409 && data.error === "account_changed") {
      await sync.pull();
      throw Error("账号已切换，请重试");
    }
    if (sync.user?.id !== account) throw Error("账号已切换，请重试");
    if (!response.ok) throw Error(data.error || "读取失败，请重试");
    return data;
  }
  function item(role, text, images = [], { onImageLoad } = {}) {
    const node = document.createElement("article");
    node.className = "ai-message " + role;
    const label = document.createElement("p");
    label.className = "ai-message-role";
    label.textContent = role === "user" ? "我的问题" : "AI 回答";
    const content = document.createElement("div");
    content.className = "ai-message-content";
    if (text) {
      const body = document.createElement("div");
      body.className = "ai-message-text";
      body.textContent = text;
      content.append(body);
    }
    if (images.length) {
      const group = renderTurnImages(images, { onLoad: onImageLoad });
      if (group) content.append(group);
    }
    node.append(label, content);
    $("ai-messages").append(node);
    return content;
  }
  // A conversation with no turns explains itself; the homepage also offers recent ones.
  function emptyState(box, current) {
    const empty = document.createElement("section");
    empty.className = "ai-empty";
    const title = document.createElement("strong"), hint = document.createElement("p");
    title.textContent = "新对话";
    hint.textContent = libraryChat()
      ? "直接提问，会自动检索全部课程笔记；追问会沿用这次对话的上下文。"
      : "针对这篇笔记提问，也可以提到其他笔记；追问会沿用这次对话的上下文。";
    empty.append(title, hint);
    box.append(empty);
    if (!libraryChat() || practice || !sync.user) return;
    api("/sharingnotes/api/ai/history?shares=1").then((data) => {
      if (!current() || !empty.isConnected) return;
      const recent = data.threads.filter((t) => t.kind !== "annotation").slice(0, 3);
      if (!recent.length) return;
      const label = document.createElement("p");
      label.className = "ai-empty-label";
      label.textContent = "继续最近的对话";
      empty.append(label, ...recent.map(threadButton));
    }).catch(() => {});
  }
  async function renderTurns({ follow = false, prepend = false } = {}) {
    const own = generation,
      version = ++renderVersion,
      box = messages,
      thread = selected?.id;
    const current = () => own === generation && version === renderVersion && view === "chat";
    const rendering = [];
    rememberScroll();
    const previousTop = scrollByThread.get(thread);
    const previousHeight = box.scrollHeight;
    renderedThread = null;
    box.replaceChildren();
    if (older) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "quiet-button ai-load-older";
      button.textContent = "更早记录";
      button.onclick = async () => {
        button.disabled = true;
        try {
          const data = await api(
            "/sharingnotes/api/ai/history?thread=" + selected.id + "&before=" + older,
          );
          if (own !== generation) return;
          if (sync.user?.id && data.turns?.length) await hydrateTurnImages(sync.user.id, data.turns);
          if (own !== generation) return;
          turns = [...data.turns, ...turns];
          older = data.before;
          await renderTurns({ prepend: true });
        } catch (error) {
          $("ai-status").textContent = error.message;
          button.disabled = false;
        }
      };
      box.append(button);
    }
    if (!turns.length && !older) emptyState(box, current);
    for (const turn of turns) {
      if (!current()) return;
      const displayImages = turnDisplayImages(turn);
      const userQuestion = displayImageQuestion(turn.question, displayImages.length > 0);
      item("user", userQuestion + fileCountText(turn.files?.length), displayImages, {
        onImageLoad: () => {
          if (current() && renderedThread === thread && (follow || previousTop === undefined)) {
            box.scrollTop = box.scrollHeight;
          }
        },
      });
      if (turn.answer) {
        const node = item("assistant", "");
        node.classList.add("markdown-body");
        rendering.push(renderMarkdownInto(
          node,
          normalizeAnswerMarkdown(turn.answer),
          answerImageAssets(turn.answer),
          current,
        ).then(() => {
          if (!current()) return;
          appendReferences(node, turn);
          const actions = document.createElement("div");
          actions.className = "ai-answer-actions";
          actions.append(copyAnswer(turn.answer), answerAction("image", "分享为图片", () =>
            downloadAnswerImage(turn.question, node), "已下载"));
          if (!practice) actions.append(answerAction("retry", "重新生成", async () => {
            if (busy) throw Error("请等当前回答结束");
            const withoutImages = retryImageQuestion(turn.question), question = retryFileQuestion(withoutImages);
            const files = turn.completedFiles || turn.files || [];
            if ((withoutImages !== turn.question && !turn.images?.length) || (question !== withoutImages && !files.length))
              throw Error(aiContinuationAttachmentMessage);
            if (turn.images?.length && !supportsImages()) throw Error("当前模型不支持图片");
            const retryContext = turn.retryContext || (turn.meta?.note !== undefined ? { noteId: turn.meta.note } : null);
            await submit(question, "", turn.continueFrom, { retryContext, images: turn.images || [], files });
          }));
          node.append(actions);
        }));
      } else if (turn.status === "pending") {
        const node = item("assistant", "");
        turn.liveView = createAILiveView(turn, "", paintCitations);
        node.append(turn.liveView);
      } else if (["failed", "stopped"].includes(turn.status)) {
        const capped = turn.reason === "output_limit" && turn.status === "failed" && !!turn.partial && !practice;
        const attached = capped && (turn.images?.length || turn.files?.length || aiQuestionUsedAttachments(turn.question));
        const answer = item("assistant", "");
        answer.parentElement.classList.add("error");
        let partialStart;
        if (turn.partial) {
          const body = document.createElement("div");
          body.className = "ai-partial-start markdown-body";
          partialStart = body;
          answer.append(body);
          rendering.push(renderMarkdownInto(body, normalizeAnswerMarkdown(turn.partial, { incomplete: true }), [], current).then(() => {
            if (current()) paintCitations(body, turn);
          }));
        }
        const timedOut = turn.errorCode === "site_ai_timeout";
        const failoverFailed = turn.errorCode === "site_ai_failover_failed";
        const sent = timedOut || failoverFailed || ["site_ai_already_sent", "stream_interrupted"].includes(turn.errorCode);
        const node = document.createElement("div"), message = document.createElement("span");
        node.className = "ai-turn-status";
        message.textContent = turn.status === "stopped" ? "已停止" : turn.error ||
            (timedOut ? "站点赠送 AI 响应超时，本次已计入额度" : failoverFailed ? "主备服务均未能完成回答，本次不计入个人用量"
              : turn.errorCode === aiAttachmentLimitCode ? aiAttachmentLimitMessage
              : capped ? "AI 回答达到模型输出上限，回答未完成"
              : turn.errorCode === "stream_interrupted" ? interruptionMessage(turn.reason)
              : sent ? "此请求已发送，请重新提问" : "请求未完成");
        node.append(message);
        answer.append(node);
        if (capped) {
          const resume = document.createElement("button"), start = document.createElement("button");
          resume.type = start.type = "button";
          resume.className = start.className = "ai-turn-action";
          resume.textContent = "继续生成";
          resume.title = "发起一次新请求，按现有额度计算";
          resume.onclick = () => { if (current()) void submit("继续生成", "", turn.id); };
          start.textContent = "查看回答开头";
          start.onclick = () => {
            partialStart.tabIndex = -1;
            partialStart.focus({ preventScroll: true });
            partialStart.scrollIntoView({ block: "start" });
          };
          if (attached) {
            const notice = document.createElement("span");
            notice.className = "ai-turn-status-detail";
            notice.textContent = aiContinuationAttachmentMessage;
            node.append(notice);
          } else node.append(resume);
          node.append(start);
        }
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "ai-turn-action";
        retry.textContent = sent ? "重新提问" : "重试";
        retry.onclick = async () => {
          if (!current() || busy) return;
          const withoutImages = retryImageQuestion(turn.question);
          const question = retryFileQuestion(withoutImages);
          const images = turn.images || retryImages.get(turn.id);
          const rejectedFiles = turn.errorCode === aiAttachmentLimitCode;
          const questionTooLong = turn.errorCode === "site_ai_input_limit";
          const files = rejectedFiles ? [] : turn.files || retryFiles.get(turn.id);
          const draft = retryImageDraft({ ...turn, images });
          const missingImages = withoutImages !== turn.question && !(draft.uploads.length || draft.quote?.images?.length);
          const missingFiles = question !== withoutImages && !files?.length;
          const editDraft = missingImages || missingFiles || rejectedFiles || questionTooLong;
          if (!sent && !editDraft) {
            const early = turn.stopRequest && await turn.stopRequest;
            if (!current() || busy) return;
            if (images) turn.images = images;
            if (files) turn.files = files;
            if (early) turn.id = crypto.randomUUID();
            return void submit(question, turn.id, turn.continueFrom);
          }
          if (!editDraft || !$("ai-question").value) $("ai-question").value = question;
          if (!editDraft || !uploads.length) uploads = draft.uploads;
          if (!editDraft || !attachments.length) attachments = [...(files || [])];
          if (!editDraft || !draftQuote) setDraftQuote(draft.quote);
          renderImages();
          $("ai-image-status").textContent = [questionTooLong && "问题太长，请缩短后重试", missingImages && reattachImageMessage,
            rejectedFiles ? aiAttachmentLimitMessage : missingFiles && reattachFileMessage].filter(Boolean).join(" ");
          resizeInput();
          $("ai-question").focus();
        };
        node.append(retry);
      }
    }
    // Mount every question synchronously before waiting on long Markdown
    // answers. A newer render invalidates work still yielding in the old one.
    await Promise.all(rendering);
    if (current()) {
      renderedThread = thread;
      box.scrollTop = follow || previousTop === undefined ? box.scrollHeight :
        previousTop + (prepend ? box.scrollHeight - previousHeight : 0);
    }
  }
  async function loadThread(id, { fromHistory = false } = {}) {
    if (busy || practice) return;
    const own = ++generation;
    clearTimeout(pollTimer);
    $("ai-status").replaceChildren(loadingIndicator("读取对话"));
    try {
      const data = await api("/sharingnotes/api/ai/history?thread=" + id);
      if (own !== generation) return;
      if (data.thread.kind === "annotation") {
        openAnnotation(data.thread);
        return;
      }
      const local = selected?.id === id
        ? new Map(turns.map(turn => [turn.id, turn]))
        : new Map();
      selected = { ...data.thread, persisted: true };
      turns = data.turns;
      for (const turn of turns) {
        const previous = local.get(turn.id);
        if (!previous) continue;
        if (turn.status === "completed") {
          turn.images = previous.images;
          turn.completedFiles = previous.completedFiles || previous.files;
        }
        if (previous.cachedImages?.length) turn.cachedImages = previous.cachedImages;
      }
      if (sync.user?.id && turns?.length) await hydrateTurnImages(sync.user.id, turns);
      if (own !== generation) return;
      older = data.before;
      view = "chat";
      if (fromHistory) closeMobileHistory();
      markSidebar();
      await renderTurns();
      refreshContext();
      poll();
    } catch (error) {
      if (own === generation) $("ai-status").textContent = error.message;
    }
  }
  function poll() {
    clearTimeout(pollTimer);
    if (
      shown &&
      !busy &&
      view === "chat" &&
      turns.some((t) => t.status === "pending")
    )
      pollTimer = setTimeout(() => {
        if (!document.hidden) void loadThread(selected.id);
      }, 3000);
  }
  async function historyList(append = false) {
    if (practice || page) return;
    const own = ++generation;
    rememberScroll();
    renderedThread = null;
    view = "history";
    clearTimeout(pollTimer);
    historyStatus = loadingIndicator("读取历史记录");
    refreshContext();
    if (!append) $("ai-messages").replaceChildren();
    try {
      const data = await api(
        "/sharingnotes/api/ai/history?shares=1" +
          (append && listCursor
            ? "&cursor=" + encodeURIComponent(listCursor)
            : ""),
      );
      if (own !== generation) return;
      $("ai-messages").querySelector(".ai-history-more")?.remove();
      for (const thread of data.threads) $("ai-messages").append(threadButton(thread));
      listCursor = data.cursor;
      if (data.cursor) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "quiet-button ai-history-more";
        button.textContent = "加载更多";
        button.onclick = () => void historyList(true);
        $("ai-messages").append(button);
      }
      historyStatus = $("ai-messages").children.length ? "" : "暂无对话";
      $("ai-status").textContent = historyStatus;
    } catch (error) {
      if (own === generation) {
        historyStatus = error.message;
        $("ai-status").textContent = historyStatus;
      }
    }
  }
  async function restoreRecent() {
    await accountReady();
    if (practice || !shown || (selected?.fresh && !selected.persisted)) return;
    if (busy) return;
    if (selected?.persisted) return loadThread(selected.id);
    if (turns.length) return;
    // The homepage opens on a new conversation; its empty state lists recent ones.
    if (libraryChat()) return void renderTurns();
    const own = generation;
    try {
      const data = await api("/sharingnotes/api/ai/history");
      if (
        own !== generation ||
        view !== "chat" ||
        busy ||
        turns.length ||
        $("ai-question").value.trim()
      )
        return;
      // Annotation threads are never resumed here: they continue in place.
      const recent = data.threads.find(
        (t) => t.noteId === (getSummary().noteId || "") && t.kind !== "annotation",
      );
      if (recent) await loadThread(recent.id);
    } catch (error) {
      if (own === generation) $("ai-status").textContent = error.message;
    }
  }
  // The top-bar button is a toggle; aria-expanded mirrors the drawer.
  function syncButton() {
    $("ai-chat-button").setAttribute("aria-expanded", String(drawer.open));
  }
  // The homepage chat is a page of its own; the app owns its route.
  function setPage(value) {
    page = value;
    drawer.dataset.page = String(value);
    document.documentElement.dataset.aiPage = String(value);
    syncHistoryPanel();
    $("close-ai").hidden = value;
    $("ai-chat-button").toggleAttribute("aria-current", value);
    if (value) $("ai-chat-button").setAttribute("aria-current", "page");
  }
  function close({ navigate = true } = {}) {
    if (page && navigate) return void closePage();
    rememberScroll();
    shown = false;
    clearTimeout(pollTimer);
    // The "close" listener clears data-visible once the exit has played; a
    // page leaves at once because dialog motion skips data-page dialogs.
    const wasOpen = drawer.open, wasPage = page;
    if (wasOpen) drawer.close();
    setPage(false);
    if (!wasOpen || wasPage) delete drawer.dataset.visible;
    setLayoutOpen(false);
    syncButton();
    $("ai-chat-button").focus({ preventScroll: true });
  }
  function open({ asPage = false } = {}) {
    if (!asPage && !getSummary().noteId) return void openPage();
    if (asPage && drawer.open && drawer.matches(":modal")) drawer.close();
    const leavingHistory = asPage && view === "history";
    if (leavingHistory) {
      generation++;
      view = "chat";
    }
    setPage(asPage);
    refreshContext();
    captureQuote();
    shown = true;
    setLayoutOpen(!!getSummary().noteId);
    refreshQuota();
    if (drawer.open) {
      if (leavingHistory) {
        void renderTurns();
        void refreshSidebar();
      }
      $("ai-question").focus({ preventScroll: true });
      return;
    }
    drawer.removeAttribute("popover");
    if (mobile.matches && !page) drawer.showModal();
    else drawer.show();
    drawer.dataset.visible = "true";
    if (view === "chat" && renderedThread)
      messages.scrollTop = scrollByThread.get(renderedThread) ?? messages.scrollHeight;
    syncButton();
    if (!practice && view === "history") void historyList();
    else if (leavingHistory) void renderTurns();
    else void restoreRecent();
    void refreshSidebar();
    $("ai-question").focus({ preventScroll: true });
  }
  function startChat() {
    if (busy) return;
    generation++;
    returnHome = false;
    uploads = []; attachments = []; setDraftQuote();
    selected = newSelection();
    selected.fresh = true;
    turns = [];
    older = null;
    view = "chat";
    $("ai-question").value = "";
    closeMobileHistory();
    markSidebar();
    void renderTurns();
    refreshContext();
    $("ai-question").focus();
  }
  function stop() {
    if (!busy || !controller) return;
    controller.abort();
    const turn = turns.findLast((t) => t.status === "pending");
    if (turn) {
      turn.status = "stopped";
      if (!practice && sync.user && selected)
        turn.stopRequest = fetch("/sharingnotes/api/ai/history", {
          method: "POST",
          credentials: "same-origin",
          keepalive: true,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            userId: sync.user.id,
            action: "stop",
            threadId: selected.id,
            turnId: turn.id,
          }),
        }).then(async (response) => response.ok && (await response.json()).early).catch(() => false);
      void renderTurns({ follow: atBottom() });
    }
  }
  // A guide reply arrives like a real one: a short wait, then the answer.
  async function practiceReply(signal) {
    if (!reducedMotion()) await new Promise((resolve, reject) => {
      const timer = setTimeout(resolve, 1200);
      signal.addEventListener("abort", () => { clearTimeout(timer); reject(new DOMException("Aborted", "AbortError")); }, { once: true });
    });
    signal.throwIfAborted();
    const heading = (document.querySelector('#toc [data-depth="2"]') || document.querySelector("#toc [data-anchor]"))?.textContent.trim();
    const title = getSummary().title;
    return heading
      ? `示例回复 · 可以从《${title}》的「${heading}」读起。\n\n1. 先读完这一节，合上笔记，用一句话说出它讲的问题。\n2. 再回到原文核对，补上漏掉的条件。`
      : `示例回复 · 先读《${title}》的第一段，试着用一句话概括它，再对照原文补全遗漏的条件。`;
  }
  const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  async function submit(
    question = $("ai-question").value.trim(),
    retryId = "",
    continueFrom,
    regenerate = null,
  ) {
    refreshContext();
    const retry = retryId && turns.find(turn => turn.id === retryId);
    if (!continueFrom && !regenerate && !supportsImages() && (uploads.length || draftQuote?.images?.length || retry?.images?.length || retry?.uploads?.length))
      return showImageUnavailable();
    if (!question && attachments.length) question = "请解释附件内容";
    if (!question && ((draftQuote?.images?.length || 0) + uploads.length)) question = "请解释图片内容";
    if (busy || imageBusy || !question || $("ai-send").disabled) return;
    selected ??= newSelection();
    // A focus-triggered history read may still be in flight. It must not
    // replace this new question with its older snapshot when it returns.
    const own = ++generation,
      threadId = selected.id;
    controller = new AbortController();
    const signal = controller.signal;
    busy = true;
    busyNoteId = noteId;
    const id = retryId || crypto.randomUUID(),
      turn = turns.find((t) => t.id === id) || {
        id,
        question,
        continueFrom,
        quote: continueFrom || regenerate ? null : draftQuote,
        uploads: continueFrom || regenerate ? [] : uploads.slice(),
        ...(regenerate ? { images: regenerate.images, retryContext: regenerate.retryContext } : {}),
        files: continueFrom ? [] : regenerate ? regenerate.files : attachments.slice(),
        answer: "",
        status: "pending",
      };
    turn.status = "pending";
    turn.stopRequest = null;
    turn.answer = "";
    turn.draft = "";
    turn.phase = "waiting";
    if (!turns.includes(turn)) turns.push(turn);
    if (!continueFrom && !regenerate) {
      $("ai-question").value = "";
      if (!retryId) { uploads = []; attachments = []; setDraftQuote(); }
    }
    resizeInput();
    refreshContext();
    try {
      await renderTurns({ follow: !retryId || atBottom() });
      // The guide goes through this same flow; only its reply is local.
      const guide = practice;
      let text;
      if (guide) text = await practiceReply(signal);
      else {
        // The question belongs to the page it was asked on, even if the
        // reader moves on while its images are prepared.
        const personal = sync.credentials.ai.configured;
        const retryContext = turn.retryContext;
        const library = retryContext ? !retryContext.noteId : libraryChat();
        const context = library
          ? { noteId: "", noteTitle: "全部笔记", course: "" }
          : await getContext({ withSources: personal, identityOnly: !personal, noteId: retryContext?.noteId, signal });
        if (signal.aborted || own !== generation) return;
        if (!turn.images) {
          const sources = turn.quote?.images || [];
          if (sources.length + (turn.uploads?.length || 0) > 4) throw Error("每个问题最多添加 4 张图片，请移除多余图片");
          turn.images = [...await Promise.all(sources.map(prepareNoteImage)), ...(turn.uploads || [])];
          turn.uploads = [];
        }
        if (signal.aborted || own !== generation) return;
        if (turn.images.length) {
          retryImages.set(id, turn.images);
          if (sync.user?.id) void saveTurnImages(sync.user.id, id, turn.images);
        }
        if (turn.files?.length) retryFiles.set(id, turn.files);
        const selection = retryContext?.selection ?? turn.quote?.text ?? "";
        turn.retryContext = { noteId: context.noteId, selection };
        text = await askAI(null, question, { ...context, selection }, fetch, {
          signal,
          userId: sync.user.id,
          threadId,
          turnId: id,
          continueFrom,
          images: turn.images,
          files: turn.files,
          scope: library ? "library" : "",
          onUpdate: (event) => {
            if (signal.aborted || own !== generation) return;
            if (event.type === "references") {
              const { references, retrievedReferenceCount, note } = event;
              turn.meta = { references, retrievedReferenceCount, note };
            }
            aiLiveUpdate(turn, event, () => {
              const follow = atBottom();
              turn.liveView?.update();
              if (follow) messages.scrollTop = messages.scrollHeight;
            });
          },
        });
      }
      if (signal.aborted || own !== generation) return;
      turn.answer = text;
      turn.status = "completed";
      retryImages.delete(id);
      retryFiles.delete(id);
      if (turn.files?.length) {
        turn.question += fileCountText(turn.files.length);
        turn.completedFiles = turn.files;
        delete turn.files;
      }
      if (!guide) selected.persisted = true;
      await renderTurns({ follow: atBottom() });
      guide?.onAnswer();
    } catch (error) {
      if (own === generation) {
        let recovered = false;
        if (
          !signal.aborted && !practice &&
          (error instanceof TypeError || error.code === "pending")
        ) {
          try {
            const data = await api("/sharingnotes/api/ai/history?thread=" + threadId, {
              signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
            });
            if (own !== generation || signal.aborted) return;
            const saved = data.turns.find((t) => t.id === id);
            if (saved && ["completed", "pending"].includes(saved.status)) {
              const prevImages = turn.images;
              const prevCached = turn.cachedImages;
              Object.assign(turn, saved);
              if (prevImages?.length && !turn.images?.length) turn.images = prevImages;
              if (prevCached?.length && !turn.cachedImages?.length) turn.cachedImages = prevCached;
              if (!turn.images?.length && !turn.cachedImages?.length && sync.user?.id) {
                await hydrateTurnImages(sync.user.id, [turn]);
              }
              selected.persisted = true;
              recovered = true;
            }
          } catch {}
        }
        if (!recovered) {
          turn.status = signal.aborted ? "stopped" : "failed";
          turn.errorCode = error.code || "";
          if (error.code === aiAttachmentLimitCode) {
            if (turn.files?.length) turn.question += fileCountText(turn.files.length);
            delete turn.files;
            retryFiles.delete(id);
          }
          turn.reason = error.reason || "";
          turn.partial = error.partial || turn.draft || "";
          turn.error =
            error instanceof TypeError ? "网络连接中断，请重试" : error.message;
        }
        await renderTurns({ follow: atBottom() });
      }
    } finally {
      if (own === generation) {
        busy = false;
        controller = null;
        refreshContext();
        if (!practice) {
          window.dispatchEvent(new Event("ai-quota-changed"));
          poll();
          void refreshSidebar();
        }
        if (shown && !$("settings-dialog").open) $("ai-question").focus();
      }
    }
  }
  function resizeInput() {
    if (!CSS.supports("field-sizing", "content")) {
      $("ai-question").style.height = "auto";
      $("ai-question").style.height =
        Math.min(160, $("ai-question").scrollHeight) + "px";
    }
  }
  $("ai-form").onsubmit = (e) => {
    e.preventDefault();
    if (!composing) void submit();
  };
  $("ai-question").addEventListener(
    "compositionstart",
    () => (composing = true),
  );
  $("ai-question").addEventListener(
    "compositionend",
    () => (composing = false),
  );
  $("ai-question").addEventListener("keydown", (e) => {
    if (isSubmitKey(e, composing)) {
      e.preventDefault();
      $("ai-form").requestSubmit();
    }
  });
  $("ai-question").addEventListener("input", resizeInput);
  $("ai-chat-button").setAttribute("aria-controls", "ai-drawer");
  $("ai-chat-button").addEventListener("pointerdown", () => {
    if (!drawer.open) captureQuote();
  });
  syncButton();
  $("ai-chat-button").onclick = () => (page ? $("ai-question").focus() : drawer.open ? close() : open());
  $("close-ai").onclick = () => close();
  $("ai-stop").onclick = stop;
  $("ai-history-button").onclick = () => {
    if (view === "history") {
      generation++;
      view = "chat";
      void renderTurns();
      refreshContext();
    } else void historyList();
  };
  $("ai-new-chat").onclick = startChat;
  sidebarToggle.onclick = () => setHistoryCollapsed(sidebarToggle.getAttribute("aria-expanded") === "true");
  $("ai-sidebar-new").onclick = startChat;
  for (const node of $("ai-sidebar").querySelectorAll(".ai-sidebar-filter [data-source]"))
    node.onclick = () => {
      sidebarFilter = node.dataset.source;
      markSidebar();
    };
  wide.addEventListener("change", () => {
    if (drawer.open) void refreshSidebar();
  });
  $("ai-open-note").onclick = async () => {
    openingNote = true;
    try {
      await openNote(selected.noteId);
    } finally {
      openingNote = false;
      refreshContext();
    }
  };
  drawer.addEventListener("cancel", event => {
    event.preventDefault();
    close();
  });
  drawer.addEventListener("close", () => {
    if (drawer.open) return;
    setPage(false);
    shown = false;
    clearTimeout(pollTimer);
    delete drawer.dataset.visible;
    setLayoutOpen(false);
    syncButton();
  });
  $("ai-settings-save").onclick = () => void saveSettings();
  $("ai-settings-clear").onclick = () => void saveSettings(true);
  $("ai-refresh-quota").onclick = refreshQuota;
  window.addEventListener("ai-quota-changed", () => { if (shown) refreshQuota(); });
  window.addEventListener("account-sync", () => {
    const account = sync.user?.id || "";
    const configured = sync.credentials?.ai.configured;
    if (configured !== boundConfigured) {
      boundConfigured = configured;
      quota = quotaRequest = null;
      quotaFailed = false;
    }
    if (account !== boundAccount) {
      boundAccount = account;
      document.querySelector(".ai-share-dialog[open]")?.close();
      quota = quotaRequest = null;
      quotaFailed = false;
      uploads = [];
      attachments = [];
      setDraftQuote();
      stop();
      generation++;
      busy = false;
      busyNoteId = null;
      selected = newSelection();
      turns = [];
      older = null;
      view = "chat";
      renderedThread = null;
      scrollByThread.clear();
      conversationsByNote.clear();
      retryImages.clear();
      retryFiles.clear();
      void renderTurns();
    }
    if (!document.activeElement?.closest("#settings-ai")) renderSettings();
    refreshContext();
    if (shown && !quota && !quotaFailed) refreshQuota();
  });
  window.addEventListener("note-context-change", refreshContext);
  for (const event of ["focus", "online"])
    window.addEventListener(event, () => {
      if (shown && !busy && !practice) {
        refreshQuota();
        if (view === "history") void historyList();
        else if (selected?.persisted) void loadThread(selected.id);
      }
    });
  window.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && page && !wide.matches && !mobileSidebarCollapsed && !document.querySelector("dialog:modal")) {
      closeMobileHistory();
      sidebarToggle.focus({ preventScroll: true });
      return;
    }
    if (
      event.key === "Escape" &&
      shown &&
      !page &&
      !drawer.matches(":modal") &&
      !$("settings-dialog").open
    )
      close();
  });
  mobile.addEventListener("change", () => {
    if (shown && !page) {
      close();
      open();
    }
  });
  void accountReady().then(() => {
    renderSettings();
    refreshContext();
    if (shown) refreshQuota();
  });
  return {
    showPage() { open({ asPage: true }); },
    hide() { if (drawer.open || shown) close({ navigate: false }); },
    hidePage() { if (page) close({ navigate: false }); },
    get openingNote() { return openingNote; },
    beginPractice(onAnswer) {
      if (busy || practice) return false;
      rememberScroll();
      generation++;
      clearTimeout(pollTimer);
      practice = { onAnswer, account: sync.user?.id, draft: $("ai-question").value, saved: { view, selected, turns, older, returnHome, uploads, attachments, draftQuote } };
      view = "chat";
      selected = null;
      turns = [];
      older = null;
      uploads = [];
      attachments = [];
      setDraftQuote();
      $("ai-question").value = "";
      void renderTurns();
      refreshContext();
      return true;
    },
    endPractice(restoreRoute) {
      if (!practice) return;
      const { saved, account, draft } = practice;
      controller?.abort();
      if (drawer.open) close({ navigate: false });
      generation++;
      busy = false;
      controller = null;
      renderedThread = null;
      const finish = () => {
        const sameAccount = sync.user?.id === account;
        practice = null;
        if (sameAccount) {
          ({ view, selected, turns, older, returnHome, uploads, attachments } = saved);
          if (page) view = "chat";
          setDraftQuote(saved.draftQuote);
        } else {
          view = "chat";
          selected = null;
          turns = [];
          older = null;
          returnHome = false;
          uploads = [];
          attachments = [];
          setDraftQuote();
        }
        $("ai-question").value = sameAccount ? draft : "";
        resizeInput();
        if (view === "chat") void renderTurns();
        else if (shown) void historyList();
        else $("ai-messages").replaceChildren();
        refreshContext({ syncNote: false });
        if (shown) void refreshSidebar();
      };
      const restored = restoreRoute?.();
      if (restored) void restored.finally(finish);
      else finish();
    },
  };
}
