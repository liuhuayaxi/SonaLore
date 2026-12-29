import { initReadingLayout } from "./reading-layout.js?v=course-sections-2";
import { loadingIndicator } from "./loading.js?v=qa-1";
import { accountSync, accountReady } from "./account-sync.js?v=guest-1";
import { initAnalytics } from "./analytics.js?v=guest-1";
import {
  saveReadingPosition,
  restoreReadingPosition,
  readingPercent,
} from "./reading-progress.js?v=guest-1";
import { initStudy } from "./study.js?v=guest-1";
import {
  renderMarkdown,
  renderMarkdownInto,
  hydrateMath,
  lexMarkdown,
} from "./render.js?v=quote-math-3";
import {
  escapeHtml as esc,
  safeNoteFile,
  stamp,
  searchText,
  snippet,
  highlightedHtml,
  safeImageFile,
  newestNotes,
  courseSymbols,
  unlinkUnresolvedCitations,
  scopedNotes,
  chapterCounts,
  chapterResolver,
  isLessonPlaceholder,
  citationSourceIds,
  compact,
  queryTerms,
  chapterLabel,
  UNASSIGNED_CHAPTER,
} from "./core.js?v=qa-1";
import { initWorkspace } from "./workspace.js?v=course-sections-2";
import { exerciseSection, homeworkUrl, loadHomework, renderHomework } from "./exercises.js?v=papers-1";
import { initLibrary, pdfCoverPages, pdfViewerHref, relatedMaterials, safeResourceUrl } from "./library.js?v=qa-1";
import { revealNote, revealIndex, revealSource } from "./cipher.js?v=search-1";
import {
  pptJump,
  headingTexts,
  createPageLinksLoader,
  resolveFigureCourseware,
  figureCaptionText,
  enclosingSectionTargets,
} from "./ppt-jump.js?v=figure-jump-1";
import { createViewerPrefetch } from "./viewer-prefetch.js?v=1";
import { initAI } from "./ai.js?v=guest-1";
import { isDisplayableImage } from "./ai-images.js?v=ai-images-2";
import { initAnnotations } from "./annotations.js?v=figure-jump-1";
import { initSiteGuide } from "./site-guide.js?v=guide-3";
import { GUIDE_PREFERENCE } from "./site-guide-state.js?v=guide-2";
const $ = (id) => document.getElementById(id);
const readingLayout = initReadingLayout();
const viewerPrefetch = createViewerPrefetch({
  files: [
    "./pdf-viewer.css?v=qa-2",
    "./pdf-viewer-page.js?v=guest-1",
    "./pdf-page-viewer.js?v=qa-1",
  ],
});
let workspace, library, guideOrigin, resourcesReady;
let prefs = {};
const sync = accountSync();
const ready = accountReady();
const state = {
  catalog: null,
  resources: null,
  course: "",
  chapter: "",
  sort: "newest",
  current: null,
  document: null,
  epoch: 0,
  searchEpoch: 0,
  searchIndex: null,
  indexPromise: null,
  cache: new Map(),
  headings: [],
  drawerOpener: null,
  view: "workspace",
  restoring: false,
  citationScroll: null,
};
let fetchController,
  toastTimer,
  searchTimer,
  saveTimer,
  scrollTimer,
  scrollFrame;
function savePrefs() {
  if (sync.user)
    try {
      sync.put("preference", "reading", prefs);
    } catch {
      toast("重试");
    }
}
function saveProgress() {
  if (!guideOrigin && state.view === "reader" && state.document && !state.restoring && state.citationScroll !== window.scrollY)
    saveReadingPosition(state.current, $("note-body"));
}
function scrollToCitation(node) {
  node.scrollIntoView({ behavior: "instant", block: "start" });
  state.citationScroll = window.scrollY;
}
if ("scrollRestoration" in history) history.scrollRestoration = "manual";
let analytics = {
  track() {},
  focus() {},
  progress() {},
  error() {},
  flush() {},
  flushReading() {},
};
void initAnalytics(() => (state.view === "reader" && !guideOrigin ? state.current : null))
  .then((api) => {
    analytics = api;
  })
  .catch(() => {});
