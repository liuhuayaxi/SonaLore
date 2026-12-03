import { accountReady, accountSync } from "./account-sync.js?v=guest-1";
import { pdfCoverPages, pdfDownloadHref } from "./library.js?v=qa-1";
import { startViewer } from "./pdf-page-viewer.js?v=qa-1";
// Opens one pre-rendered page image (data/pages/<sha256>/<n>.webp). The inline
// script in pdf-viewer.html starts that image, its preview and the manifest
// while this module is still downloading, so the picture is not waiting on
// JavaScript or on resources.json. PDF.js is imported only when there is no
// page-image set. The PDF itself stays a release download.
const params = new URLSearchParams(location.search);
const root = document.getElementById("viewer");
if ("scrollRestoration" in history) history.scrollRestoration = "manual";
root.querySelector('[data-pv="form"]').onsubmit = (event) =>
  event.preventDefault();
for (const control of root.querySelectorAll("button,input"))
  control.disabled = true;
const id = params.get("pdf") || "";
let page = Math.max(1, parseInt(params.get("page"), 10) || 1);
let coverPages = params.get("cover") === "1" ? 1 : 0;
const end = parseInt(params.get("end"), 10) || 0;
const label = parseInt(params.get("label"), 10) || 0;
const labelEnd = parseInt(params.get("labelEnd"), 10) || 0;
const hinted = /^[a-f0-9]{64}$/.test(params.get("sha") || "")
  ? params.get("sha")
  : "";
let found = null, manifest = null, sha = hinted;
const manifestFor = (sha) =>
  fetch(`./data/pages/${sha}/manifest.json?cache=private`)
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null);
const syncReady = accountReady();
const resourcesPromise = fetch("./data/resources.json")
  .then((r) => (r.ok ? r.json() : null))
  .catch(() => null);
const releaseOf = (pdf) => pdf ? pdfDownloadHref(pdf).split("?")[0] : "";
const findPdf = (resources) =>
  resources?.pdfs?.find(
    (item) => (id && item.id === id) || (hinted && item.sha256 === hinted),
  ) || null;
const applyViewerTheme = () => {
  const reading = accountSync().get("preference", "reading");
  window.sharingNotesTheme?.adopt(reading?.theme);
};
void syncReady.then(applyViewerTheme);
window.addEventListener("account-sync", applyViewerTheme);
if (!params.has("page")) {
  const resources = hinted ? null : await resourcesPromise;
  found = findPdf(resources);
  if (found && /^[a-f0-9]{64}$/.test(found.sha256 || "")) sha = found.sha256;
  await syncReady;
  const progress = accountSync().get("pdf", sha);
  if (progress?.page) page = progress.page;
}
const early =
  window.__pvEarly && window.__pvEarly.sha === hinted ? window.__pvEarly : null;
function imagesFrom(manifest, sha) {
  if (
    !manifest ||
    manifest.pdf_sha256 !== sha ||
    !(manifest.pages > 0) ||
    manifest.sizes?.length !== manifest.pages
  )
    return null;
  const folder = `./data/pages/${sha}/`;
  const sources = manifest.source_pages || [];
  const ext = manifest.format === "webp" ? "webp" : "png";
  return {
    count: manifest.pages,
    sourcePages: sources,
    sizes: manifest.sizes,
    src: (n) => `${folder}${n}.${ext}?cache=private`,
    thumb: manifest.thumb_width ? (n) => `${folder}t${n}.${ext}?cache=private` : null,
    text: (n) =>
      sources[n - 1] ? `[[AI_TRANSCRIPT_PAGE:${sources[n - 1]}]]` : "",
  };
}
const system = root.querySelector('[data-pv="system"]');
system.textContent = "下载";
system.removeAttribute("target");
system.setAttribute("download", "");
let deckTitle = "";
let releaseUrl = "";
const describe = (found) =>
  !found
    ? "没有找到这份课件。"
    : `这份课件尚未发布为站内可直接翻页的版本。请用“下载 PDF”打开后翻到第 ${page} 页${label && label !== page ? `（课件原第 ${label} 页）` : ""}。`;

if (early) manifest = await early.manifest;
if (!manifest || (!params.has("page") && !params.has("cover"))) {
  const resources = await resourcesPromise;
  found = findPdf(resources);
  if (found && /^[a-f0-9]{64}$/.test(found.sha256 || "")) sha = found.sha256;
  if (!early && sha && (found ? found.pageImages !== false : params.get("images") === "1")) manifest = await manifestFor(sha);
  if (found) {
    deckTitle = found.title || "";
    releaseUrl = releaseOf(found);
  }
}
const images = imagesFrom(manifest, sha);
if (params.get("page") === "1" && params.get("cover") !== "1") coverPages = 0;
else {
  if (found || images?.sourcePages.length) coverPages = pdfCoverPages(found, images?.sourcePages);
  if (!coverPages && !found && label && page === label + 1) coverPages = 1;
}
page = Math.max(coverPages + 1, page);
if (coverPages) {
  const note = root.querySelector('[data-pv="note"]');
  note.textContent = "说明页仅在下载的 PDF 中显示";
  note.hidden = false;
}
if (!images) early?.box?.remove();
else if (early?.failed) {
  early.full?.remove();
  early.thumb?.remove();
}
const shown =
  early?.box?.classList.contains("pv-rendered") ||
  early?.box?.classList.contains("pv-preview");
const viewer = startViewer({
  root,
  images,
  page,
  coverPages,
  end,
  early: images ? early : null,
  url: images ? undefined : releaseUrl,
  title: () => deckTitle,
  systemUrl: () => (found ? pdfDownloadHref(found) : ""),
  onPageChange: (n) => {
    void Promise.all([syncReady, resourcesPromise]).then(() => {
      if (accountSync().user && sha)
        try {
          accountSync().put("pdf", sha, { page: n });
        } catch {}
    });
  },
  rangeText:
    label ? `本节对应课件第 ${labelEnd > label ? `${label}–${labelEnd}` : label} 页` : "",
  fallback: describe(Boolean(found)),
});
if (images)
  resourcesPromise.then((resources) => {
    const pdf = findPdf(resources);
    found = pdf;
    if (!pdf) {
      system.hidden = true;
      return;
    }
    deckTitle = pdf.title || deckTitle;
    releaseUrl = releaseOf(pdf);
    root.querySelector('[data-pv="title"]').textContent = deckTitle || "课件";
    const current = root.pdfViewer?.page || page;
    document.title = (deckTitle ? deckTitle + " · " : "") + `第 ${current - coverPages} 页`;
    system.hidden = !releaseUrl;
    if (releaseUrl) system.href = pdfDownloadHref(pdf);
  });
if (images && shown) root.querySelector('[data-pv="status"]').hidden = true;
await viewer;
