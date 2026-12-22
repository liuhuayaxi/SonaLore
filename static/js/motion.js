/* Shared motion for every SonaLore page. Loaded synchronously in <head> so the
   cross-page reveal is prepared before first paint. Everything here is
   decoration: pages call it as globalThis.sonaMotion?.x() and keep working
   without it, and nothing ever delays a click. */
(() => {
  const root = document.documentElement;
  const embedded = window.self !== window.top;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const EASE = "cubic-bezier(.22, 1, .36, 1)";
  const still = () => reduced.matches || document.hidden;

  /* ---- Moving between pages --------------------------------------------- */
  // Arriving through a view transition already animates the page; its own
  // entrance would play a second time underneath.
  // A skipped transition rejects its promises; that is a normal outcome here.
  const quiet = (transition) => {
    for (const step of [transition.ready, transition.finished, transition.updateCallbackDone]) step?.catch?.(() => {});
  };
  window.addEventListener("pagereveal", (event) => {
    const transition = event.viewTransition;
    if (!transition) return;
    quiet(transition);
    if (embedded || reduced.matches) { transition.skipTransition(); return; }
    // Kept for the life of the page: removing it would start those entrances late.
    root.classList.add("page-arriving");
  });
  window.addEventListener("pageswap", (event) => {
    if (!event.viewTransition) return;
    quiet(event.viewTransition);
    if (embedded || reduced.matches) event.viewTransition.skipTransition();
  });

  // The next page may need a moment. Move the selected state on the click itself.
  let pendingTimer = 0;
  function clearPending() {
    clearTimeout(pendingTimer);
    document.querySelector("[data-nav-pending]")?.removeAttribute("data-nav-pending");
    root.classList.remove("page-leaving");
  }
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest?.(".app-nav a[href]");
    if (!link || link.target || link.getAttribute("aria-current") === "page") return;
    clearPending();
    link.setAttribute("data-nav-pending", "");
    root.classList.add("page-leaving");
    // A cancelled navigation (unsaved-changes prompt) must not strand the state.
    pendingTimer = setTimeout(clearPending, 8000);
  });
  window.addEventListener("pageshow", (event) => { if (event.persisted) clearPending(); });

  // Fetch only the HTML of a page the pointer is resting on. No scripts run,
  // so hovering never starts sessions, polling or recording.
  function prefetchOnIntent() {
    if (embedded || !window.HTMLScriptElement?.supports?.("speculationrules")) return;
    const script = document.createElement("script");
    script.type = "speculationrules";
    script.textContent = JSON.stringify({prefetch: [{
      where: {selector_matches: ".app-nav a:not([aria-current='page'])"}, eagerness: "moderate",
    }]});
    document.head.append(script);
  }

  /* ---- Selected pill glides between tabs --------------------------------- */
  const GROUPS = ".app-nav, .workspace-tabs, .task-tabs, .view-tabs, .material-views, .ai-settings-tabs, "
    + ".settings-navigation, .side-rail-tabs, .course-nav, .provider-switcher";
  const ACTIVE = "[data-nav-pending], [aria-current='page'], [aria-current='true'], .active, .selected";
  const settled = new WeakMap();
  // offset* ignores running transforms, so an interrupted glide stays exact.
  const measure = (node) => ({x: node.offsetLeft, y: node.offsetTop, w: node.offsetWidth, h: node.offsetHeight});
  const activeIn = (group) => group.querySelector("[data-nav-pending]") || group.querySelector(ACTIVE);
  function remember(group) {
    const active = activeIn(group);
    if (active?.offsetWidth) settled.set(group, {node: active, box: measure(active)});
  }
  function glide(group) {
    const active = activeIn(group), before = settled.get(group);
    if (!active?.offsetWidth) return;
    const box = measure(active);
    settled.set(group, {node: active, box});
    if (!before || before.node === active || still()) return;
    const dx = before.box.x - box.x, dy = before.box.y - box.y;
    // A re-rendered list replaces the node without moving the selection.
    if (!dx && !dy) return;
    const from = `translate(${dx}px, ${dy}px) scale(${before.box.w / box.w}, ${before.box.h / box.h})`;
    for (const pseudoElement of ["::before", "::after"]) {
      const content = getComputedStyle(active, pseudoElement).content;
      if (!content || content === "none" || content === "normal") continue;
      active.animate([{transform: from}, {transform: "none"}], {duration: 340, easing: EASE, pseudoElement});
    }
  }
  function watchGroups() {
    for (const group of document.querySelectorAll(GROUPS)) {
      remember(group);
      new MutationObserver(() => glide(group)).observe(group, {
        subtree: true, childList: true, attributes: true,
        attributeFilter: ["class", "aria-current", "data-nav-pending"],
      });
    }
  }
  // Layout may have moved since the last change; refresh just before acting.
  const refresh = (event) => {
    const group = event.target.closest?.(GROUPS);
    if (group) remember(group);
  };
  document.addEventListener("pointerdown", refresh, {capture: true, passive: true});
  document.addEventListener("keydown", refresh, {capture: true, passive: true});

  /* ---- Helpers used by the pages ----------------------------------------- */
  // Rows arrive in a short cascade. Call for user actions, never for polling.
  function enter(container, {limit = 8, step = 26, distance = 10} = {}) {
    if (!container || still()) return;
    [...container.children].slice(0, limit).forEach((row, index) => row.animate?.(
      [{opacity: .08, translate: `0 ${distance}px`}, {opacity: 1, translate: "none"}],
      {duration: 320, delay: index * step, easing: EASE, fill: "backwards"}));
  }

  // Run a follow-up (removing a dialog, blanking its iframe) once the element's
  // current opening or closing transition has ended.
  function afterMotion(element, done) {
    const running = element.getAnimations?.() || [];
    if (!running.length) { done(); return; }
    Promise.allSettled(running.map((animation) => animation.finished)).then(done);
  }

  // Booting a same-origin iframe occupies this page's main thread. Let the click
  // paint its result first, then start the load.
  function afterPaint(work) {
    if (document.hidden) { work(); return; }
    let done = false;
    const once = () => { if (!done) { done = true; work(); } };
    requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(once)));
    setTimeout(once, 120);
  }

  // Placeholder shown the moment a frame starts loading, removed when the page
  // inside has run its scripts, so nobody sees a half-built document.
  const loads = new WeakMap();
  function frameLoading(frame, {until, reader} = {}) {
    const shell = frame.parentElement;
    if (!shell) return () => {};
    loads.get(frame)?.cancel();
    let skeleton = shell.querySelector(":scope > .frame-skeleton");
    if (!skeleton) {
      skeleton = document.createElement("div");
      skeleton.className = "frame-skeleton";
      skeleton.setAttribute("aria-hidden", "true");
      skeleton.innerHTML = reader === undefined ? "<i></i><i></i><i></i><i></i><i></i>" : "<b></b><i></i><i></i>";
      skeleton.classList.toggle("reader-skeleton", reader !== undefined);
      frame.after(skeleton);
    }
    if (reader !== undefined) skeleton.querySelector("b").textContent = reader;
    shell.dataset.frameLoading = "";
    let previous = null, stopped = false, timer = 0;
    try { previous = frame.contentDocument; } catch { /* cross-origin error page */ }
    const cancel = () => { stopped = true; clearTimeout(timer); frame.removeEventListener("load", loaded); };
    const reveal = () => {
      if (stopped) return;
      cancel();
      delete shell.dataset.frameLoading;
    };
    function loaded() { if (!until) reveal(); }
    const check = () => {
      if (stopped) return;
      try {
        const page = frame.contentDocument;
        if (page && page !== previous && page.URL !== "about:blank" && (until ? until(page) : page.readyState === "complete")) { reveal(); return; }
        if (!until && page && page !== previous && page.URL !== "about:blank" && !page.motionReady) {
          page.motionReady = true;
          page.addEventListener("DOMContentLoaded", () => frame.contentWindow.requestAnimationFrame(reveal), {once: true});
        }
      } catch { reveal(); return; }
      timer = setTimeout(check, 24);
    };
    frame.addEventListener("load", loaded);
    // Whatever happens inside, never keep a working page behind a placeholder.
    setTimeout(reveal, 4000);
    timer = setTimeout(check, 0);
    loads.set(frame, {cancel});
    return reveal;
  }

  // Theme changes spread from the button instead of flashing the whole page.
  function spread(origin, change) {
    if (still() || embedded || !document.startViewTransition || document.querySelector("dialog[open]")) { change(); return; }
    const box = origin.getBoundingClientRect();
    const x = box.left + box.width / 2, y = box.top + box.height / 2;
    const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
    root.classList.add("theme-spreading");
    const transition = document.startViewTransition(change);
    quiet(transition);
    transition.ready.then(() => root.animate(
      {clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`]},
      {duration: 480, easing: "cubic-bezier(.4, 0, .2, 1)", pseudoElement: "::view-transition-new(root)"},
    )).catch(() => {});
    transition.finished.finally(() => root.classList.remove("theme-spreading")).catch(() => {});
  }

  globalThis.sonaMotion = {enter, afterMotion, afterPaint, frameLoading, spread};

  const setup = () => { watchGroups(); prefetchOnIntent(); };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", setup, {once: true});
  else setup();
})();
