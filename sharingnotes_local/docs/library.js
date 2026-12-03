import { loadingMarkup } from "./loading.js?v=qa-1";
import { escapeHtml as esc } from "./core.js?v=qa-1";
export function safeResourceUrl(value) {
  return (
    /^\/media\/pdf-[a-f0-9]{64}\.pdf$/.test(value || "") ||
    /^https:\/\/github\.com\/liuhuayaxi\/sharingnotes\/releases\/download\/course-media\/pdf-[a-f0-9]{64}\.pdf$/.test(
      value || "",
    )
  );
}
export function resourceMatches(item, course, query) {
  if (course && item.course !== course) return false;
  const metadata = [item.title, item.filename, item.course, item.kind, item.date, item.updatedAt]
    .filter(Boolean).join(" ").toLocaleLowerCase();
  return query.toLocaleLowerCase().trim().split(/\s+/).every((term) => metadata.includes(term));
}
export function pdfDownloadHref(pdf) {
  if (!safeResourceUrl(pdf.url)) return "";
  const match = /pdf-([a-f0-9]{64})\.pdf$/.exec(pdf.url);
  return "/sharingnotes/media/pdf-" + match[1] + ".pdf?download=1";
}
export function pdfViewerHref(pdf) {
  const params = new URLSearchParams({ pdf: pdf.id });
  if(typeof pdf.pageImages==='boolean')params.set('images',pdf.pageImages?'1':'0');
  if (/^[a-f0-9]{64}$/.test(pdf.sha256 || "")) params.set("sha", pdf.sha256);
  if (pdf.pages) params.set("n", pdf.pages);
  if (pdfCoverPages(pdf)) params.set("cover", "1");
  return "./pdf-viewer.html?" + params;
}
export function pdfCoverPages(pdf, sourcePages = []) {
  if (sourcePages[0] === null && sourcePages[1] === 1) return 1;
  if (sourcePages[0] === 1) return 0;
  return Number(Number.isInteger(pdf?.source_pages) && pdf.source_pages > 0 && pdf.pages === pdf.source_pages + 1);
}
export function materialPageCounts(pdf) {
  const source = pdf.source_pages;
  const pages = pdf.pages;
  const counts = [];
  if (Number.isInteger(source) && source > 0) counts.push(`原件 ${source} 页`);
  if (Number.isInteger(pages) && pages > 0) counts.push(`AI 版 ${pages} 页`);
  return counts.join(" · ");
}
export function relatedMaterials(resources, noteId) {
  const related = new Set(resources?.noteMaterials?.[noteId || ""] || []);
  return (resources?.pdfs || []).filter((pdf) => related.has(pdf.id) && !pdf.pending && safeResourceUrl(pdf.url));
}
export function initLibrary({ loadResources, getCourse }) {
  const $ = (id) => document.getElementById(id);
  let resources, pending, failed = false, note;
  let pdfs = [];
  const card = (p) => {
    const pageCounts = materialPageCounts(p);
    const size = Number.isFinite(p.bytes) && p.bytes > 0 ? (p.bytes / 1024 ** 2).toFixed(1) + " MB" : "";
    return `<article class="material-card"><div><h3>${esc(p.filename || p.title)}</h3><p>${[p.course, p.kind, pageCounts].filter(Boolean).map(esc).join(" · ")}</p></div>${p.pending ? '<span class="material-pending">同步中</span>' : `<div class="material-actions"><a class="quiet-button material-link" href="${esc(pdfViewerHref(p))}">打开</a><a class="quiet-button material-link" href="${esc(pdfDownloadHref(p))}" download>下载${size ? `（${size}）` : ""}</a></div>`}</article>`;
  };
  function render() {
    const course = getCourse();
    $("materials-title").textContent = course
      ? course + " · 课程资料库"
      : "课程资料库";
    const list = $("library-pdfs");
    list.setAttribute("aria-busy", String(!resources && !failed));
    if (!resources) {
      $("materials-count").textContent = "";
      list.innerHTML = failed
        ? '<div class="workspace-empty"><p role="status">资料加载失败</p><button type="button" class="quiet-button">点击重试</button></div>'
        : `<p class="workspace-empty" role="status">${loadingMarkup}</p>`;
      if (failed) list.querySelector("button").onclick = load;
      return;
    }
    const items = pdfs.filter((p) =>
      resourceMatches(p, course, $("library-query").value.trim()),
    );
    $("materials-count").textContent = items.length + " 份 PDF";
    list.innerHTML = items.map(card).join("") ||
      `<p class="workspace-empty">${pdfs.length ? "没有匹配的资料" : "暂无资料"}</p>`;
  }
  function attachNote(current) {
    note = current;
    const related = new Set(resources?.noteMaterials?.[note?.id || ""] || []),
      items = pdfs.filter((p) => related.has(p.id));
    $("note-materials").hidden = !items.length;
    $("note-materials-list").innerHTML = items.map(card).join("");
    // A deck remains reachable even while its section/page mapping is being
    // reviewed, or when the independent page-links request has failed.
    const jumps = $("note-ppt-links");
    const ready = relatedMaterials(resources, note?.id);
    jumps.hidden = !ready.length;
    jumps.innerHTML = ready.map((pdf) => `<a class="ppt-jump-link" href="${esc(pdfViewerHref(pdf))}" target="_blank" rel="noopener noreferrer" title="${esc(pdf.title)}">↗ PPT · ${esc(pdf.title)}</a>`).join("");
  }
  function load() {
    if (pending) return pending;
    failed = false;
    render();
    pending = (async () => {
      try {
        resources = await loadResources();
        pdfs = resources.pdfs.filter(
          (p) => safeResourceUrl(p.url) || (p.pending && !p.url),
        );
        attachNote(note);
      } catch {
        resources = null;
        failed = true;
      } finally {
        pending = null;
        render();
      }
    })();
    return pending;
  }
  $("library-query").oninput = render;
  return { load, render, attachNote };
}