document.addEventListener("copy", () => {
  const selection = document.getSelection?.();
  const text = selection?.toString() || "";
  if (!text.trim()) return;
  const node = selection.anchorNode;
  const el = node && node.nodeType === 3 ? node.parentElement : node;
  const inNote = el?.closest?.("#note-body,#source-list");
  analytics.track("copy", inNote && state.current ? state.current.id : "");
});
const studyClock = initStudy({
  onFocus: (ms) => analytics.focus(ms),
  isAIPage: () => state.view === "ai" && !guideOrigin,
});
const ai = initAI({
  setLayoutOpen: readingLayout.setAIOpen,
  openPage: () => showAIPage(),
  closePage: () => showWorkspace(),
  hasNote,
  openNote: async (id, { section = "", heading = "" } = {}) => {
    const meta = state.catalog?.notes.find((n) => n.id === id);
    if (!meta) return false;
    state.course = meta.course;
    state.chapter = "";
    renderCourses();
    await loadNote(id, { restore: !section && !heading, section, heading });
    if (state.current?.id !== id) return false;
    const node = citationNode(section, heading);
    if (node) {
      // Docking the AI panel narrows the text and reflows it; hold the heading
      // in place every frame until the transition settles.
      const settling = () => document.getAnimations().some((a) =>
        a.playState !== "finished" && Number.isFinite(a.effect?.getComputedTiming().endTime));
      const until = performance.now() + 1500;
      do {
        if (state.current?.id !== id) break;
        scrollToCitation(node);
        await new Promise(requestAnimationFrame);
      } while (settling() && performance.now() < until);
      if (state.current?.id === id) highlightCitation(node);
    }
    return true;
  },
  getSummary: () => ({
    noteId: state.view === "reader" ? state.current?.id : "",
    title: state.view === "reader" ? state.current?.title : "",
  }),
  getContext: (options) => noteContext(options),
});
async function noteContext({ withSources = false, identityOnly = false, noteId, signal } = {}) {
    const current = noteId ? state.catalog?.notes.find(note => note.id === noteId) : state.current;
    if (noteId && !current) throw Error("原提问的笔记已下线，无法重新生成");
    if (identityOnly) return {
      noteId: current?.id || "", noteTitle: current?.title || "", course: current?.course || "",
    };
    let doc = current?.id === state.current?.id ? state.document : state.cache.get(current?.file);
    if (!doc && noteId && current) {
      if (!safeNoteFile(current.file)) throw Error("这篇笔记的发布路径无效");
      doc = await json("./data/" + current.file, { signal });
      if (doc.id !== current.id || doc.version !== current.version) throw Error("笔记版本与目录不一致，请刷新页面");
    }
    if (withSources && doc) await revealNote(doc, { signal });
    return {
      noteId: current?.id || "",
      noteTitle: current?.title || "",
      course: current?.course || "",
      title: current
        ? `${current.course} · ${current.title} · ${current.date || ""}`
        : "当前课程笔记",
      text: String(doc?.markdown || ""),
      sources: (doc?.sources || []).map((source) => ({
        id: source.id,
        text: String(source.text || ""),
      })),
    };
}
function hasNote(id) {
  return state.catalog?.notes.some((note) => note.id === id);
}
function materialHref(id, page) {
  const pdf = state.resources?.pdfs?.find((p) => p.id === id);
  const n = Number(page) || 1;
  return viewerHref({ pdf: id, page_start: n, page_end: n, sha256: pdf?.sha256 || "" });
}
function imageCourseware(img, block) {
  const meta = state.current;
  if (!meta || !img) return null;
  const resources = state.resources;
  const relatedPdfs = relatedMaterials(resources, meta.id);
  const coursePdfs = (resources?.pdfs || []).filter(
    (pdf) => pdf.course === meta.course && !pdf.pending && safeResourceUrl(pdf.url),
  );
  const resolved = resolveFigureCourseware({
    captionText: figureCaptionText(img, block),
    altText: img.getAttribute("alt") || "",
    sectionTargets: enclosingSectionTargets(block, $("note-body")),
    relatedPdfs,
    coursePdfs,
    coverPagesFor: (pdf) => pdfCoverPages(pdf),
  });
  if (!resolved) return null;
  return {
    href: resolved.kind === "target" ? viewerHref(resolved.target) : pdfViewerHref(resolved.pdf),
    label: resolved.label,
    title: resolved.title,
  };
}
const annotations = initAnnotations({
  root: document.getElementById("note-body"),
  shell: document.getElementById("reader-shell"),
  getContext: (options) => noteContext(options),
  knownNote: hasNote,
  materialHref: (id, page) => materialHref(id, page),
  getImageCourseware: (img, block) => imageCourseware(img, block),
  toast: (message) => toast(message),
  openNote: async (id, annotationId) => {
    const meta = state.catalog?.notes.find((n) => n.id === id);
    if (!meta) return false;
    state.course = meta.course;
    state.chapter = "";
    renderCourses();
    await loadNote(id, { restore: false, annotation: annotationId });
    return state.current?.id === id;
  },
  tools: {
    update(count, orphans) {
      const button = document.getElementById("open-annotations");
      if (!button) return;
      if (count) button.dataset.count = String(count);
      else delete button.dataset.count;
      if (orphans) button.dataset.orphans = String(orphans);
      else delete button.dataset.orphans;
      button.setAttribute("aria-label", count ? `批注，${count} 条${orphans ? `，${orphans} 条待重新定位` : ""}` : "批注");
    },
  },
});
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const readerScroll = () => reducedMotion.matches ? "instant" : "smooth";
function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 3400);
}
function setTheme(theme, save = true) {
  const appearance = window.sharingNotesTheme;
  const value = save ? appearance.choose(theme) : appearance.adopt(theme);
  if (save) prefs.theme = value;
  $("settings-theme").value = value;
  if (save) savePrefs();
}
function setSize(size, save = true) {
  prefs.size = Math.max(15, Math.min(23, Number(size) || 18));
  $("settings-size").value = prefs.size;
  $("settings-size").style.setProperty("--fill", (prefs.size - 15) / 8);
  $("settings-size-value").textContent = prefs.size + " px";
  document.documentElement.style.setProperty(
    "--reading-size",
    prefs.size + "px",
  );
  if (save) savePrefs();
}
async function json(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    analytics.error();
    throw Object.assign(new Error(`资料读取未完成（${response.status}）`), {
      status: response.status,
    });
  }
  return response.json();
}
function scopeOptions() {
  return {
    course: state.course,
    chapter: state.chapter,
    sort: state.sort,
  };
}
function courseNotes() {
  return scopedNotes(state.catalog.notes, scopeOptions());
}
let guideDestination = null;
function continueAfterGuide() {
  if (!guideDestination) return;
  const destination = guideDestination;
  guideDestination = null;
  location.replace(destination);
}
const siteGuide = initSiteGuide({
  sync,
  ai,
  annotations,
  onExit: continueAfterGuide,
  noteReady: () => state.view === "reader" && !!state.document && !state.restoring && $("load-error").hidden,
  showTimeline() {
    if (!state.catalog) return false;
    if (!guideOrigin) {
      saveProgress();
      guideOrigin = { scroll: window.scrollY, url: location.href };
    }
    if (!courseNotes().length) {
      state.course = state.chapter = "";
      renderCourses();
    }
    showWorkspace({ route: state.view !== "workspace" });
    return true;
  },
  endTimeline(restore) {
    const origin = guideOrigin;
    if (!origin) return;
    clearTimeout(scrollTimer);
    if (!restore) { guideOrigin = null; return; }
    // Leave the practice reader before re-enabling bookmark writes.
    showWorkspace({ route: false });
    guideOrigin = null;
    return restoreRoute().then(() => {
      if (window.location.href === origin.url && !guideOrigin) window.scrollTo({ top: origin.scroll, behavior: "instant" });
    });
  },
});
function scopeRoute() {
  const url = new URL(location.href);
  url.search = "";
  url.hash = "";
  if (state.course) url.searchParams.set("course", state.course);
  if (state.chapter) url.searchParams.set("chapter", state.chapter);
  if (state.sort === "oldest") url.searchParams.set("sort", "oldest");
  return url;
}
function restoreScope(params) {
  state.course = state.catalog.courses.includes(params.get("course"))
    ? params.get("course")
    : "";
  state.chapter = state.course
    ? chapterResolver(state.catalog.notes, state.course)((params.get("chapter") || "").slice(0, 200))
    : "";
  state.sort = params.get("sort") === "oldest" ? "oldest" : "newest";
  $("sort-order").value = state.sort;
}
function renderChapters() {
  const options = state.course
    ? chapterCounts(state.catalog.notes, state.course)
    : [];
  if (state.chapter && !options.some((item) => item.chapter === state.chapter))
    options.push({
      chapter: state.chapter,
      label:
        state.chapter === UNASSIGNED_CHAPTER ? "章节待确认" : state.chapter,
      notes: 0,
    });
  $("chapter-filter").innerHTML =
    `<option value="">${state.course ? "全部章节" : "先选择课程"}</option>` +
    options
      .map(
        (item) =>
          `<option value="${esc(item.chapter)}">${esc(item.label)} · ${item.notes} 篇</option>`,
      )
      .join("");
  $("chapter-filter").value = state.chapter;
  $("chapter-filter").disabled = !state.course;
}
function refreshScopeRoute() {
  if (
    state.current &&
    courseNotes().some((note) => note.id === state.current.id)
  ) {
    renderLessons();
    adjacent();
    setRoute(state.current);
  } else if (state.view === "library") showLibrary();
  else showWorkspace();
}
function renderCourses() {
  const symbols = courseSymbols(state.catalog.courses);
  const courses = ["", ...state.catalog.courses];
  $("course-list").innerHTML = courses
    .map(
      (course, i) =>
        `<button type="button" class="course-button${state.course === course ? " active" : ""}" data-course="${esc(course)}" ${state.course === course ? 'aria-current="true"' : ""}><span class="course-symbol" aria-hidden="true">${esc(course ? symbols.get(course) || "课" : "全")}</span><span>${esc(course || "全部课程")}</span><span class="course-count">${state.catalog.notes.filter((n) => !course || n.course === course).length}</span></button>`,
    )
    .join("");
}
function renderLessons() {
  const homework = state.view === "homework";
  if (!homework && document.documentElement.hasAttribute("data-course-homework")) renderCourses();
  document.documentElement.toggleAttribute("data-course-homework", homework);
  if (homework) return;
  renderChapters();
  if (workspace && state.view === "workspace") workspace.render();
  const notes = courseNotes();
  $("lesson-list-label").textContent =
    (state.course || "全部课堂笔记") +
    (state.chapter
      ? " · " +
        (state.chapter === UNASSIGNED_CHAPTER ? "章节待确认" : state.chapter)
      : "") +
    ` · ${notes.length}`;
  $("lesson-list").innerHTML =
    notes
      .map(
        (n) =>
          `<button type="button" class="lesson-button${state.current?.id === n.id ? " active" : ""}" data-note="${n.id}" ${state.current?.id === n.id ? 'aria-current="page"' : ""}><span class="lesson-title">${esc(n.title)}</span><span class="lesson-meta">${esc(String(n.date).slice(5))} · ${esc(state.course ? chapterLabel(n) : n.course)}</span></button>`,
      )
      .join("") ||
    `<p class="empty-list">${esc(sync.error || "当前课程、章节内没有笔记。可以切换筛选条件。")}</p>`;
}
function closeMenu() {
  readingLayout.closeMobile();
}
function citationSection(section) {
  return /^(?:section-\d+|source-\d+|block-b[\da-z]{7}(?:-\d+)?)$/.test(section) ? section : "";
}
function routeFor(note, { section, heading }) {
  const url = scopeRoute();
  url.searchParams.set("note", note.id);
  url.hash = citationSection(section);
  if (heading) url.searchParams.set("heading", heading);
  return url;
}
function setRoute(note, replace = false, target = {}) {
  if (!guideOrigin) history[replace ? "replaceState" : "pushState"](null, "", routeFor(note, target));
}
function showWorkspace({ replace = false, route = true, section = "", assignment = "", questionAnchor = "" } = {}) {
  if (!state.catalog) return;
  const homework = Boolean(section);
  const fromReader = state.view === "reader";
  studyClock.flush();
  saveProgress();
  const flushed = fromReader && route ? Promise.resolve(analytics.flushReading()) : undefined;
  clearTimeout(scrollTimer);
  clearJumpPrefetch();
  closeDrawer();
  closeMenu();
  ai.hide();
  state.epoch++;
  annotations.detach();
  fetchController?.abort();
  state.view = homework ? "homework" : "workspace";
  state.exerciseSection = section;
  window.dispatchEvent(new Event("note-context-change"));
  state.document = null;
  state.current = null;
  state.headings = [];
  library?.attachNote(null);
  $("materials-library").hidden = true;
  const readingHomework = homework && Boolean(assignment);
  $("workspace").hidden = readingHomework;
  $("reader-shell").hidden = !readingHomework;
  $("reader-toc").hidden = !readingHomework;
  $("lesson-content").hidden = readingHomework;
  $("homework-content").hidden = !readingHomework;
  $("workspace-timeline").hidden = homework;
  $("lesson-overview").hidden = homework;
  $("homework-list").hidden = !homework;
  $("homework-overview").hidden = !homework;
  $("timeline-heading").hidden = Boolean(state.course) || homework;
  $("course-sections").hidden = !state.course && !homework;
  const url = scopeRoute();
  $("course-notes-link").href = url;
  $("course-homework-link").href = homeworkUrl(state.course);
  $("course-exams-link").href = homeworkUrl(state.course, "", "past-papers");
  $("course-sections").querySelectorAll("a").forEach(link => {
    if (link.dataset.courseSection === (section || "notes")) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (homework) {
    url.searchParams.set("view", section);
    if (assignment) url.searchParams.set("assignment", assignment);
    if (assignment && /^#question-[a-f0-9]{32}$/.test(questionAnchor)) url.hash = questionAnchor;
  }
  $("reading-progress").style.width = "0";
  if (route && !guideOrigin) history[replace ? "replaceState" : "pushState"](null, "", url);
  document.title =
    (state.course ? state.course + " · " : "") + "复习工作台 · Sharing Notes";
  renderLessons();
  $("workspace").setAttribute("aria-busy", "false");
  if (homework) void showHomeworkContent(assignment, url.hash, section);
  else if (route) void workspace?.loadReadingTime(flushed);
  window.scrollTo({ top: 0, behavior: "instant" });
}

async function showHomeworkContent(assignment, questionAnchor, section) {
  const epoch = state.epoch;
  const course = state.course;
  const listUrl = homeworkUrl(course, "", section);
  const exams = section === "past-papers";
  const label = exams ? "往年试卷" : "课后作业";
  const title = course || "全部课程";
  document.title = title + " · " + label + " · 一起复习";
  $("workspace-title").textContent = title;
  $("workspace-description").hidden = true;
  $("homework-overview").replaceChildren();
  const target = $(assignment ? "homework-body" : "homework-list");
  target.textContent = "正在读取" + label + "…";
  $("lesson-list-label").textContent = exams ? "试卷列表" : "作业章节";
  $("lesson-list").replaceChildren();
  if (assignment) {
    $("reader-shell").setAttribute("aria-busy", "true");
    $("homework-course").textContent = course;
    $("homework-title").textContent = assignment;
    $("homework-meta").textContent = "";
    $("homework-back").href = listUrl;
    $("homework-back").dataset.courseSection = section;
    $("homework-back").title = exams ? "返回试卷列表" : "返回作业列表";
    $("homework-back").setAttribute("aria-label", $("homework-back").title);
    $("toc").replaceChildren();
    $("toc-count").textContent = "";
  }
  try {
    const rows = await loadHomework(section);
    if (epoch !== state.epoch) return;
    renderHomework(rows, course, assignment, section);
    if (assignment) {
      document.title = assignment + " · " + course + " · 一起复习";
      $("reader-shell").setAttribute("aria-busy", "false");
      state.headings = [...target.querySelectorAll(".homework-question > h2")];
      activeHeading = "";
      measureHeadings();
      updateScroll();
      if (!window.katex) $("katex-lib").addEventListener("load", () => hydrateMath(target), {once:true});
      if (questionAnchor) {
        const question = document.getElementById(questionAnchor.slice(1));
        if (question && target.contains(question)) question.scrollIntoView({behavior:"instant", block:"start"});
      }
    }
  } catch {
    if (epoch !== state.epoch) return;
    target.textContent = label + "暂时无法读取。";
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "quiet-button";
    retry.textContent = "重新加载";
    retry.onclick = () => showHomeworkContent(assignment, questionAnchor, section);
    target.append(retry);
    if (assignment) $("reader-shell").setAttribute("aria-busy", "false");
  }
}

document.addEventListener("click", event => {
  const link = event.target.closest("a[data-course-section]");
  if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (link.getAttribute("aria-current") === "page") return;
  const params = new URL(link.href).searchParams;
  restoreScope(params);
  renderCourses();
  showWorkspace({section: exerciseSection(params), assignment: params.get("assignment") || ""});
  if (!link.closest(".sidebar")) {
    const title = params.has("assignment") ? $("homework-title") : $("workspace-title");
    title.tabIndex = -1;
    title.focus({preventScroll:true});
  }
});
$("homework-toc").onclick = () => readingLayout.openToc();
$("homework-smaller").onclick = () => setSize(prefs.size - 1);
$("homework-larger").onclick = () => setSize(prefs.size + 1);

// The homepage AI chat is a page of its own, beside the workspace and library.
// Headings are cited by text; numbering and spacing may differ.
function findHeading(heading) {
  const key = (text) => text.replace(/\s+/g, "").replace(/^[\d.、]+/, "");
  const want = key(heading);
  if (!want) return null;
  let partial;
  for (const h of state.headings) {
    if (h.closest("[hidden]")) continue;
    const text = key(h.textContent);
    if (text === want) return h;
    if (!partial && (text.includes(want) || (text.length >= 2 && want.includes(text)))) partial = h;
  }
  return partial;
}

function citationNode(section, heading) {
  const block = /^block-(b[\da-z]{7}(?:-\d+)?)$/.exec(section)?.[1];
  const target = block && $("note-body").querySelector(`[data-block-id="${block}"]`);
  return target && !target.closest("[hidden]") ? target : heading ? findHeading(heading) : null;
}

function highlightCitation(node) {
  $("note-body").querySelector(".ai-cited-passage")?.classList.remove("ai-cited-passage");
  node.classList.add("ai-cited-passage");
  scrollToCitation(node);
  setTimeout(() => node.classList.remove("ai-cited-passage"), 1800);
}

function showAIPage({ replace = false } = {}) {
  showWorkspace({ route: false });
  state.view = "ai";
  $("workspace").hidden = true;
  const url = scopeRoute();
  url.searchParams.set("view", "ai");
  if (!guideOrigin) history[replace ? "replaceState" : "pushState"](null, "", url);
  document.title = "AI 提问 · Sharing Notes";
  ai.showPage();
}
function showLibrary({ replace = false } = {}) {
  showWorkspace({ route: false });
  state.view = "library";
  window.dispatchEvent(new Event("note-context-change"));
  $("workspace").hidden = true;
  $("materials-library").hidden = false;
  const url = scopeRoute();
  url.searchParams.set("view", "library");
  if (!guideOrigin) history[replace ? "replaceState" : "pushState"](null, "", url);
  document.title = "课程资料库 · Sharing Notes";
  library?.render();
}
function collectHeadings() {
  state.headings = [...$("note-body").querySelectorAll("h1,h2,h3,h4,h5,h6")];
  for (const [i, h] of state.headings.entries()) h.id = "section-" + (i + 1);
  const toc = state.headings.filter((h) => !h.hidden && Number(h.tagName.slice(1)) <= 3);
  $("toc").replaceChildren();
  for (const h of toc) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.anchor = h.id;
    button.dataset.depth = h.tagName.slice(1);
    const label = h.cloneNode(true);
    for (const m of label.querySelectorAll(".katex-mathml,.ppt-jump"))
      m.remove();
    button.textContent = label.textContent;
    button.title = label.textContent;
    $("toc").append(button);
  }
  $("toc-count").textContent = toc.length;
}
function adjacent() {
  if (!state.current) return;
  const notes = scopedNotes(state.catalog.notes, {
    ...scopeOptions(),
    sort: "oldest",
  });
  const at = notes.findIndex((note) => note.id === state.current.id);
  const items =
    at < 0
      ? []
      : [
          at > 0 ? { note: notes[at - 1], label: "上一课", dir: "prev" } : null,
          at < notes.length - 1
            ? { note: notes[at + 1], label: "下一课", dir: "next" }
            : null,
        ].filter(Boolean);
  const arrow =
    '<svg class="ui-icon notion-icon adjacent-note-arrow" aria-hidden="true" focusable="false"><use href="./vendor/notion-icons/sprite.svg#arrow-right"/></svg>';
  $("adjacent-notes").innerHTML = items
    .map(({ note, label, dir }) => {
      const chapter = chapterLabel(note);
      const cue =
        dir === "prev"
          ? `<span class="adjacent-note-dir">${arrow}<span>${label}</span></span>`
          : `<span class="adjacent-note-dir"><span>${label}</span>${arrow}</span>`;
      const date = note.date
        ? `<span class="adjacent-note-date">${esc(note.date)}</span>`
        : "";
      const top =
        dir === "prev"
          ? `<span class="adjacent-note-top">${cue}${date}</span>`
          : `<span class="adjacent-note-top">${date}${cue}</span>`;
      return `<button class="adjacent-note" type="button" data-note="${note.id}" data-direction="${dir}">${top}<strong class="adjacent-note-title">${esc(note.title)}</strong>${chapter ? `<small class="chapter-subtitle">${esc(chapter)}</small>` : ""}</button>`;
    })
    .join("");
}
async function loadNote(
  id,
  { replace = false, section = "", query = "", restore = true, annotation = "", heading = "" } = {},
) {
  studyClock.flush();
  saveProgress();
  const meta = scopedNotes(state.catalog.notes, {
    ...scopeOptions(),
  }).find((n) => n.id === id);
  if (!meta) {
    showWorkspace({ replace: true });
    toast("未找到这篇笔记，或它不在当前筛选范围内。");
    return;
  }
  clearTimeout(scrollTimer);
  clearJumpPrefetch();
  state.restoring = true;
  state.citationScroll = null;
  const epoch = ++state.epoch;
  annotations.detach();
  fetchController?.abort();
  fetchController = new AbortController();
  closeMenu();
  closeDrawer();
  if (!ai.openingNote) ai.hidePage();
  library?.attachNote(null);
  state.view = "reader";
  $("lesson-content").hidden = false;
  $("homework-content").hidden = true;
  $("materials-library").hidden = true;
  $("workspace").hidden = true;
  $("reader-shell").hidden = false;
  $("reader-toc").hidden = false;
  state.current = meta;
  state.document = null;
  renderLessons();
  $("reader-shell").setAttribute("aria-busy", "true");
  $("note-title").textContent = meta.title;
  $("note-chapter").textContent = chapterLabel(meta);
  $("note-course").textContent = meta.course;
  $("note-meta").replaceChildren();
  $("note-body").replaceChildren();
  $("toc").replaceChildren();
  $("load-error").hidden = true;
  $("note-end").hidden = true;
  $("adjacent-notes").replaceChildren();
  $("reading-progress").style.width = "0";
  setRoute(meta, replace, { section, heading });
  try {
    if (!safeNoteFile(meta.file)) throw new Error("这篇笔记的发布路径无效");
    let doc = state.cache.get(meta.file);
    if (!doc) {
      doc = await json("./data/" + meta.file, {
        signal: fetchController.signal,
      });
      if (doc.id !== meta.id || doc.version !== meta.version)
        throw new Error("笔记版本与目录不一致，请刷新页面");
      state.cache.set(meta.file, doc);
      if (state.cache.size > 4)
        state.cache.delete(state.cache.keys().next().value);
    }
    if (epoch !== state.epoch) return;
    state.document = doc;
    library?.attachNote(meta);
    $("note-meta").innerHTML =
      `<span>${esc(meta.date)}</span><span>${Math.round(meta.wordCount / 100) / 10} 千字</span><span>约 ${Math.max(1, Math.ceil(meta.wordCount / 550))} 分钟</span>${meta.imageCount ? `<span>${meta.imageCount} 幅配图</span>` : ""}`;
    $("open-sources").textContent = `课堂原文 · ${doc.sources.length}`;
    const anchorModel = await renderMarkdownInto(
      $("note-body"),
      doc.markdown,
      doc.images || [],
      () => epoch === state.epoch,
      { sourceIds: (doc.sources || []).map((source) => source.id) },
    );
    if (epoch !== state.epoch) return;
    window.dispatchEvent(new Event("note-context-change"));
    unlinkUnresolvedCitations($("note-body"), doc.sources);
    const first = $("note-body").firstElementChild;
    if (first?.tagName === "H1" && isLessonPlaceholder(first.textContent, meta.course)) {
      first.hidden = true;
      const metadata = first.nextElementSibling;
      if (metadata?.tagName === "P" && /^课程\s*[:：].+?课次\s*[:：]/s.test(metadata.textContent.trim()))
        metadata.hidden = true;
    }
    collectHeadings();
    measureHeadings();
    activeHeading = "";
    void addPageLinks(meta, doc, epoch);
    if (epoch !== state.epoch) return;
    adjacent();
    $("note-end").hidden = false;
    document.title = meta.title + " · 一起复习";
    if (!guideOrigin) {
      analytics.track("note_open", id);
      prefs.lastNote = id;
      savePrefs();
    }
    $("reader-shell").setAttribute("aria-busy", "false");
    await document.fonts.ready;
    if (epoch !== state.epoch) return;
    const resolveChapter = chapterResolver(state.catalog.notes, meta.course);
    const chapterTitle = state.chapter && Object.entries(doc.chapter_sections || {})
      .find(([label]) => resolveChapter(label) === state.chapter)?.[1];
    const chapterHeading = chapterTitle
      ? state.headings.find(node => node.textContent.trim().startsWith(chapterTitle))
      : null;
    const sectionHeading = document.getElementById(section);
    const target = sectionHeading && !sectionHeading.closest("[hidden]")
      ? sectionHeading
      : null;
    const cited = citationNode(section, heading);
    if (section.startsWith("source-")) {
      openDrawer("source", section.slice(7));
    } else if (cited) {
      highlightCitation(cited);
    } else if (section) {
      if (target)
        target.scrollIntoView({ behavior: "instant", block: "start" });
      else window.scrollTo(0, 0);
    } else if (chapterHeading) {
      chapterHeading.scrollIntoView({ behavior: "instant", block: "start" });
    } else if ((restore || heading) && !annotation && !guideOrigin) {
      await restoreReadingPosition(meta, $("note-body"));
      if (epoch !== state.epoch) return;
    } else window.scrollTo({ top: 0, behavior: "instant" });
    if (
      query &&
      !section.startsWith("source-") &&
      !target && !cited
    ) {
      const terms = queryTerms(query);
      if (terms.length) {
        const walker = document.createTreeWalker(
          $("note-body"),
          NodeFilter.SHOW_TEXT,
        );
        let node;
        while ((node = walker.nextNode())) {
          if (node.parentElement.closest("[hidden], .katex-mathml")) continue;
          const text = compact(node.textContent);
          if (terms.some((term) => text.includes(term))) {
            node.parentElement.scrollIntoView({
              behavior: "instant",
              block: "center",
            });
            break;
          }
        }
      }
    }
    await new Promise(requestAnimationFrame);
    if (epoch !== state.epoch) return;
    if (heading) setRoute(meta, true, { section });
    state.restoring = false;
    updateScroll();
    // After the scroll restore, so a deep-linked annotation wins.
    if (anchorModel)
      annotations.attach(meta, doc, { ...anchorModel, noteId: meta.id, version: doc.version }, { openId: annotation, restoreScroll: restore && !section && !heading && !query && !chapterHeading && !guideOrigin });
    siteGuide.noteLoaded();
    // Guests are reminded on every note they open; they may close it and read on.
  } catch (error) {
    if (error.name === "AbortError" || epoch !== state.epoch) return;
    state.restoring = false;
    $("reader-shell").setAttribute("aria-busy", "false");
    $("load-error").hidden = false;
    $("load-error").textContent = error.message + "。";
    const refreshCatalog = error.status === 404;
    const button = document.createElement("button");
    button.textContent = refreshCatalog ? "刷新并重试" : "重试";
    button.type = "button";
    button.onclick = refreshCatalog
      ? () => location.reload()
      : () => loadNote(id, { replace: true });
    $("load-error").append(button);
  }
}
// "↗ PPT 第N页": optional data/page-links.json, matched by note version and heading text.
const pageLinks = createPageLinksLoader((...args) => fetch(...args));
function viewerHref(t) {
  const q = new URLSearchParams({
    v: "12",
    pdf: t.pdf,
    page: String(t.viewer_page_start || t.page_start),
    label: String(t.page_start),
    labelEnd: String(t.page_end || t.page_start),
  });
  if (t.viewer_page_end) q.set("end", String(t.viewer_page_end));
  if (/^[a-f0-9]{64}$/.test(t.sha256 || "")) q.set("sha", t.sha256);
  const pdf = state.resources?.pdfs?.find((p) => p.id === t.pdf);
  if (pdf?.pages) q.set("n", String(pdf.pages));
  if (typeof pdf?.pageImages === "boolean") q.set("images", pdf.pageImages ? "1" : "0");
  if (pdfCoverPages(pdf) || (!pdf && t.viewer_page_start === t.page_start + 1)) q.set("cover", "1");
  return "./pdf-viewer.html?" + q;
}
async function addPageLinks(meta, doc, epoch) {
  const body = $("note-body");
  body.dataset.pptLinks = "pending";
  let data = await pageLinks();
  if (epoch !== state.epoch) return;
  let entry = data?.enabled && data.notes?.[meta.id];
  if (data?.enabled && (!entry || entry.version !== doc.version)) {
    data = await pageLinks({ refresh: true });
    if (epoch !== state.epoch) return;
    entry = data?.enabled && data.notes?.[meta.id];
  }
  if (!entry || entry.version !== doc.version) {
    body.dataset.pptLinks = "off";
    return;
  }
  if (!state.resources) await resourcesReady;
  if (epoch !== state.epoch) return;
  const texts = headingTexts(lexMarkdown(doc.markdown));
  if (texts.length !== state.headings.length) {
    body.dataset.pptLinks = "mismatch";
    return;
  }
  for (const s of entry.sections) {
    const h = state.headings[s.index];
    if (!h || texts[s.index] !== s.heading || h.querySelector(".ppt-jump"))
      continue;
    const jump = pptJump(
      document,
      { targets: s.targets.map((t) => ({ ...t, source_name: t.title })) },
      viewerHref,
    );
    if (jump) {
      h._pptTargets = s.targets;
      h.append(jump);
      watchJump(jump, s.targets[0]);
    }
  }
  body.dataset.pptLinks = "ready";
}
// Warm the exact navigation URL and two small previews at a time. Full page
// images still require a deliberate hover; an immediate click cancels it.
const HOVER_DWELL_MS = 700;
function prefetchTarget(t) {
  // Courseware pages need an account; guests never warm them.
  if (state.resources?.pdfs?.find((p) => p.id === t.pdf)?.pageImages !== true) return null;
  if (!/^[a-f0-9]{64}$/.test(t.sha256 || "")) return null;
  const base = "./data/pages/" + t.sha256 + "/",
    page = t.viewer_page_start || t.page_start;
  return {
    viewer: viewerHref(t),
    manifest: base + "manifest.json?cache=private",
    thumb: base + "t" + page + ".webp?cache=private",
    full: base + page + ".webp?cache=private",
  };
}
const watchedJumps = new Set();
function clearJumpPrefetch() {
  for (const jump of watchedJumps) {
    jump._pptStop?.();
    jumpObserver?.unobserve(jump);
  }
  watchedJumps.clear();
}
const jumpObserver =
  "IntersectionObserver" in window
    ? new IntersectionObserver(
        (es) => {
          for (const e of es) {
            const target = prefetchTarget(e.target._pptTarget);
            if (!target) continue;
            if (e.isIntersecting) viewerPrefetch.warm(target);
            else viewerPrefetch.cancel(target);
          }
        },
        { rootMargin: "200px 0px" },
      )
    : null;
function watchJump(jump, t) {
  watchedJumps.add(jump);
  jump._pptTarget = t;
  jumpObserver?.observe(jump);
  let timer = 0;
  const start = () => {
    if (timer) return;
    timer = setTimeout(() => {
      timer = 0;
      const target = prefetchTarget(t);
      if (target) viewerPrefetch.warm(target, true);
    }, HOVER_DWELL_MS);
  };
  const stop = () => {
    clearTimeout(timer);
    timer = 0;
    const target = prefetchTarget(t);
    if (target) viewerPrefetch.cancel(target);
  };
  jump._pptStop = stop;
  jump.addEventListener("pointerenter", start);
  jump.addEventListener("pointerleave", stop);
  jump.addEventListener("focusin", start);
  jump.addEventListener("focusout", stop);
  jump.addEventListener("click", stop, true);
}
let headingOffsets = [],
  activeHeading = "";
const headingObserver = new ResizeObserver(() => {
  measureHeadings();
});
headingObserver.observe($("note-body"));
headingObserver.observe($("homework-body"));
window.addEventListener("resize", measureHeadings);
function measureHeadings() {
  headingOffsets = state.headings.filter((h) => !h.hidden && Number(h.tagName.slice(1)) <= 3)
    .map((h) => ({ id: h.id, top: h.getBoundingClientRect().top + window.scrollY }));
}
function updateScroll() {
  const homework = state.view === "homework" && !$("homework-content").hidden;
  if (!homework && (state.view !== "reader" || !state.document || state.restoring)) return;
  const atCitation = state.citationScroll === window.scrollY;
  if (!atCitation) state.citationScroll = null;
  const progress = readingPercent($(homework ? "homework-body" : "note-body"));
  $("reading-progress").style.width = progress + "%";
  if (!homework && !guideOrigin && !atCitation) analytics.progress(state.current.id, progress);
  let low = 0,
    high = headingOffsets.length - 1,
    index = 0;
  while (low <= high) {
    const mid = (low + high) >> 1;
    if (headingOffsets[mid].top < window.scrollY + 165) {
      index = mid;
      low = mid + 1;
    } else high = mid - 1;
  }
  const selected = headingOffsets[index]?.id;
  if (selected !== activeHeading) {
    $("toc").querySelector(".active")?.classList.remove("active");
    for (const button of $("toc").children)
      if (button.dataset.anchor === selected) {
        button.classList.add("active");
        break;
      }
    activeHeading = selected;
  }
  clearTimeout(scrollTimer);
  if (!homework && !atCitation) scrollTimer = setTimeout(saveProgress, 450);
}
function openDrawer(mode, sourceId = "") {
  if (!state.document) return;
  readingLayout.closeToc();
  if (mode === "source" && state.current)
    analytics.track("transcript", state.current.id);
  const drawer = $("drawer"), backdrop = $("drawer-backdrop");
  const opening = drawer.hidden;
  if (!drawer.contains(document.activeElement)) state.drawerOpener = document.activeElement;
  const sourceMode = mode !== "personal";
  if (opening) {
    drawer.inert = backdrop.inert = false;
    drawer.hidden = backdrop.hidden = false;
    $("close-drawer").focus({ preventScroll: true });
  }
  $("drawer-title").textContent =
    mode === "toc" ? "本篇目录" : sourceMode ? "课堂原文" : "我的标注";
  $("drawer-context").textContent = state.current.title;
  $("source-list").hidden = !sourceMode;
  $("personal-panel").hidden = sourceMode;
  if (mode === "toc") {
    $("source-list").replaceChildren();
    for (const heading of state.headings.filter(
      (h) => !h.hidden && Number(h.tagName.slice(1)) <= 3,
    )) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "drawer-toc-button";
      const label = heading.cloneNode(true);
      for (const m of label.querySelectorAll(".katex-mathml,.ppt-jump"))
        m.remove();
      button.textContent = label.textContent;
      button.onclick = () => {
        closeDrawer();
        heading.scrollIntoView({ behavior: readerScroll(), block: "start" });
      };
      $("source-list").append(button);
    }
    return;
  }
  if (sourceMode) {
    $("source-list").replaceChildren();
    const note = state.document;
    for (const source of note.sources) {
      const card = document.createElement("details");
      card.className = "source-card";
      card.dataset.source = source.id;
      const summary = document.createElement("summary");
      summary.textContent = `原文 S${source.id} · ${stamp(source.start)}–${stamp(source.end)}`;
      const text = document.createElement("div");
      text.className = "source-text markdown-body";
      card.append(summary, text);
      $("source-list").append(card);
      card.addEventListener("toggle", async () => {
        if (!card.open || text.dataset.loaded) return;
        text.replaceChildren(loadingIndicator("读取原文"));
        try {
          await revealSource(note, source);
          text.innerHTML = renderMarkdown(source.text);
          text.dataset.loaded = "1";
        } catch {
          text.textContent = "读取失败，收起后重试";
        }
      });
    }
    if (!state.document.sources.length)
      $("source-list").innerHTML =
        '<p class="empty-list">这篇笔记尚未包含可发布的文字来源。</p>';
    if (sourceId) {
      const ids = new Set(Array.isArray(sourceId) ? sourceId : [sourceId]);
      const matches = [...$("source-list").children].filter((node) => ids.has(node.dataset.source));
      if (matches.length) {
        for (const match of matches) {
          match.classList.add("active");
          match.open = true;
        }
        requestAnimationFrame(() =>
          matches[0].scrollIntoView({ behavior: "instant", block: "start" }),
        );
      } else toast("这条引用未包含在当前发布快照中，没有跳转到其他段落。");
    }
  } else {
    $("personal-note").value =
      sync.get("annotation", state.current.id)?.text || "";
    $("personal-status").textContent = sync.state;
    renderConflicts();
    $("personal-note").focus();
  }
}
const PERSONAL_NOTE_LIMIT = 100000;
function flushPersonal() {
  if (!state.current || $("drawer").hidden || $("personal-panel").hidden)
    return;
  clearTimeout(saveTimer);
  if ($("personal-note").value.length > PERSONAL_NOTE_LIMIT) {
    $("personal-status").textContent =
      "标注超过 10 万字，这次改动没有保存，删减后会自动保存";
    return;
  }
  try {
    if (
      sync.get("annotation", state.current.id)?.text !==
      $("personal-note").value
    )
      sync.put("annotation", state.current.id, {
        text: $("personal-note").value,
      });
    $("personal-status").textContent = sync.state;
  } catch {
    $("personal-status").textContent = "重试";
  }
}
function closeDrawer() {
  const drawer = $("drawer"), backdrop = $("drawer-backdrop");
  if (!drawer.hidden) {
    flushPersonal();
    drawer.inert = backdrop.inert = true;
    drawer.hidden = backdrop.hidden = true;
    state.drawerOpener?.focus?.({ preventScroll: true });
  }
}
async function loadIndex() {
  if (state.searchIndex) return state.searchIndex;
  if (!state.indexPromise)
    state.indexPromise = json("./data/search-notes.json")
      .then((index) => {
        state.searchIndex = index;
        return index;
      })
      .catch((error) => {
        state.indexPromise = null;
        throw error;
      });
  return state.indexPromise;
}
let sourceIndexPromise;
let serverSearchUnavailable = false;
let searchController = null;
const SERVER_SEARCH_LIMIT = 20;
async function loadSourceIndex() {
  return (sourceIndexPromise ??= json("./data/search-sources.json")
    .then(revealIndex)
    .catch((error) => {
      sourceIndexPromise = null;
      throw error;
    }));
}
function buildServerSearchParams(query, includeSources, offset = 0) {
  const params = new URLSearchParams({
    q: query,
    sources: includeSources ? "1" : "0",
    limit: String(SERVER_SEARCH_LIMIT),
  });
  if (state.course) params.set("course", state.course);
  if (state.chapter) params.set("chapter", state.chapter);
  if (offset > 0) params.set("offset", String(offset));
  return params;
}
function noteOptionsForHit(hit, query) {
  if (hit.kind === "source" && hit.source_id)
    return { section: "source-" + hit.source_id, query };
  if (hit.kind !== "source") {
    if (hit.section_id) return { section: hit.section_id, query };
    if (hit.section) return { heading: hit.section, query };
  }
  return { query };
}
function renderServerGroupHtml(noteResult, query, flatHits) {
  const rawHits = noteResult.hits?.length
    ? noteResult.hits
    : [{
        kind: "note",
        section: "",
        section_id: "",
        text: noteResult.excerpt || noteResult.abstract || noteResult.title || "",
      }];
  const rows = rawHits.map((hit) => {
    const kind = hit.kind === "source" ? "source" : "note";
    const idx = flatHits.length;
    flatHits.push({
      noteId: noteResult.id,
      kind,
      source_id: hit.source_id || "",
      section_id: hit.section_id || "",
      section: hit.section || "",
    });
    const kindLabel = kind === "source" ? "课堂原文" : "笔记正文";
    const headingHtml = hit.section ? " · " + highlightedHtml(hit.section, query) : "";
    const textHtml = highlightedHtml(snippet(hit.text || "", query), query);
    return `<button class="search-result" type="button" data-kind="${kind}" data-result="${idx}"><small>${kindLabel}${headingHtml}</small><p>${textHtml}</p></button>`;
  }).join("");
  return `<details class="search-group"><summary><strong>${highlightedHtml(noteResult.title, query)}</strong><small>${esc(noteResult.course)} · ${esc(noteResult.date)} · ${rawHits.length} 处匹配</small></summary>${rows}</details>`;
}
function appendServerPage(data, session) {
  const parts = [];
  for (const noteResult of (data.results || [])) {
    if (!noteResult?.id || session.noteIds.has(noteResult.id)) continue;
    session.noteIds.add(noteResult.id);
    parts.push(renderServerGroupHtml(noteResult, session.query, session.flatHits));
  }
  if (Number.isFinite(data.total)) session.total = data.total;
  if (data.next_offset != null)
    parts.push(`<button type="button" class="search-more quiet-button" data-next-offset="${Number(data.next_offset)}">显示更多结果</button>`);
  return parts.join("");
}
function updateServerSearchStatus(session) {
  const loadedNotes = session.noteIds.size;
  const totalHits = session.flatHits.length;
  const totalNotes = Number.isFinite(session.total) ? session.total : loadedNotes;
  const scopePrefix = `${state.course || "全部课程"}${state.chapter ? " · " + (state.chapter === UNASSIGNED_CHAPTER ? "章节待确认" : state.chapter) : ""}`;
  const noteSummary = totalNotes > loadedNotes
    ? `显示前 ${loadedNotes} / 共 ${totalNotes} 篇笔记`
    : `${loadedNotes} 篇笔记`;
  $("search-status").textContent =
    `${scopePrefix} · ${noteSummary}，${totalHits} 处匹配${session.partial ? "（未找到同时匹配的段落，已显示部分关键词匹配）" : ""}`;
}
async function loadMoreServerResults(button, session) {
  if (session.epoch !== state.searchEpoch || !$("search-dialog").open || button.disabled) return;
  const nextOffset = Number(button.dataset.nextOffset);
  if (!Number.isFinite(nextOffset) || nextOffset < 0) return;
  button.disabled = true;
  button.textContent = "加载中...";
  searchController?.abort();
  const controller = new AbortController();
  searchController = controller;
  try {
    const params = buildServerSearchParams(session.query, session.includeSources, nextOffset);
    const apiResponse = await fetch(`/sharingnotes/api/search?${params}`, {
      signal: controller.signal,
      credentials: "same-origin",
    });
    if (session.epoch !== state.searchEpoch || !$("search-dialog").open) return;
    if (!apiResponse.ok) throw new Error("load_more_failed");
    const data = await apiResponse.json();
    if (session.epoch !== state.searchEpoch || !$("search-dialog").open) return;
    if (data?.error) throw new Error(data.error);
    const html = appendServerPage(data, session);
    const wasFocused = document.activeElement === button;
    const previousGroup = button.previousElementSibling;
    button.remove();
    if (html) $("search-results").insertAdjacentHTML("beforeend", html);
    updateServerSearchStatus(session);
    if (wasFocused)
      (previousGroup?.nextElementSibling?.querySelector("summary") || $("search-input")).focus({ preventScroll: true });
  } catch (error) {
    if (error?.name === "AbortError") return;
    if (session.epoch === state.searchEpoch && button.isConnected) {
      button.disabled = false;
      button.textContent = "显示更多结果";
    }
  } finally {
    if (searchController === controller) searchController = null;
  }
}
async function runSearch({ openFirst = false } = {}) {
  clearTimeout(searchTimer);
  searchController?.abort();
  searchController = null;
  const epoch = ++state.searchEpoch;
  const query = $("search-input").value.trim();
  $("search-results").replaceChildren();
  if (!query) {
    $("search-status").textContent = "输入关键词开始搜索，按 Esc 返回阅读。";
    return;
  }
  $("search-status").replaceChildren(loadingIndicator("搜索中..."));
  try {
    const includeSources = $("search-sources").checked;
    if (!serverSearchUnavailable) {
      const controller = new AbortController();
      searchController = controller;
      const params = buildServerSearchParams(query, includeSources);
      try {
        const apiResponse = await fetch(`/sharingnotes/api/search?${params}`, {
          signal: controller.signal,
          credentials: "same-origin",
        });
        if (epoch !== state.searchEpoch || !$("search-dialog").open) return;
        if (apiResponse.ok) {
          const data = await apiResponse.json();
          if (epoch !== state.searchEpoch || !$("search-dialog").open) return;
          if (!data?.error) {
            renderServerResults(data, { query, includeSources, epoch });
            if (openFirst) $("search-results").querySelector("[data-result]")?.click();
            return;
          }
          if (data.error === "search_unavailable") serverSearchUnavailable = true;
        } else if (apiResponse.status === 404) {
          serverSearchUnavailable = true;
        } else if (apiResponse.status === 503) {
          const data = await apiResponse.json().catch(() => null);
          if (epoch !== state.searchEpoch || !$("search-dialog").open) return;
          if (data?.error === "search_unavailable") serverSearchUnavailable = true;
        }
      } catch (error) {
        if (error?.name === "AbortError") return;
      } finally {
        if (searchController === controller) searchController = null;
      }
      if (epoch !== state.searchEpoch || !$("search-dialog").open) return;
    }
    // Local search fallback
    const [notes, sources] = await Promise.all([
      loadIndex(),
      includeSources ? loadSourceIndex().catch(() => null) : null,
    ]);
    if (epoch !== state.searchEpoch || !$("search-dialog").open) return;
    const results = searchText(sources ? [...notes, ...sources] : notes, query, state.catalog.notes, {
      ...scopeOptions(),
      includeSources,
    });
    const groups = new Map();
    for (const [i, result] of results.entries()) {
      if (!groups.has(result.note)) groups.set(result.note, []);
      groups.get(result.note).push({ result, i });
    }
    const partial = results.length && results[0].matchedTerms < queryTerms(query).length;
    $("search-status").textContent =
      `${state.course || "全部课程"}${state.chapter ? " · " + (state.chapter === UNASSIGNED_CHAPTER ? "章节待确认" : state.chapter) : ""} · ${groups.size} 篇笔记，${results.length === 70 ? "显示前 70 处" : results.length + " 处匹配"}${partial ? "（未找到同时匹配的段落，已显示部分关键词匹配）" : ""}${includeSources && !sources ? "（课堂原文暂不可搜索）" : ""}`;
    $("search-results").innerHTML =
      [...groups.values()].map((hits) => {
        const { result: note } = hits[0];
        const rows = hits.map(({ result: r, i }) =>
          `<button class="search-result" type="button" data-kind="${r.kind}" data-result="${i}"><small>${r.kind === "source" ? "课堂原文" : "笔记正文"}${r.heading ? " · " + highlightedHtml(r.heading, query) : ""}</small><p>${highlightedHtml(snippet(r.text, query), query)}</p></button>`).join("");
        return `<details class="search-group"><summary><strong>${highlightedHtml(note.title, query)}</strong><small>${esc(note.course)} · ${esc(note.date)} · ${hits.length} 处匹配</small></summary>${rows}</details>`;
      }).join("") ||
      `<p class="empty-list">没有匹配的文字。可以缩短关键词${includeSources ? "" : "，或勾选“同时搜索课堂原文”"}。</p>`;
    $("search-results").onclick = (event) => {
      const button = event.target.closest("[data-result]");
      if (!button) return;
      const result = results[Number(button.dataset.result)];
      if (!result) return;
      $("search-dialog").close();
      loadNote(result.note, { section: result.section, query });
    };
    if (openFirst) $("search-results").querySelector("[data-result]")?.click();
  } catch (error) {
    if (epoch === state.searchEpoch)
      $("search-status").textContent = error.message + "，可以再次输入重试。";
  }
}
function renderServerResults(data, { query, includeSources, epoch }) {
  if (epoch !== state.searchEpoch) return;
  const results = Array.isArray(data.results) ? data.results : [];
  const firstNote = results[0];
  const termCount = Array.isArray(data.query_terms) ? data.query_terms.length : queryTerms(query).length;
  const partial = Boolean(
    firstNote && (
      (Array.isArray(firstNote.matched) && firstNote.matched.length < termCount) ||
      firstNote.partial?.length ||
      firstNote.missing?.length
    )
  );
  const session = {
    epoch,
    query,
    includeSources,
    noteIds: new Set(),
    flatHits: [],
    total: Number.isFinite(data.total) ? data.total : results.length,
    partial,
  };
  const html = appendServerPage(data, session);
  updateServerSearchStatus(session);
  $("search-results").innerHTML =
    html ||
    `<p class="empty-list">没有匹配的文字。可以缩短关键词${includeSources ? "" : "，或勾选“同时搜索课堂原文”"}。</p>`;
  $("search-results").onclick = (event) => {
    const moreButton = event.target.closest(".search-more");
    if (moreButton) {
      void loadMoreServerResults(moreButton, session);
      return;
    }
    const button = event.target.closest("[data-result]");
    if (!button) return;
    const hit = session.flatHits[Number(button.dataset.result)];
    if (!hit) return;
    $("search-dialog").close();
    loadNote(hit.noteId, noteOptionsForHit(hit, query));
  };
}
function openSearch() {
  if (!state.catalog) return;
  analytics.track("search");
  $("search-dialog").showModal();
  $("search-input").focus();
  void runSearch();
}
$("course-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-course]");
  if (!button) return;
  state.course = button.dataset.course;
  state.chapter = "";
  renderCourses();
  if (state.view === "homework") showWorkspace({section:state.exerciseSection});
  else if (state.view === "library") showLibrary();
  else showWorkspace();
});
$("chapter-filter").addEventListener("change", (event) => {
  state.chapter = event.target.value;
  if (state.view === "library") showLibrary();
  else showWorkspace();
});
for (const id of ["lesson-list", "adjacent-notes"])
  $(id).addEventListener("click", (event) => {
    const button = event.target.closest("[data-note]");
    if (button) loadNote(button.dataset.note);
  });
