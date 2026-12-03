import { accountSync, accountReady } from "./account-sync.js?v=guest-1";

export function initReadingLayout() {
  const $ = (id) => document.getElementById(id),
    root = document.documentElement,
    sync = accountSync();
  const mobile = matchMedia("(max-width:760px)");
  let restoreFrame = 0;
  // In the reader (desktop) the course bar floats over the note instead of
  // docking beside it. It starts closed for every note and is never stored;
  // `leftCollapsed` remains the docked preference for the other views.
  // A ?note= boot is treated as the reader from the first frame, so the bar
  // does not appear docked while the note loads and then slide away.
  let readerNavOpen = false,
    pendingReader = new URLSearchParams(location.search).has("note") || new URLSearchParams(location.search).has("assignment");
  let leftCollapsed = false,
    rightCollapsed = true,
    mobileOpen = false,
    aiOpen = false,
    aiDocked = false,
    fullscreen = false,
    nativeOwned = false,
    restoreAI = false,
    dirty = false;
  function capture() {
    if ($("reader-shell").hidden) return null;
    const y =
      parseFloat(getComputedStyle(root).getPropertyValue("--header")) + 16;
    const node = [
      ...($("homework-content")?.hidden === false ? $("homework-body") : $("note-body")).querySelectorAll("h1,h2,h3,h4,p,li,pre,table"),
    ].find((n) => n.getBoundingClientRect().bottom > y);
    if (!node) return null;
    const r = node.getBoundingClientRect();
    return {
      node,
      fraction: Math.max(0, Math.min(1, (y - r.top) / Math.max(1, r.height))),
      gap: Math.max(0, r.top - y),
    };
  }
  function restore(anchor) {
    cancelAnimationFrame(restoreFrame);
    if (!anchor) return;
    restoreFrame = requestAnimationFrame(() => {
      restoreFrame = requestAnimationFrame(() => {
        if (!anchor.node.isConnected || $("reader-shell").hidden) return;
        const r = anchor.node.getBoundingClientRect(),
          y =
            parseFloat(getComputedStyle(root).getPropertyValue("--header")) +
            16;
        window.scrollBy({
          top: r.top + anchor.fraction * r.height - y - anchor.gap,
          behavior: "instant",
        });
      });
    });
  }
  // The reader's fixed-width column transitions as one layer in CSS. The
  // workbench changes width, so only that shell needs a position correction.
  const glide = { duration: 420, easing: "cubic-bezier(.22,1,.36,1)" };
  function animateColumn(change) {
    const workspace = document.querySelector(".workspace-shell:not([hidden])");
    if (
      root.dataset.layoutReady !== "true" ||
      mobile.matches ||
      fullscreen ||
      !workspace ||
      matchMedia("(prefers-reduced-motion:reduce)").matches
    )
      return change();
    const before = workspace.getBoundingClientRect().left;
    workspace.getAnimations().find((a) => a.id === "column-glide")?.cancel();
    change();
    const dx = before - workspace.getBoundingClientRect().left;
    if (Math.abs(dx) < 1) return;
    const run = workspace.animate(
      [{ translate: `${dx}px 0` }, { translate: "none" }],
      glide,
    );
    run.id = "column-glide";
  }
  function overlayMode() {
    const reading = !$("reader-shell").hidden || pendingReader;
    return reading && !mobile.matches && !fullscreen && !aiDocked;
  }
  function render() {
    const reading = !$("reader-shell").hidden;
    const docked = aiOpen && reading && !fullscreen && !mobile.matches;
    const anchor = docked !== aiDocked ? capture() : null;
    aiDocked = docked;
    const overlay = overlayMode();
    if (!overlay) readerNavOpen = false;
    const collapsed = docked || (overlay ? !readerNavOpen : leftCollapsed);
    root.dataset.aiDocked = String(docked);
    root.dataset.navOverlay = String(overlay);
    root.dataset.leftCollapsed = String(collapsed);
    root.dataset.rightCollapsed = String(rightCollapsed);
    root.dataset.readingFullscreen = String(fullscreen);
    const leftVisible =
      !fullscreen && !docked && (mobile.matches ? mobileOpen : !collapsed);
    if (!leftVisible && $("sidebar").contains(document.activeElement) && !fullscreen)
      $("menu-button").focus({ preventScroll: true });
    $("sidebar").classList.toggle("open", mobile.matches && leftVisible);
    $("sidebar").inert = !leftVisible;
    $("reader-toc").inert = fullscreen || rightCollapsed;
    $("nav-backdrop").hidden = !(mobile.matches && leftVisible);
    $("menu-button").setAttribute("aria-expanded", String(leftVisible));
    $("menu-button").setAttribute("aria-disabled", String(docked));
    $("menu-button").setAttribute(
      "aria-label",
      leftVisible ? "收起课程栏" : "展开课程栏",
    );
    $("menu-button").title = docked ? "收起 AI 提问后可展开课程栏" : leftVisible ? "收起课程栏" : "展开课程栏";
    $("expand-toc").hidden =
      !reading || fullscreen;
    $("expand-toc").setAttribute("aria-expanded", String(!rightCollapsed));
    $("expand-toc").setAttribute("aria-label",rightCollapsed?"展开目录":"收起目录");
    $("expand-toc").title=rightCollapsed?"展开目录":"收起目录";
    $("fullscreen-reading").setAttribute("aria-pressed", String(fullscreen));
    $("fullscreen-reading").hidden = !reading || fullscreen;
    $("exit-fullscreen-reading").hidden = !fullscreen;
    if (anchor) restore(anchor);
  }
  function setAIOpen(value) {
    aiOpen = value;
    if (value) mobileOpen = readerNavOpen = false;
    render();
  }
  // Bring the open note into view in the lesson list before the bar slides
  // in. The bar keeps its layout while hidden, so this never shows a jump.
  function revealCurrent() {
    const list = $("lesson-list"),
      item = list.querySelector('[aria-current="page"]');
    if (!item) return null;
    const box = list.getBoundingClientRect(),
      r = item.getBoundingClientRect();
    if (r.top < box.top + 8 || r.bottom > box.bottom - 40)
      list.scrollTop += r.top - box.top - (box.height - r.height) / 2;
    return item;
  }
  function setOverlay(open, { focus = false } = {}) {
    if (open === readerNavOpen) return;
    readerNavOpen = open;
    root.dataset.layoutReady = "true";
    const item = open ? revealCurrent() : null;
    render();
    // Keyboard users land in the bar they opened; pointer users keep focus.
    if (open && focus)
      (item || $("course-list").querySelector("button"))?.focus({ preventScroll: true });
  }
  function persist() {
    dirty = true;
    if (!sync.user) return;
    try {
      dirty = false;
      sync.put("preference", "panels", { leftCollapsed, rightCollapsed: true });
    } catch {
      dirty = true;
    }
  }
  function setLeft(value) {
    if (mobile.matches) {
      mobileOpen = !value;
      render();
    } else {
      root.dataset.layoutReady = "true";
      leftCollapsed = value;
      // persist() can re-render synchronously through the account-sync event,
      // so it runs inside the measured change.
      animateColumn(() => {
        persist();
        render();
      });
    }
  }
  function setRight(value) {
    rightCollapsed = value;
    render();
  }
  // Called whenever the app opens a note or leaves the reader: both the phone
  // drawer and the floating reader bar close. The boot hint is dropped after
  // the caller's synchronous view switch, so a note that fails to load falls
  // back to the docked workbench bar without a flash in between.
  function closeMobile() {
    mobileOpen = false;
    readerNavOpen = false;
    if (pendingReader)
      queueMicrotask(() => {
        pendingReader = false;
        render();
      });
    render();
  }
  function exitMode() {
    if (!fullscreen) return;
    const anchor = capture();
    fullscreen = false;
    nativeOwned = false;
    render();
    restore(anchor);
    if (restoreAI) {
      restoreAI = false;
      $("ai-chat-button").click();
    }
  }
  async function toggleFullscreen() {
    if (fullscreen) {
      if (nativeOwned && document.fullscreenElement === root) {
        try {
          await document.exitFullscreen();
        } catch {}
      }
      exitMode();
      return;
    }
    if ($("reader-shell").hidden) return;
    const anchor = capture();
    fullscreen = true;
    mobileOpen = false;
    restoreAI = $("ai-drawer").open;
    if (restoreAI) $("close-ai").click();
    if (!$("drawer").hidden) $("close-drawer").click();
    render();
    if (document.fullscreenEnabled && root.requestFullscreen) {
      nativeOwned = true;
      try {
        await root.requestFullscreen();
      } catch {
        nativeOwned = false;
      }
    }
    restore(anchor);
  }
  $("menu-button").onclick = (event) => {
    if (aiDocked) return;
    if (mobile.matches) setLeft(mobileOpen);
    else if (overlayMode()) setOverlay(!readerNavOpen, { focus: event.detail === 0 });
    else setLeft(!leftCollapsed);
  };
  // The floating bar behaves like the outline panel: any press outside it
  // (reading, selecting text, opening the outline) puts it away.
  document.addEventListener("pointerdown", (event) => {
    if (readerNavOpen && !$("sidebar").contains(event.target) && !$("menu-button").contains(event.target))
      setOverlay(false);
  });
  $("collapse-toc").onclick = () => {setRight(true);$("expand-toc").focus({preventScroll:true});};
  $("expand-toc").onclick = () => setRight(!rightCollapsed);
  document.addEventListener("pointerdown", event => {if(!rightCollapsed && !$("reader-toc").contains(event.target) && !$("expand-toc").contains(event.target) && !$("open-toc").contains(event.target))setRight(true);});
  $("fullscreen-reading").onclick = () => void toggleFullscreen();
  $("exit-fullscreen-reading").onclick = () => void toggleFullscreen();
  document.addEventListener("fullscreenchange", () => {
    if (nativeOwned && !document.fullscreenElement) exitMode();
  });
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.isComposing || document.querySelector("dialog:modal")) return;
    if(event.key==="Escape"&&!rightCollapsed&&!fullscreen){event.preventDefault();setRight(true);$("expand-toc").focus({preventScroll:true});return;}
    if (event.key === "Escape" && readerNavOpen) {
      event.preventDefault();
      setOverlay(false);
      return;
    }
    if (event.key === "Escape" && fullscreen && !document.fullscreenElement)
      exitMode();
  });
  for (const media of [mobile])
    media.addEventListener("change", () => {
      mobileOpen = false;
      render();
    });
  new MutationObserver(() => {
    if ($("reader-shell").hidden && fullscreen) {
      void toggleFullscreen();
    }
    render();
  }).observe($("reader-shell"), {
    attributes: true,
    attributeFilter: ["hidden"],
  });
  function remote() {
    if (dirty) {
      persist();
      render();
      return;
    }
    const value = sync.get("preference", "panels");
    const changed = leftCollapsed !== (value?.leftCollapsed === true);
    leftCollapsed = value?.leftCollapsed === true;
    if (changed) animateColumn(render);
    else render();
    // The first applied preference snaps into place; later changes animate.
    if (root.dataset.layoutReady !== "true")
      requestAnimationFrame(() => requestAnimationFrame(() => (root.dataset.layoutReady = "true")));
  }
  window.addEventListener("account-sync", remote);
  void accountReady().then(remote);
  render();
  return { closeMobile, setAIOpen, openToc: () => {setRight(false);$("reader-toc").querySelector("#toc button")?.focus({preventScroll:true});}, closeToc: () => setRight(true) };
}
