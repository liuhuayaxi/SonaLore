// Liquid Glass lens — progressive enhancement for the glass surfaces.
// Chromium can run an SVG filter inside backdrop-filter, so there each glass
// surface gets a displacement map shaped like its own rounded outline: the
// backdrop bends a little at the rim, like light through thick glass. Other
// engines (Safari, Firefox) keep the CSS-only glass untouched. CSS opts in
// with `backdrop-filter: … var(--lg-lens,) …`; this file only fills it in.
// A second, tiny job: glass controls get a light spot that follows the
// pointer (`--lg-x` / `--lg-y`).

const root = document.documentElement;
const SVG_NS = "http://www.w3.org/2000/svg";
const reducedTransparency = matchMedia("(prefers-reduced-transparency: reduce)");
const finePointer = matchMedia("(hover: hover) and (pointer: fine)");

// selector → lens shape: rim band width and bend strength (CSS px).
const SURFACES = [
  [":is(.topbar,.pv-bar)", { band: 16, scale: 26 }],
  [":is(.search-dialog,.settings-dialog,.study-dialog)", { band: 22, scale: 34 }],
  [".ai-share-dialog", { band: 22, scale: 34, disposeOnClose: true }],
  [":is(.ai-drawer,.drawer)", { band: 20, scale: 30 }],
  ["#reader-toc.toc-panel", { band: 18, scale: 28 }],
  ["#expand-toc", { band: 14, scale: 22 }],
  [".sn-select-list", { band: 14, scale: 24 }],
  [":is(.annot-card,.annot-sheet)", { band: 18, scale: 28 }],
  [".annot-toolbar", { band: 10, scale: 15 }],
  [".continue-reading", { band: 8, scale: 12 }],
];

const isChromium = !!navigator.userAgentData?.brands?.some((b) =>
  /Chromium|Google Chrome|Microsoft Edge/.test(b.brand),
);
const lensReady =
  isChromium && CSS.supports("backdrop-filter", "blur(1px) url(#lg)");

let defs = null;
let uid = 0;
const known = new WeakMap();
const mapCache = new Map();

function ensureDefs() {
  if (defs) return defs;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.style.cssText = "position:absolute;inline-size:0;block-size:0;overflow:hidden;pointer-events:none";
  defs = document.createElementNS(SVG_NS, "defs");
  svg.append(defs);
  document.body.append(svg);
  return defs;
}

// Displacement map for a w×h rounded rectangle: red = x shift, green = y
// shift, 128 = none. Inside the rim band each pixel samples a little further
// toward the centre, so the edge reads as a convex lens; the middle is flat.
function lensMap(w, h, radius, band) {
  const key = `${w}x${h}r${radius}b${band}`;
  if (mapCache.has(key)) return mapCache.get(key);
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(w, h);
  const px = image.data;
  const r = Math.min(radius, w / 2, h / 2);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const dx = x + 0.5 - w / 2;
      const dy = y + 0.5 - h / 2;
      const qx = Math.abs(dx) - (w / 2 - r);
      const qy = Math.abs(dy) - (h / 2 - r);
      const inside = -(Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) + Math.min(Math.max(qx, qy), 0) - r);
      let nx = 0;
      let ny = 0;
      if (qx > 0 && qy > 0) {
        const l = Math.hypot(qx, qy) || 1;
        nx = (qx / l) * Math.sign(dx);
        ny = (qy / l) * Math.sign(dy);
      } else if (qx > qy) nx = Math.sign(dx);
      else ny = Math.sign(dy);
      const t = Math.max(0, 1 - inside / band);
      const k = t * t * t; // eases in sharply only at the very rim
      const i = (y * w + x) * 4;
      px[i] = 128 - nx * k * 127;
      px[i + 1] = 128 - ny * k * 127;
      px[i + 2] = 128;
      px[i + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  const url = canvas.toDataURL();
  if (mapCache.size > 24) mapCache.delete(mapCache.keys().next().value);
  mapCache.set(key, url);
  return url;
}