$("sort-order").addEventListener("change", (event) => {
  if (!state.catalog) return;
  state.sort = event.target.value;
  refreshScopeRoute();
});
$("nav-backdrop").onclick = closeMenu;
$("theme-button").addEventListener("click", () => {
  setTheme(window.sharingNotesTheme.next());
});
$("font-smaller").onclick = () => setSize(prefs.size - 1);
$("font-larger").onclick = () => setSize(prefs.size + 1);
$("toc").addEventListener("click", (event) => {
  const button = event.target.closest("[data-anchor]");
  if (button) {
    document.getElementById(button.dataset.anchor)?.scrollIntoView({ behavior: readerScroll(), block: "start" });
    readingLayout.closeToc();
  }
});
$("back-top").onclick = () => window.scrollTo({ top: 0, behavior: readerScroll() });
$("note-body").addEventListener("click", (event) => {
  const image = event.target.closest("img.note-image");
  if (image) {
    openImage(image);
    return;
  }
  const link = event.target.closest("a");
  if (!link) return;
  const href = link.getAttribute("href") || "";
  if (href.startsWith("#source-")) {
    event.preventDefault();
    openDrawer("source", citationSourceIds(href.slice(8), link.textContent, state.document?.sources || []));
  } else if (href.startsWith("#")) {
    event.preventDefault();
    document
      .getElementById(href.slice(1))
      ?.scrollIntoView({ behavior: readerScroll(), block: "start" });
  } else {
    event.preventDefault();
    toast("外部资料未包含在文字共享版中。");
  }
});
$("open-toc").onclick = () => readingLayout.openToc();
$("open-sources").onclick = () => openDrawer("source");
$("open-personal").onclick = () => openDrawer("personal");
$("open-annotations").onclick = () => annotations.openSheet("note");
$("end-personal").onclick = () => openDrawer("personal");
$("close-drawer").onclick = closeDrawer;
$("drawer-backdrop").onclick = closeDrawer;
$("personal-note").addEventListener("input", () => {
  $("personal-status").replaceChildren(loadingIndicator("保存标注"));
  clearTimeout(saveTimer);
  saveTimer = setTimeout(flushPersonal, 500);
});
$("clear-personal").onclick = () => {
  $("personal-note").value = "";
  flushPersonal();
};
// The top bar marks the page the reader is on (workspace or library).
function markCurrentView() {
  for (const [button, view] of [
    ["view-workspace", "workspace"],
    ["view-library", "materials-library"],
  ]) {
    if ($(view).hidden) $(button).removeAttribute("aria-current");
    else $(button).setAttribute("aria-current", "page");
  }
}
for (const view of ["workspace", "materials-library"])
  new MutationObserver(markCurrentView).observe($(view), {
    attributes: true,
    attributeFilter: ["hidden"],
  });
