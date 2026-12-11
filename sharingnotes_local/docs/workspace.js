import {
  escapeHtml as esc,
  newestNotes,
  snippet,
  isLessonPlaceholder,
  chapterLabel,
  UNASSIGNED_CHAPTER,
} from "./core.js?v=qa-1";

export function initWorkspace({
  catalog,
  getCourse,
  getChapter = () => "",
  getNotes,
  getProgress,
  getUserId,
  getSyncError = () => "",
  openNote,
}) {
  const root = document.getElementById("workspace");
  const notesById = new Map(catalog.notes.map(note => [note.id, note]));
  let readingTimes, readingUser = "", timeRequest, timeRequestedAt = 0;
  function progressMarkup(note) {
    const saved = getProgress(note.id);
    const percent = saved?.version === note.version ? saved.percent : undefined;
    const value = Number.isFinite(percent) ? Math.round(Math.min(100, Math.max(0, percent))) : 0;
    return `<span class="workspace-note-progress-value">阅读 ${value}%</span><progress class="workspace-note-progress-track" value="${value}" max="100" aria-label="阅读进度"></progress>`;
  }
  function updateReading() {
    const available = readingUser === getUserId() && readingTimes;
    for (const card of root.querySelectorAll("[data-open-note]")) {
      const id = card.dataset.openNote;
      const elapsed = available ? Math.max(0, Number(readingTimes.get(id)) || 0) : null;
      const progress = card.querySelector(".workspace-note-progress");
      const next = progressMarkup(notesById.get(id));
      if (progress.innerHTML !== next) progress.innerHTML = next;
      const time = card.querySelector(".workspace-note-duration");
      time.hidden = elapsed === null;
      time.textContent = time.hidden ? "" : `累计 ${readingTime(elapsed)}`;
      time.dataset.tone = readingTimeTone(elapsed);
    }
  }
  async function loadReadingTime(beforeRead) {
    const user = getUserId();
    if (!user || (!beforeRead && readingUser === user && Date.now() - timeRequestedAt < 60000)) return;
    if (readingUser !== user) readingTimes = null;
    readingUser = user;
    timeRequest?.abort();
    const request = new AbortController();
    timeRequest = request;
    timeRequestedAt = Date.now();
    try {
      await beforeRead;
      const response = await fetch("/sharingnotes/api/study-report/notes", {
        cache: "no-store", signal: AbortSignal.any([request.signal, AbortSignal.timeout(9000)]),
      });
      if (!response.ok) return;
      const data = await response.json();
      if (timeRequest !== request || data.userId !== user || getUserId() !== user) return;
      readingTimes = new Map(data.notes.map(({ id, focusMs }) => [id, focusMs]));
      updateReading();
    } catch {} finally {
      if (timeRequest === request) timeRequest = null;
    }
  }
  function render() {
    const course = getCourse();
    const notes = getNotes
      ? getNotes()
      : newestNotes(
          catalog.notes.filter((n) => !course || n.course === course),
        );
    const chapter = getChapter(),
      chapterText = chapter === UNASSIGNED_CHAPTER ? "章节待确认" : chapter;
    document.getElementById("workspace-title").textContent =
      course || "复习工作台";
    const courseCount = document.getElementById("workspace-course-count");
    courseCount.parentElement.hidden = Boolean(course);
    courseCount.textContent = catalog.courses.length;
    document.getElementById("workspace-note-count").textContent = notes.length;
    document.getElementById("workspace-image-count").textContent = notes.reduce((total, note) => total + (note.imageCount || 0), 0);
    // 只在选了章节时显示一行章节名；数量与排序已由统计行和侧栏表达。
    const description = document.getElementById("workspace-description");
    const descriptionText = chapterText || getSyncError() || "";
    description.textContent = descriptionText;
    description.hidden = !descriptionText;
    const days = new Map();
    for (const note of notes) {
      if (!days.has(note.date)) days.set(note.date, []);
      days.get(note.date).push(note);
    }
    document.getElementById("workspace-timeline").innerHTML =
      [...days]
        .map(
          ([date, rows]) =>
            `<section class="timeline-day"><div class="timeline-date"><time datetime="${date}">${esc(date.slice(5).replace("-", " / "))}</time>${date.startsWith(String(new Date().getFullYear())) ? "" : `<span>${esc(date.slice(0, 4))}</span>`}</div><div class="timeline-notes">${rows
              .map((note) => {
                const abstract = isLessonPlaceholder(note.abstract, note.course) ? "" : note.abstract;
                const excerpt = snippet(abstract || "", "").replace(
                  /…$/,
                  "",
                );
                const time =
                  /T(\d{2}:\d{2})/.exec(note.lessonAt || "")?.[1] || "";
                return `<article class="workspace-note"><button class="workspace-note-open" data-open-note="${note.id}" type="button"><span class="workspace-note-top"><span class="course-badge">${esc(note.course)}</span><span class="workspace-note-time"><span>${esc(time)}</span><span class="workspace-note-duration"></span></span></span><h3>${esc(note.title)}</h3><p class="chapter-subtitle">${esc(chapterLabel(note))}</p>${excerpt ? `<p>${esc(excerpt.slice(0, 165))}</p>` : ""}<span class="workspace-note-footer"><span class="workspace-note-meta">${Math.round(note.wordCount / 100) / 10} 千字${note.imageCount ? " · " + note.imageCount + " 幅配图" : ""} · ${note.sourceCount} 段原文</span><span class="workspace-note-progress"></span></span></button></article>`;
              })
              .join("")}</div></section>`,
        )
        .join("") ||
      `<p class="workspace-empty">${esc(getSyncError() || "这里暂时没有笔记。可以切换课程或章节。")}</p>`;
    updateReading();
  }
  root.addEventListener("click", (event) => {
    const open = event.target.closest("[data-open-note]");
    if (open) openNote(open.dataset.openNote);
  });
  return { render, updateReading, loadReadingTime };
}

function readingTime(ms) {
  const seconds = Math.round(Math.max(0, ms) / 1000);
  if (seconds < 60) return seconds + " 秒";
  const minutes = Math.floor(seconds / 60);
  return minutes < 60
    ? minutes + " 分钟"
    : Math.floor(minutes / 60) + " 小时 " + minutes % 60 + " 分钟";
}

function readingTimeTone(ms) {
  if (!ms) return "";
  if (ms < 5 * 60000) return "short";
  if (ms < 15 * 60000) return "medium";
  if (ms < 45 * 60000) return "long";
  return "extended";
}