function buildFilter(el, shape) {
  let entry = known.get(el);
  if (!entry) {
    const id = `lg-lens-${++uid}`;
    const filter = document.createElementNS(SVG_NS, "filter");
    filter.id = id;
    for (const [k, v] of Object.entries({
      x: 0, y: 0, filterUnits: "userSpaceOnUse", primitiveUnits: "userSpaceOnUse",
      "color-interpolation-filters": "sRGB",
    })) filter.setAttribute(k, v);
    const image = document.createElementNS(SVG_NS, "feImage");
    image.setAttribute("x", 0);
    image.setAttribute("y", 0);
    image.setAttribute("preserveAspectRatio", "none");
    image.setAttribute("result", "lens");
    const displace = document.createElementNS(SVG_NS, "feDisplacementMap");
    displace.setAttribute("in", "SourceGraphic");
    displace.setAttribute("in2", "lens");
    displace.setAttribute("scale", shape.scale);
    displace.setAttribute("xChannelSelector", "R");
    displace.setAttribute("yChannelSelector", "G");
    filter.append(image, displace);
    ensureDefs().append(filter);
    entry = { id, filter, image, size: "" };
    known.set(el, entry);
  }
  return entry;
}

function update(el, shape) {
  const w = Math.round(el.offsetWidth);
  const h = Math.round(el.offsetHeight);
  if (w < 8 || h < 8) return;
  const radius = parseFloat(getComputedStyle(el).borderTopLeftRadius) || 0;
  const entry = buildFilter(el, shape);
  const size = `${w}x${h}r${radius}`;
  if (entry.size !== size) {
    entry.size = size;
    entry.filter.setAttribute("width", w);
    entry.filter.setAttribute("height", h);
    entry.image.setAttribute("width", w);
    entry.image.setAttribute("height", h);
    entry.image.setAttribute("href", lensMap(w, h, radius, shape.band));
  }
  el.style.setProperty("--lg-lens", `url(#${entry.id})`);
}

const watching = new Set();
const shapes = new WeakMap();
const tracked = new Set();
const resizes = new ResizeObserver((entries) => {
  for (const { target } of entries) update(target, shapes.get(target));
});

function scan() {
  for (const [selector, shape] of SURFACES) {
    for (const el of document.querySelectorAll(selector)) {
      if (watching.has(el)) continue;
      watching.add(el);
      tracked.add(el);
      shapes.set(el, shape);
      resizes.observe(el);
      if (shape.disposeOnClose) el.addEventListener("close", () => {
        dispose(el);
      }, { once: true });
    }
  }
}

function dispose(el) {
  if (!watching.has(el)) return;
  resizes.unobserve(el);
  known.get(el)?.filter.remove();
  known.delete(el);
  shapes.delete(el);
  watching.delete(el);
  tracked.delete(el);
  el.style.removeProperty("--lg-lens");
}

function disposeDetached() {
  for (const el of tracked) if (!el.isConnected) dispose(el);
}

function startLens() {
  if (!lensReady || reducedTransparency.matches) return;
  root.classList.add("lg-lens");
  scan();
  let queued = false;
  new MutationObserver(() => {
    disposeDetached();
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      disposeDetached();
      scan();
    });
  }).observe(document.body, { childList: true, subtree: true });
}

// Pointer light for glass controls, and a larger one for the floating bars
// (top bar, sidebar, outline). With reduced motion the bar light stays put.
const BARS = ".topbar,.sidebar,#reader-toc.toc-panel,.pv-bar";
const stillLight = matchMedia("(prefers-reduced-motion: reduce)");
const LIT = ".nav-button,.top-actions .icon-button,.connection-back,.report-back,.connections-tools .icon-button,#auth-theme,.search-launch,#expand-toc,.sn-select-trigger,.sn-select-option,.settings-content .quiet-button,.workspace-note,.adjacent-note,.continue-reading,.annot-toolbar,.annot-image-ask,.ai-history-card,.ai-history-item.is-annotation";
function startLight() {
  if (!finePointer.matches) return;
  let frame = 0;
  let last = null;
  document.addEventListener(
    "pointermove",
    (event) => {
      last = event;
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        if (stillLight.matches || last.pointerType === "touch") return;
        const el = last.target instanceof Element ? last.target : null;
        const bar = el?.closest(BARS);
        if (bar) {
          const box = bar.getBoundingClientRect();
          bar.style.setProperty("--lg-bx", `${last.clientX - box.left}px`);
          bar.style.setProperty("--lg-by", `${last.clientY - box.top}px`);
        }
        const target = el ? el.closest(LIT) : null;
        if (!target) return;
        const box = target.getBoundingClientRect();
        target.style.setProperty("--lg-x", `${last.clientX - box.left}px`);
        target.style.setProperty("--lg-y", `${last.clientY - box.top}px`);
      });
    },
    { passive: true },
  );
}

if (document.readyState === "loading")
  document.addEventListener("DOMContentLoaded", () => { startLens(); startLight(); }, { once: true });
else {
  startLens();
  startLight();
}