markCurrentView();
$("view-library").onclick = () => {
  analytics.track("page_library");
  showLibrary();
};
$("view-workspace").onclick = () => {
  analytics.track("page_workspace");
  showWorkspace();
};
document.querySelector(".brand").onclick = (event) => {
  event.preventDefault();
  analytics.track("page_workspace");
  state.course = "";
  state.chapter = "";
  renderCourses();
  showWorkspace();
};
$("open-search").onclick = openSearch;
$("close-search").onclick = () => $("search-dialog").close();
let composing = false;
$("search-input").addEventListener("compositionstart", () => {
  composing = true;
});
$("search-input").addEventListener("compositionend", () => {
  composing = false;
  runSearch();
});
$("search-input").addEventListener("input", () => {
  if (composing) return;
  searchController?.abort();
  searchController = null;
  state.searchEpoch++;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 170);
});
$("search-sources").onchange = runSearch;
$("search-dialog").addEventListener("keydown", (event) => {
  if (composing || event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
  const root = $("search-results"), input = $("search-input");
  if (event.target !== input && !root.contains(event.target)) return;
  if (event.key === "Enter" && event.target === input) {
    event.preventDefault();
    void runSearch({ openFirst: true });
  } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    const targets = [input, ...root.querySelectorAll("summary, details[open] [data-result], .search-more")];
    const index = targets.indexOf(event.target);
    if (index < 0) return;
    event.preventDefault();
    targets[(index + (event.key === "ArrowDown" ? 1 : -1) + targets.length) % targets.length].focus();
  }
});
$("search-dialog").addEventListener("close", () => {
  clearTimeout(searchTimer);
  searchController?.abort();
  searchController = null;
  state.searchEpoch++;
});
$("search-dialog").addEventListener("click", (event) => {
  if (event.target === $("search-dialog")) {
    const r = $("search-dialog").getBoundingClientRect();
    if (
      event.clientX < r.left ||
      event.clientX > r.right ||
      event.clientY < r.top ||
      event.clientY > r.bottom
    )
      $("search-dialog").close();
  }
});
function showImageModal(src, alt = "") {
  const dialog = $("image-dialog");
  dialog.classList.remove("actual-size");
  $("zoomed-image").src = src;
  $("zoomed-image").alt = alt;
  $("image-title").textContent = alt || "课堂配图";
  $("image-size").textContent = "原始尺寸";
  dialog.showModal();
}
function openImage(image) {
  const src = image.getAttribute("src") || "";
  if (!safeImageFile(src.replace(/\?cache=private$/, ""))) return;
  showImageModal(src, image.alt);
}
window.addEventListener("sn-open-image", (event) => {
  const { src = "", alt = "发送的图片" } = event.detail || {};
  if (!isDisplayableImage(src)) return;
  showImageModal(src, alt);
});
$("close-image").onclick = () => $("image-dialog").close();
$("image-size").onclick = () => {
  const actual = $("image-dialog").classList.toggle("actual-size");
  $("image-size").textContent = actual ? "适应窗口" : "原始尺寸";
};
$("image-dialog").addEventListener("close", () => {
  $("zoomed-image").removeAttribute("src");
});
$("note-body").addEventListener("keydown", (event) => {
  if (
    event.target.matches("img.note-image") &&
    ["Enter", " "].includes(event.key)
  ) {
    event.preventDefault();
    openImage(event.target);
  }
});
window.addEventListener(
  "scroll",
  () => {
    if (!scrollFrame)
      scrollFrame = requestAnimationFrame(() => {
        scrollFrame = null;
        updateScroll();
      });
  },
  { passive: true },
);
window.addEventListener("pagehide", () => {
  saveProgress();
  flushPersonal();
  savePrefs();
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") saveProgress();
});
window.addEventListener("keydown", (event) => {
  if (siteGuide.active || event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey)
    return;
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(
    document.activeElement.tagName,
  );
  if (event.key === "/" && !typing) {
    event.preventDefault();
    openSearch();
  }
  if (event.key === "Escape") {
    closeDrawer();
    closeMenu();
  }
});
function loadNoteRoute(params) {
  const section = citationSection(location.hash.slice(1)), heading = params.get("heading") || "";
  return loadNote(params.get("note"), {
    replace: true,
    restore: !section && !heading,
    annotation: params.get("annotation") || "",
    section,
    heading,
  });
}
async function restoreRoute() {
  if (!state.catalog) return;
  const params = new URLSearchParams(location.search);
  restoreScope(params);
  renderCourses();
  if (params.has("note")) await loadNoteRoute(params);
  else if (exerciseSection(params)) showWorkspace({replace:true, section:exerciseSection(params), assignment:params.get("assignment") || "", questionAnchor:location.hash});
  else if (params.get("view") === "library") showLibrary({ replace: true });
  else if (params.get("view") === "ai") whenReaderReady(() => showAIPage({ replace: true }));
  else showWorkspace({ replace: true });
}
async function whenReaderReady(showAI) {
  await ready;
  return showAI();
}
window.addEventListener("popstate", () => {
  siteGuide.leaveForNavigation();
  void restoreRoute();
});
setTheme(prefs.theme, false);
window.addEventListener("storage", () => {
  $("settings-theme").value = window.sharingNotesTheme.current;
});
setSize(prefs.size, false);
window.addEventListener("account-sync", () => {
  const reading = sync.get("preference", "reading");
  if (reading) {
    prefs = { ...reading };
    setTheme(prefs.theme, false);
    setSize(prefs.size, false);
  }
  if (
    !$("personal-panel").hidden &&
    document.activeElement !== $("personal-note")
  )
    $("personal-note").value =
      sync.get("annotation", state.current?.id)?.text || "";
  renderConflicts();
  renderContinue();
  if (sync.error) renderLessons();
  if (state.view === "workspace") {
    workspace?.updateReading();
    void workspace?.loadReadingTime();
  }
});
$("settings-theme").onchange = (e) => setTheme(e.target.value);
$("settings-size").oninput = (e) => setSize(e.target.value);
function renderContinue() {
  const id = sync.get("preference", "reading")?.lastNote,
    meta = state.catalog?.notes.find((n) => n.id === id);
  $("continue-reading").hidden = !meta;
  if (meta) {
    $("continue-title").textContent = meta.title;
    $("continue-reading").setAttribute("aria-label", "继续阅读：" + meta.title);
    $("continue-reading").onclick = () => void loadNote(id, { restore: true });
  }
}
function renderConflicts() {
  const root = $("personal-conflicts");
  if (!root) return;
  root.replaceChildren();
  for (const item of sync.items.filter(
    (i) => i.kind === "conflict" && i.value.noteId === state.current?.id,
  )) {
    const details = document.createElement("details"),
      summary = document.createElement("summary"),
      text = document.createElement("pre");
    summary.textContent = "并发修改";
    text.textContent = item.value.text;
    details.append(summary, text);
    root.append(details);
  }
}

