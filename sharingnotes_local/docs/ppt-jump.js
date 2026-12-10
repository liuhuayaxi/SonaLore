// "↗ PPT 第N页" links beside note headings. The heading's own text, id and
// search entries are untouched: the link lives in a separate, non-selectable
// span that is hidden when printing.
export function createPageLinksLoader(fetcher) {
  let pending;
  return function load({ refresh = false } = {}) {
    if (refresh) pending = null;
    if (!pending) {
      const request = (async () => {
        // Retry one transient failure. A failed request must never poison
        // navigation to every subsequent note for the rest of this page.
        for (let attempt = 0; attempt < 2; attempt++) {
          try {
            const response = await fetcher("./data/page-links.json", { cache: "no-cache" });
            if (response.ok) {
              const data = await response.json();
              if (data && typeof data.notes === "object" && data.notes !== null) return data;
            }
          } catch { /* retry, then allow the next note to request again */ }
        }
        return null;
      })();
      pending = request;
      void request.then((data) => { if (!data && pending === request) pending = null; });
    }
    return pending;
  };
}

export function pageLabel(target) {
  const start = target.page_start;
  const end = target.page_end && target.page_end !== start ? target.page_end : 0;
  return end ? `第${start}–${end}页` : `第${start}页`;
}

export function headingTexts(tokens, out = []) {
  // Headings in rendered order, including nested ones (lists, quotes).
  for (const token of tokens || []) {
    if (token.type === 'heading') out.push(String(token.text || '').trim());
    if (token.tokens && token.type !== 'heading') headingTexts(token.tokens, out);
    if (token.items) for (const item of token.items) headingTexts(item.tokens, out);
  }
  return out;
}

const documentHandlers = new WeakMap();
function ensureDocumentHandler(document) {
  if (documentHandlers.has(document)) return;
  const handler = (event) => {
    const owner = event.target?.closest?.(".ppt-jump");
    for (const menu of document.querySelectorAll(".ppt-jump-menu:not([hidden])")) {
      if (!owner?.contains(menu)) {
        menu.hidden = true;
        menu.previousElementSibling?.setAttribute("aria-expanded", "false");
      }
    }
  };
  document.addEventListener("click", handler);
  documentHandlers.set(document, handler);
}

export function pptJump(document, entry, hrefFor) {
  const targets = (entry.targets || []).filter((t) => t.viewer_page_start || t.page_start);
  if (!targets.length) return null;
  const wrap = document.createElement('span');
  wrap.className = 'ppt-jump';
  wrap.contentEditable = 'false';
  wrap.setAttribute('aria-hidden', 'false');
  const link = (target, text) => {
    const a = document.createElement('a');
    a.href = hrefFor(target);
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.className = 'ppt-jump-link';
    a.textContent = text;
    a.title = `在新页面打开课件 ${target.source_name || ''} ${pageLabel(target)}`.trim();
    a.addEventListener('click', (event) => event.stopPropagation());
    return a;
  };
  if (targets.length === 1) {
    wrap.append(link(targets[0], `↗ PPT ${pageLabel(targets[0])}`));
    return wrap;
  }
  ensureDocumentHandler(document);
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'ppt-jump-link';
  button.textContent = `↗ PPT · ${targets.length} 份`;
  button.setAttribute('aria-expanded', 'false');
  const menu = document.createElement('span');
  menu.className = 'ppt-jump-menu';
  menu.hidden = true;
  for (const target of targets) menu.append(link(target, `${target.source_name || '课件'} · ${pageLabel(target)}`));
  button.addEventListener('click', (event) => {
    event.preventDefault();
    menu.hidden = !menu.hidden; button.setAttribute('aria-expanded', String(!menu.hidden));
  });
  wrap.append(button, menu);
  return wrap;
}

const TITLE_RE = /(?:《([^》\n]{1,120})》|`([^`\n]{1,120}\.pdf)`)/i;
const PAGE_RE = /(?:第\s*(\d{1,4})\s*(?:[–—~-]\s*(\d{1,4})\s*)?页|(?:^|[\s·•，,（(》`])[pP]\.?\s*(\d{1,4})(?:\s*[–—~-]\s*(\d{1,4}))?(?=$|[\s·•，,。.)）]))/;

function normalizePdfName(value) {
  return String(value || "")
    .trim()
    .replace(/^[《`]+|[》`]+$/g, "")
    .replace(/\.pdf$/i, "")
    .replace(/\s+/g, " ")
    .toLocaleLowerCase();
}

export function parseFigureCoursewareRef(text) {
  const raw = String(text || "").trim();
  if (!raw) return null;
  const titleMatch = TITLE_RE.exec(raw);
  const title = (titleMatch?.[1] || titleMatch?.[2] || "").trim();
  const pageMatch = PAGE_RE.exec(raw);
  const page = Number(pageMatch?.[1] || pageMatch?.[3] || 0);
  const rawEnd = Number(pageMatch?.[2] || pageMatch?.[4] || 0);
  const pageEnd = rawEnd >= page ? rawEnd : page;
  if (!title && !(page > 0)) return null;
  return { title, page: page > 0 ? page : 0, pageEnd: page > 0 ? pageEnd : 0 };
}

