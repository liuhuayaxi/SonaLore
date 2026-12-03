// Custom dropdowns: each native <select> stays in the DOM as the source of
// truth (value, form data, change listeners); a styled combobox + listbox
// mirrors it and writes back through the native element.
const SUPPORTS_POPOVER = typeof HTMLElement.prototype.showPopover === "function";
const proto = HTMLSelectElement.prototype;
const coarse = matchMedia("(pointer: coarse)");
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
const valueDesc = Object.getOwnPropertyDescriptor(proto, "value");
const indexDesc = Object.getOwnPropertyDescriptor(proto, "selectedIndex");
const CHEVRON =
  '<svg class="sn-select-chevron" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4 6.25 8 10l4-3.75" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
let uid = 0;
let openInstance = null;

function labelText(select) {
  const own = select.getAttribute("aria-label");
  if (own) return own;
  const label = select.labels?.[0];
  if (!label) return "";
  let text = "";
  for (const node of label.childNodes)
    if (node.nodeType === Node.TEXT_NODE) text += node.textContent;
  return text.trim();
}

function enhance(select) {
  if (select.dataset.snSelect || select.multiple || select.size > 1) return;
  select.dataset.snSelect = "1";
  const id = `sn-select-${++uid}`;
  const wrap = document.createElement("span");
  wrap.className = "sn-select";
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "sn-select-trigger";
  trigger.setAttribute("role", "combobox");
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  trigger.setAttribute("aria-controls", `${id}-list`);
  const name = labelText(select);
  if (name) trigger.setAttribute("aria-label", name);
  trigger.innerHTML = `<span class="sn-select-value"></span>${CHEVRON}`;
  const valueEl = trigger.firstElementChild;
  const list = document.createElement("div");
  list.className = "sn-select-list";
  list.id = `${id}-list`;
  list.setAttribute("role", "listbox");
  list.tabIndex = -1;
  if (name) list.setAttribute("aria-label", name);
  if (SUPPORTS_POPOVER) list.popover = "manual";
  else list.hidden = true;
  // Long lists (opt in with data-search): a filter field rides at the top of
  // the sheet; typing narrows the options, arrows and Enter still work.
  const searchable = select.hasAttribute("data-search");
  let search = null;
  if (searchable) {
    search = document.createElement("input");
    search.type = "search";
    search.className = "sn-select-search";
    search.setAttribute("role", "searchbox");
    search.setAttribute("aria-controls", `${id}-list`);
    search.autocomplete = "off";
    search.spellcheck = false;
    search.enterKeyHint = "go";
    if (name) search.setAttribute("aria-label", name);
    search.placeholder = select.dataset.search || "";
  }

  select.before(wrap);
  wrap.append(select, trigger, list);
  select.classList.add("sn-select-native");
  select.tabIndex = -1;
  select.setAttribute("aria-hidden", "true");
  // A <label> around the select focuses the native element; hand it on.
  select.addEventListener("focus", () => trigger.focus());

  let active = -1;
  let typed = "";
  let typedTimer = 0;
  let openingFrame = 0;
  let closing = null;
  const options = () => [...select.options];

  function render() {
    const opts = options();
    const current = select.selectedIndex;
    valueEl.textContent = opts[current]?.textContent.trim() ?? "";
    if ((select.disabled || select.hidden) && isOpen()) close();
    trigger.disabled = select.disabled;
    wrap.hidden = select.hidden;
    if (isOpen()) buildList();
  }
  const query = () => (search ? search.value.trim().toLowerCase() : "");
  const matches = (option) => {
    const q = query();
    return !q || option.textContent.toLowerCase().includes(q) || option.value.toLowerCase().includes(q);
  };
  function buildList() {
    const current = select.selectedIndex;
    // The filter field stays put (moving it would drop its focus).
    if (search && search.parentNode !== list) list.prepend(search);
    for (const old of list.querySelectorAll(".sn-select-option")) old.remove();
    list.append(
      ...options().map((option, index) => {
        const item = document.createElement("div");
        item.className = "sn-select-option";
        item.id = `${id}-opt-${index}`;
        item.setAttribute("role", "option");
        item.dataset.index = index;
        item.setAttribute("aria-selected", String(index === current));
        if (option.disabled) item.setAttribute("aria-disabled", "true");
        item.textContent = option.textContent.trim();
        if (!matches(option)) item.hidden = true;
        return item;
      }),
    );
    list.classList.toggle("is-empty", !items().length);
    setActive(active < 0 ? Math.max(0, current) : active, false);
  }
  const items = () => list.querySelectorAll(".sn-select-option:not([hidden])");
  function isOpen() {
    return trigger.getAttribute("aria-expanded") === "true";
  }
  function setActive(index, scroll = true) {
    const shown = [...items()];
    if (!shown.length) {
      active = -1;
      trigger.removeAttribute("aria-activedescendant");
      search?.removeAttribute("aria-activedescendant");
      for (const item of list.querySelectorAll(".is-active")) item.classList.remove("is-active");
      return;
    }
    const target = shown.find((item) => Number(item.dataset.index) === index) || shown.find((item) => Number(item.dataset.index) > index) || shown.at(-1);
    active = Number(target.dataset.index);
    for (const item of list.querySelectorAll(".sn-select-option")) item.classList.toggle("is-active", item === target);
    trigger.setAttribute("aria-activedescendant", target.id);
    search?.setAttribute("aria-activedescendant", target.id);
    if (scroll) target.scrollIntoView({ block: "nearest" });
  }
  function step(from, delta) {
    const opts = options();
    let index = from;
    for (let n = 0; n < opts.length; n++) {
      index += delta;
      if (index < 0 || index >= opts.length) return from;
      if (!opts[index].disabled && matches(opts[index])) return index;
    }
    return from;
  }
  function place() {
    const rect = trigger.getBoundingClientRect();
    const gap = 6;
    const vh = window.innerHeight;
    const vw = document.documentElement.clientWidth;
    list.style.minWidth = `${Math.round(rect.width)}px`;
    list.style.maxWidth = `${Math.max(rect.width, Math.min(360, vw - 16))}px`;
    const below = vh - rect.bottom - gap - 8;
    const above = rect.top - gap - 8;
    const height = Math.min(list.scrollHeight, 320);
    // A filtered list keeps the height it opened with, so it does not jump.
    if (search && list.dataset.side) return placeKeep(rect, gap, vh);
    const up = below < Math.min(height, 200) && above > below;
    list.style.maxHeight = `${Math.max(120, Math.min(320, up ? above : below))}px`;
    const width = list.offsetWidth;
    const left = Math.min(Math.max(8, rect.left), vw - width - 8);
    list.style.left = `${Math.round(left)}px`;
    list.style.top = up ? "" : `${Math.round(rect.bottom + gap)}px`;
    list.style.bottom = up ? `${Math.round(vh - rect.top + gap)}px` : "";
    list.dataset.side = up ? "top" : "bottom";
    // Without the top layer, a transformed / backdrop-filtered ancestor
    // becomes the containing block; measure and correct the offset.
    if (!SUPPORTS_POPOVER) {
      list.style.transition = "none";
      list.style.transform = "none";
      const actual = list.getBoundingClientRect();
      list.style.transform = "";
      void list.offsetWidth;
      list.style.transition = "";
      const dx = actual.left - left;
      const dy = up ? actual.bottom - (rect.top - gap) : actual.top - (rect.bottom + gap);
      if (Math.abs(dx) > 0.5) list.style.left = `${Math.round(left - dx)}px`;
      if (Math.abs(dy) > 0.5) {
        if (up) list.style.bottom = `${Math.round(vh - rect.top + gap + dy)}px`;
        else list.style.top = `${Math.round(rect.bottom + gap - dy)}px`;
      }
    }
  }
  function placeKeep(rect, gap, vh) {
    if (list.dataset.side === "top") list.style.bottom = `${Math.round(vh - rect.top + gap)}px`;
    else list.style.top = `${Math.round(rect.bottom + gap)}px`;
  }
  function open() {
    if (isOpen() || select.disabled || select.hidden) return;
    closing = null;
    if (openInstance && openInstance !== api) openInstance.close();
    openInstance = api;
    active = select.selectedIndex;
    if (search) search.value = "";
    delete list.dataset.side;
    trigger.setAttribute("aria-expanded", "true");
    wrap.classList.add("is-open");
    buildList();
    if (SUPPORTS_POPOVER) { if (!list.matches(":popover-open")) list.showPopover(); }
    else list.hidden = false;
    place();
    setActive(active);
    if (search) list.style.blockSize = `${list.offsetHeight}px`;
    list.inert = false;
    // Touch keyboards would cover the list; there the field waits for a tap.
    if (search && !coarse.matches) search.focus({ preventScroll: true });
    if (reduceMotion.matches) list.classList.add("is-shown");
    else openingFrame = requestAnimationFrame(() => {
      openingFrame = 0;
      if (isOpen()) list.classList.add("is-shown");
    });
    document.addEventListener("pointerdown", outside, true);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", onScroll, true);
  }
  function close(refocus = false) {
    if (!isOpen()) return;
    cancelAnimationFrame(openingFrame);
    trigger.setAttribute("aria-expanded", "false");
    trigger.removeAttribute("aria-activedescendant");
    wrap.classList.remove("is-open");
    list.classList.remove("is-shown");
    if (search && document.activeElement === search && !refocus) trigger.focus({ preventScroll: true });
    list.inert = true;
    // Fold back toward the field before leaving the top layer.
    const hide = () => {
      if (isOpen() || closing !== exit) return;
      closing = null;
      list.style.blockSize = "";
      if (SUPPORTS_POPOVER) {
        try { list.hidePopover(); } catch {}
      } else list.hidden = true;
    };
    const exit = closing = list.getAnimations().map((animation) => animation.finished);
    if (reduceMotion.matches || !exit.length) hide();
    else void Promise.allSettled(exit).then(hide);
    if (openInstance === api) openInstance = null;
    document.removeEventListener("pointerdown", outside, true);
    window.removeEventListener("resize", place);
    window.removeEventListener("scroll", onScroll, true);
    if (refocus) trigger.focus({ preventScroll: true });
  }
  function onScroll(event) {
    if (event.target !== list) place();
  }
  function outside(event) {
    if (!wrap.contains(event.target)) close();
  }
  function choose(index) {
    const option = select.options[index];
    if (!option || option.disabled) return;
    if (select.selectedIndex !== index) {
      indexDesc.set.call(select, index);
      select.dispatchEvent(new Event("input", { bubbles: true }));
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    render();
  }
  function typeahead(key) {
    clearTimeout(typedTimer);
    typed += key.toLowerCase();
    typedTimer = setTimeout(() => (typed = ""), 600);
    const opts = options();
    const start = isOpen() ? active : select.selectedIndex;
    const ordered = [...opts.keys()].map((n) => (start + (typed.length === 1 ? 1 : 0) + n) % opts.length);
    const hit = ordered.find((n) => !opts[n].disabled && opts[n].textContent.trim().toLowerCase().startsWith(typed));
    if (hit === undefined) return;
    if (isOpen()) setActive(hit);
    else choose(hit);
  }

  trigger.addEventListener("click", () => (isOpen() ? close() : open()));
  trigger.addEventListener("keydown", (event) => keydown(event, false));
  function keydown(event, fromSearch) {
    const { key } = event;
    const opened = isOpen();
    if (key === "Escape" && opened) {
      event.preventDefault();
      event.stopPropagation();
      close(true);
      return;
    }
    if (!opened) {
      if (["ArrowDown", "ArrowUp", "Enter", " "].includes(key) || (event.altKey && key === "ArrowDown")) {
        event.preventDefault();
        open();
        return;
      }
    } else if (key === "ArrowDown" || key === "ArrowUp") {
      event.preventDefault();
      if (event.altKey) { choose(active); close(true); return; }
      setActive(step(active, key === "ArrowDown" ? 1 : -1));
      return;
    } else if (key === "Home" || key === "End" || key === "PageUp" || key === "PageDown") {
      event.preventDefault();
      setActive(key === "Home" || key === "PageUp" ? step(-1, 1) : step(options().length, -1));
      return;
    } else if (key === "Enter" || (key === " " && !fromSearch)) {
      if (key === " " && typed) { event.preventDefault(); typeahead(" "); return; }
      event.preventDefault();
      if (event.isComposing) return;
      if (active >= 0) choose(active);
      close(true);
      return;
    } else if (key === "Tab") {
      if (fromSearch) { event.preventDefault(); close(true); return; }
      close();
      return;
    }
    if (fromSearch) return;
    if (key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey && key !== " ") {
      event.preventDefault();
      if (search && opened) {
        search.focus({ preventScroll: true });
        search.value += key;
        filter();
        return;
      }
      typeahead(key);
    }
  }
  function filter() {
    for (const item of list.querySelectorAll(".sn-select-option"))
      item.hidden = !matches(select.options[Number(item.dataset.index)]);
    list.classList.toggle("is-empty", !items().length);
    setActive(active);
  }
  if (search) {
    search.addEventListener("keydown", (event) => keydown(event, true));
    search.addEventListener("input", filter);
  }
  list.addEventListener("pointermove", (event) => {
    const item = event.target.closest(".sn-select-option");
    if (item && Number(item.dataset.index) !== active) setActive(Number(item.dataset.index), false);
  });
  list.addEventListener("mousedown", (event) => {
    if (event.target !== search) event.preventDefault();
  });
  list.addEventListener("click", (event) => {
    const item = event.target.closest(".sn-select-option");
    if (!item || item.getAttribute("aria-disabled") === "true") return;
    choose(Number(item.dataset.index));
    close(true);
  });
  select.addEventListener("change", render);
  new MutationObserver(render).observe(select, {
    childList: true,
    subtree: true,
    characterData: true,
    attributes: true,
    attributeFilter: ["disabled", "hidden", "label", "selected"],
  });
  // Programmatic `select.value = …` fires no event; mirror it as well.
  Object.defineProperty(select, "value", {
    configurable: true,
    get: () => valueDesc.get.call(select),
    set: (v) => { valueDesc.set.call(select, v); render(); },
  });
  Object.defineProperty(select, "selectedIndex", {
    configurable: true,
    get: () => indexDesc.get.call(select),
    set: (v) => { indexDesc.set.call(select, v); render(); },
  });
  const api = { close };
  render();
}

function enhanceAll(root = document) {
  for (const select of root.querySelectorAll("select:not([data-sn-select])")) enhance(select);
}
enhanceAll();
new MutationObserver((records) => {
  for (const record of records)
    for (const node of record.addedNodes)
      if (node.nodeType === 1) {
        if (node.matches("select")) enhance(node);
        else if (node.querySelector?.("select")) enhanceAll(node);
      }
}).observe(document.documentElement, { childList: true, subtree: true });