try {
  const catalogPromise = json("./data/catalog.json");
  library = initLibrary({
    getCourse: () => state.course,
    loadResources: async () => {
      const resources = await json("./data/resources.json", {
        signal: AbortSignal.timeout(12000),
      });
      if (!Array.isArray(resources?.pdfs)) throw new Error("资料目录无效");
      return (state.resources = resources);
    },
  });
  resourcesReady = library.load();
  const katexReady = window.katex
    ? Promise.resolve()
    : new Promise((resolve) => {
        const script = $("katex-lib");
        const timeout = setTimeout(resolve, 7000);
        script.addEventListener(
          "load",
          () => {
            clearTimeout(timeout);
            resolve();
          },
          { once: true },
        );
        script.addEventListener(
          "error",
          () => {
            clearTimeout(timeout);
            resolve();
          },
          { once: true },
        );
      });
  state.catalog = await catalogPromise;
  if (!Array.isArray(state.catalog.notes)) throw new Error("课程目录无效");
  const params = new URLSearchParams(location.search);
  const destination = params.get("afterGuide");
  if (destination?.startsWith("/") && !destination.startsWith("//") && !destination.includes("\\")) {
    const target = new URL(destination, location.origin);
    if (target.origin === location.origin && target.pathname.startsWith("/sharingnotes/") && target.pathname !== "/sharingnotes/")
      guideDestination = target;
  }
  restoreScope(params);
  $("publication-date").textContent =
    "更新于 " + state.catalog.publishedAt.slice(5, 10).replace("-", "/");
  workspace = initWorkspace({
    catalog: state.catalog,
    getCourse: () => state.course,
    getChapter: () => state.chapter,
    getNotes: courseNotes,
    getProgress: (id) => sync.get("progress", id),
    getUserId: () => sync.user?.id,
    getSyncError: () => sync.error,
    openNote: (id) => loadNote(id, { restore: true }),
  });
  renderCourses();
  renderLessons();
  renderContinue();
  if (params.has("note")) {
    void katexReady.then(() => hydrateMath($("note-body")));
    await loadNoteRoute(params);
  } else if (exerciseSection(params)) showWorkspace({replace:true, section:exerciseSection(params), assignment:params.get("assignment") || "", questionAnchor:location.hash});
  else if (params.get("view") === "library") showLibrary({ replace: true });
  else if (params.get("view") === "ai" || params.get("ai") === "1") await whenReaderReady(() => showAIPage({ replace: true }));
  else showWorkspace({ replace: true, route: !guideDestination });
  if (state.view === "reader" && params.get("ai") === "1") $("ai-chat-button").click();
  void ready.then(() => {
    if (guideDestination && sync.user && sync.get("preference", GUIDE_PREFERENCE)?.seen) return continueAfterGuide();
    siteGuide.start({ replay: Boolean(sync.user) && params.get("guide") === "1" });
  });
  if (!window.katex) toast("公式组件暂未加载，公式仍保留原始文字。");
} catch (error) {
  $("materials-library").hidden = true;
  $("workspace").hidden = true;
  $("reader-shell").hidden = false;
  $("note-title").textContent = "课程资料暂时无法读取";
  $("lesson-content").hidden = false;
  $("homework-content").hidden = true;
  $("load-error").hidden = false;
  $("load-error").textContent = error.message + "，请刷新后重试。";
  $("reader-shell").setAttribute("aria-busy", "false");
}