export function matchCoursewarePdf(title, ...groups) {
  const needle = normalizePdfName(title);
  if (!needle) return null;
  for (const list of groups) {
    const items = (list || []).filter(Boolean);
    if (!items.length) continue;
    const exact = items.find((pdf) =>
      normalizePdfName(pdf.title) === needle || normalizePdfName(pdf.filename) === needle,
    );
    if (exact) return exact;
    if (needle.length >= 2) {
      const partial = items.filter((pdf) => {
        const names = [normalizePdfName(pdf.title), normalizePdfName(pdf.filename)].filter(Boolean);
        return names.some((name) => name.includes(needle) || needle.includes(name));
      });
      if (partial.length === 1) return partial[0];
    }
  }
  return null;
}

export function resolveFigureCourseware({
  captionText = "",
  altText = "",
  sectionTargets = [],
  relatedPdfs = [],
  coursePdfs = [],
  coverPagesFor = () => 0,
} = {}) {
  const validTargets = (sectionTargets || []).filter((t) => t && (t.viewer_page_start || t.page_start));
  const captionRef = parseFigureCoursewareRef(captionText);
  const altRef = parseFigureCoursewareRef(altText);
  const pageRef = captionRef?.page ? captionRef : altRef?.page ? altRef : null;
  const titleHint = captionRef?.title || altRef?.title || "";

  if (pageRef?.page > 0) {
    let pdf = null;
    if (pageRef.title) {
      pdf = matchCoursewarePdf(pageRef.title, relatedPdfs, coursePdfs);
    } else {
      const targetIds = new Set(validTargets.map((t) => t.pdf).filter(Boolean));
      if (targetIds.size === 1) {
        const onlyId = [...targetIds][0];
        pdf = [...relatedPdfs, ...coursePdfs].find((p) => p?.id === onlyId) || null;
      } else if (relatedPdfs.length === 1) {
        pdf = relatedPdfs[0];
      }
    }
    if (pdf) {
      const maxPage = Number(pdf.source_pages) || Number(pdf.pages) || 0;
      if (!maxPage || pageRef.page <= maxPage) {
        const cover = Number(coverPagesFor(pdf)) || 0;
        const pageEnd = maxPage ? Math.min(maxPage, pageRef.pageEnd || pageRef.page) : (pageRef.pageEnd || pageRef.page);
        const target = {
          pdf: pdf.id,
          sha256: pdf.sha256 || "",
          title: pdf.title || "",
          page_start: pageRef.page,
          page_end: pageEnd,
          viewer_page_start: pageRef.page + cover,
          viewer_page_end: pageEnd + cover,
        };
        const pages = pageLabel(target);
        return {
          kind: "target",
          target,
          label: `课件 ${pages}`,
          title: `在新页面打开课件 ${pdf.title || ""} ${pages}`.trim(),
        };
      }
    }
  }

  if (validTargets.length) {
    const target = validTargets[0];
    const pages = pageLabel(target);
    return {
      kind: "target",
      target,
      label: `课件 ${pages}`,
      title: `在新页面打开课件 ${target.title || target.source_name || ""} ${pages}`.trim(),
    };
  }

  if (relatedPdfs.length) {
    const pdf = (titleHint && matchCoursewarePdf(titleHint, relatedPdfs)) || relatedPdfs[0];
    return {
      kind: "pdf",
      pdf,
      label: "对应课件",
      title: `在新页面打开课件 ${pdf.title || ""}`.trim(),
    };
  }

  return null;
}

export function figureCaptionText(img, block) {
  const parts = [];
  if (block) {
    const clone = block.cloneNode(true);
    for (const node of clone.querySelectorAll("[data-annot-ui],img")) node.remove();
    const own = clone.textContent.trim();
    if (own) parts.push(own);
    const next = block.nextElementSibling;
    if (next && next.tagName === "P") {
      const text = next.textContent.trim();
      const firstEl = next.firstElementChild;
      const isCaption = (firstEl?.tagName === "EM" && next.children.length === 1)
        || /^(?:《|图注|来源|投屏)/.test(text);
      if (isCaption && text) parts.push(text);
    }
  }
  return parts.join("\n");
}

export function enclosingSectionTargets(block, root) {
  let node = block;
  let minLevel = 7;
  while (node && node !== root) {
    let prev = node.previousElementSibling;
    while (prev) {
      if (/^H[1-6]$/.test(prev.tagName)) {
        const level = Number(prev.tagName.slice(1));
        if (level < minLevel) {
          minLevel = level;
          if (Array.isArray(prev._pptTargets) && prev._pptTargets.length) return prev._pptTargets;
        }
      }
      prev = prev.previousElementSibling;
    }
    node = node.parentElement;
  }
  return [];
}
