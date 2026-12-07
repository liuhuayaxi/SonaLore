import { GUIDE_PREFERENCE } from "./site-guide-state.js?v=guide-2";
const wholeQuestion = "这篇笔记可以从哪里开始复习？";
const quoteQuestion = "我选的是哪一节里的哪句话？";
const sectionNames = ["打开笔记", "整篇提问", "原文批注", "查看用量"];
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const $ = (id) => document.getElementById(id);
const find = (selector) => document.querySelector(selector);
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function sampleText(block) {
  if (!block) return null;
  const walk = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
  let node, fallback, first;
  while ((node = walk.nextNode())) {
    if (node.parentElement.closest("a,button,[data-annot-ui],.katex,.math-pending")) continue;
    const text = node.textContent.trim();
    if (!text) continue;
    const start = node.textContent.indexOf(text);
    const sentence = text.match(/^[^。！？；\n]+[。！？；]?/u)?.[0] || text;
    let length = sentence.length;
    if (length > 48) {
      const clause = [...sentence.slice(0, 48).matchAll(/[，。；,]/gu)].at(-1);
      length = clause && clause.index >= 8 ? clause.index + 1 : 48;
    }
    const sample = { node, start, length };
    // Prefer a complete short sentence, even when a paragraph starts with a label.
    if (sentence.length >= 8 && sentence.length <= 48 && /[。！？；]$/u.test(sentence)) return sample;
    if (length >= 8) fallback ??= sample;
    first ??= sample;
  }
  return fallback || first;
}

function sampleBlock() {
  const blocks = document.querySelectorAll("#note-body :is(p,li,blockquote,h2,h3)[data-block-id]");
  let fallback, passage, candidates = 0;
  for (const block of blocks) {
    const sample = sampleText(block);
    if (!sample) continue;
    if (sample.length >= 12 && block.matches("p,li") && !/^(课程|课次|日期)[：:]/.test(block.textContent.trim())) {
      passage ??= block;
      candidates++;
      if (/[。！？；]$/u.test(sample.node.textContent.slice(sample.start, sample.start + sample.length))) return block;
    }
    fallback ??= block;
    // Keep the exercise near the beginning of the note.
    if (candidates >= 6) return passage;
  }
  return passage || fallback;
}

export function initSiteGuide({ sync, ai, annotations, showTimeline, endTimeline, noteReady, onExit }) {
  const coach = $("site-guide"), pointer = $("guide-pointer");
  const start = $("guide-start"), play = $("guide-play");
  const spotlight = $("guide-spotlight"), focusFrame = spotlight.querySelector(".guide-focus-frame");
  const actionLabel = spotlight.querySelector(".guide-action-label"), card = coach.querySelector(".guide-card");
  let stage = "", owner = "", automatic = false, dismissedFor = "";
  let playing = false, run = 0, timer = 0, acting = false, frame = 0;
  let current = null, target = null, paragraph = null, answered = false;
  let listeners, cue, gesture, lastPointer;
  let dragging = false, typing = false;
  const select = $("guide-select");
  const copy = coach.querySelector(".guide-copy");
  const root = $("note-body");
  const observer = new MutationObserver((changes) => {
    if (changes.some((change) => !coach.contains(change.target))) schedule();
  });

  const sizeObserver = new ResizeObserver(schedule);

  function movePointer(x, y) {
    pointer.removeAttribute("hidden");
    pointer.style.transform = `translate(${x}px,${y}px)`;
    lastPointer = { x, y };
  }

  function tween(ms, live, draw) {
    if (reducedMotion.matches) {
      if (live()) draw(1);
      return Promise.resolve();
    }
    const from = performance.now();
    return new Promise(resolve => {
      function tick(now) {
        if (!live()) return resolve();
        const t = Math.min(1, (now - from) / ms);
        draw(t * t * (3 - 2 * t));
        if (t < 1) requestAnimationFrame(tick);
        else resolve();
      }
      requestAnimationFrame(tick);
    });
  }

  function approach(point, live) {
    const from = lastPointer || { x: innerWidth * .5, y: innerHeight * .62 };
    const to = point();
    const distance = Math.hypot(to.x - from.x, to.y - from.y);
    return tween(Math.min(620, 240 + distance * .33), live, t => {
      const end = point();
      movePointer(from.x + (end.x - from.x) * t, from.y + (end.y - from.y) * t);
    });
  }

  function sampleRange() {
    const sample = sampleText(paragraph);
    if (!sample) return null;
    const range = document.createRange();
    range.setStart(sample.node, sample.start);
    range.setEnd(sample.node, sample.start + sample.length);
    return range;
  }

  function clearCue() {
    CSS.highlights?.delete("sn-guide-cue");
    cue = null;
  }

  const ease = (t) => 1 - Math.pow(1 - t, 3);
  const lerp = (a, b, t) => ({ left: a.left + (b.left - a.left) * t, top: a.top + (b.top - a.top) * t, right: a.right + (b.right - a.right) * t, bottom: a.bottom + (b.bottom - a.bottom) * t });
  const clamp = (value, min, max) => Math.max(min, Math.min(value, max));
  const overlap = (x, y, w, h, r, pad = 0) =>
    Math.max(0, Math.min(x + w + pad, r.right) - Math.max(x - pad, r.left)) *
    Math.max(0, Math.min(y + h + pad, r.bottom) - Math.max(y - pad, r.top));
  // What is drawn now; the frame and the card glide from here to each new goal.
  let frameRect = null, morph = null, side = "", cardAt = null, followUntil = 0, following = false;

  function usageRegion() {
    return find("#account-ai-statistics [data-free-calls]:not([hidden])") || $("account-ai-statistics-title");
  }
  function contextOf() {
    if (current.id === "close-chat") return $("ai-messages").lastElementChild;
    if (current.id === "close-card") return target.closest(".annot-card");
    if (current.id === "done") return usageRegion();
    return null;
  }

  function actionText() {
    if (current.action === "select") return playing ? "从这里拖选原句" : "拖选或轻点这句";
    if (current.action.startsWith("type-")) return "在这里输入问题";
    const labels = {
      note: "点此打开笔记", "open-chat": "点此打开 AI 提问", "send-chat": "点此发送",
      "close-chat": "点此收起对话", compose: "点「自己提问」", "send-inline": "点此发送",
      "close-card": "点此收起批注", settings: "点此打开设置", account: "点此进入账号", done: "在这里看用量",
    };
    return labels[current.id] || "点这里";
  }

  // The lit area: the control, plus the content the step asks the reader to look at.
  function spotGoal(view) {
    const r = (cue || target).getBoundingClientRect();
    // A control that just left the page (the timeline after opening a note) has no box.
    if (!target.isConnected || (!r.width && !r.height)) return null;
    const content = contextOf()?.getBoundingClientRect() || r;
    const pad = current.action === "select" ? 7 : 5;
    const rect = {
      left: Math.max(view.left + 2, Math.min(content.left, r.left) - pad),
      top: Math.max(view.top + 2, Math.min(content.top, r.top) - pad),
      right: Math.min(view.right - 2, Math.max(content.right, r.right) + pad),
      bottom: Math.min(view.bottom - 2, Math.max(content.bottom, r.bottom) + pad),
    };
    return rect.left < rect.right && rect.top < rect.bottom ? { rect, anchor: current.id === "done" ? content : r } : null;
  }

  function place(changed = false) {
    const v = window.visualViewport;
    const gap = 14, now = performance.now();
    const left = (v?.offsetLeft || 0) + gap, top = (v?.offsetTop || 0) + gap;
    const right = left + (v?.width || innerWidth) - gap * 2;
    const bottom = top + (v?.height || innerHeight) - gap * 2;
    const view = { left: left - gap, top: top - gap, right: right + gap, bottom: bottom + gap };
    const goal = target ? spotGoal(view) : null;
    const w = coach.offsetWidth, h = coach.offsetHeight;
    let x = (left + right - w) / 2, y = (top + bottom - h) / 2, adjacent = false;
    if (current.id !== "welcome") {
      const toolbar = find(".annot-toolbar:not(.is-leaving)");
      const avoid = [target, toolbar, target?.closest(".annot-card"), contextOf()]
        .filter(Boolean).map((n) => n.getBoundingClientRect());
      if (toolbar && cue) avoid.push(cue.getBoundingClientRect());
      const passage = toolbar && paragraph?.isConnected ? paragraph.getBoundingClientRect() : null;
      const fits = (cx, cy) => cx >= left && cx + w <= right && cy >= top + 50 && cy + h <= bottom &&
        !avoid.some((r) => overlap(cx, cy, w, h, r, 6) > 0);
      if (goal && innerWidth > 760) {
        // Sit beside the lit control so the instruction and the action share one glance.
        // Inside the floating composer, dock beside the whole composer, not just its field.
        const host = toolbar?.contains(target) ? toolbar.getBoundingClientRect() : null;
        const g = host ? { left: Math.min(goal.rect.left, host.left), top: Math.min(goal.rect.top, host.top), right: Math.max(goal.rect.right, host.right), bottom: Math.max(goal.rect.bottom, host.bottom) } : goal.rect;
        const space = 16;
        const spots = {
          below: [clamp(g.left, left, right - w), g.bottom + space],
          above: [clamp(g.left, left, right - w), g.top - space - h],
          left: [g.left - space - w, clamp(g.top, top + 50, bottom - h)],
          right: [g.right + space, clamp(g.top, top + 50, bottom - h)],
        };
        for (const name of [side, "below", "above", "left", "right"]) {
          if (!name || !fits(...spots[name]) || overlap(...spots[name], w, h, g) > 0) continue;
          [x, y] = spots[name];
          side = name;
          adjacent = true;
          break;
        }
      }
      if (!adjacent) {
        side = "";
        // Dock in the corner that hides the least of the selection, toolbar, composer or answer.
        const corners = innerWidth > 760
          ? [[left, bottom - h], [right - w, bottom - h], [left, top + 58], [right - w, top + 58]]
          : [[x, bottom - h], [x, top + 58]];
        const cost = ([cx, cy]) => avoid.reduce((sum, r) => sum + overlap(cx, cy, w, h, r, gap), 0) +
          (passage ? .08 * overlap(cx, cy, w, h, passage, gap) : 0) + (goal ? .5 * overlap(cx, cy, w, h, goal.rect, gap) : 0);
        [x, y] = corners.reduce((a, b) => cost(b) < cost(a) ? b : a);
      }
    }
    x = Math.round(Math.max(left, Math.min(x, right - w)));
    y = Math.round(Math.max(top, Math.min(y, bottom - h)));
    if (changed && cardAt && !reducedMotion.matches) {
      const from = coach.getBoundingClientRect();
      for (const a of coach.getAnimations()) if (a.id === "guide-move") a.cancel();
      if (Math.hypot(from.left - x, from.top - y) > 2) {
        const move = coach.animate([{ translate: `${from.left - x}px ${from.top - y}px` }, { translate: "0 0" }],
          { duration: 320, easing: "cubic-bezier(.22,1,.36,1)" });
        move.id = "guide-move";
      }
    }
    coach.style.left = x + "px";
    coach.style.top = y + "px";
    cardAt = { x, y };
    drawSpotlight(goal, changed, now, { left: x, top: y, right: x + w, bottom: y + h }, view, adjacent);
    return { top: y, bottom: y + h };
  }

  function drawSpotlight(goal, changed, now, dock, view, adjacent) {
    if (current.id === "welcome" || (!goal && !frameRect)) {
      if (!spotlight.hidden) fadeSpotlight();
      frameRect = morph = null;
      return;
    }
    // Between targets the page stays dimmed; the opening closes to a point and reopens.
    const empty = !goal;
    const to = goal ? goal.rect : (() => {
      const cx = (frameRect.left + frameRect.right) / 2, cy = (frameRect.top + frameRect.bottom) / 2;
      // Keep a sliver: a zero-size box paints no shadow, which would drop the dim.
      return { left: cx - 1, right: cx + 1, top: cy - 1, bottom: cy + 1 };
    })();
    if (spotlight.hidden) {
      spotlight.hidden = false;
      for (const a of spotlight.getAnimations()) a.cancel();
      if (!reducedMotion.matches) spotlight.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 320, easing: "ease-out" });
      frameRect = null;
    }
    const toggled = empty !== focusFrame.classList.contains("is-empty");
    if ((changed || toggled) && frameRect && !reducedMotion.matches) morph = { from: frameRect, start: now, duration: 440 };
    let rect = to;
    if (morph) {
      const t = Math.min(1, (now - morph.start) / morph.duration);
      rect = lerp(morph.from, to, ease(t));
      if (t >= 1) {
        morph = null;
        if (!empty && !reducedMotion.matches) focusFrame.animate(
          [{ outlineOffset: "9px", outlineColor: "rgb(36 118 83 / 0)" }, { outlineOffset: "2px", outlineColor: "rgb(36 118 83)" }],
          { duration: 420, easing: "cubic-bezier(.22,1,.36,1)" });
      } else follow();
    }
    frameRect = rect;
    focusFrame.classList.toggle("is-empty", empty);
    focusFrame.style.left = rect.left + "px";
    focusFrame.style.top = rect.top + "px";
    focusFrame.style.width = (rect.right - rect.left) + "px";
    focusFrame.style.height = (rect.bottom - rect.top) + "px";
    placeLabel(goal, dock, view, !adjacent && !morph && !empty);
  }

  // The short label marks the control only when the card had to dock away from it.
  function placeLabel(goal, dock, view, wanted) {
    const text = actionText();
    if (actionLabel.textContent !== text) actionLabel.textContent = text;
    let spot = null;
    if (wanted && goal) {
      const r = goal.anchor, pad = current.action === "select" ? 7 : 5;
      const w = actionLabel.offsetWidth, h = actionLabel.offsetHeight, gap = 11;
      const firstLine = current.action === "select" ? cue?.getClientRects()[0] : null;
      const cx = firstLine ? firstLine.left + 5 : (r.left + r.right) / 2;
      const cy = firstLine ? firstLine.top + firstLine.height / 2 : (r.top + r.bottom) / 2;
      const x = clamp(cx - w / 2, view.left + 5, view.right - w - 5);
      const y = clamp(cy - h / 2, view.top + 5, view.bottom - h - 5);
      spot = [
        { x, y: r.top - pad - gap - h, side: "above" }, { x, y: r.bottom + pad + gap, side: "below" },
        { x: r.right + pad + gap, y, side: "right" }, { x: r.left - pad - gap - w, y, side: "left" },
      ].find((p) => p.x >= view.left + 2 && p.x + w <= view.right - 2 && p.y >= view.top + 2 && p.y + h <= view.bottom - 2 &&
        (p.x + w + 4 <= dock.left || p.x >= dock.right + 4 || p.y + h + 4 <= dock.top || p.y >= dock.bottom + 4));
      if (spot) {
        const vertical = spot.side === "above" || spot.side === "below";
        actionLabel.style.setProperty("--tip", (vertical ? clamp(cx - spot.x, 10, w - 10) : clamp(cy - spot.y, 8, h - 8)) + "px");
        actionLabel.dataset.side = spot.side;
        actionLabel.style.left = spot.x + "px";
        actionLabel.style.top = spot.y + "px";
      }
    }
    actionLabel.toggleAttribute("data-shown", !!spot);
  }

  function fadeSpotlight() {
    if (reducedMotion.matches) { spotlight.hidden = true; return; }
    if (spotlight.getAnimations().some((animation) => animation.id === "guide-fade")) return;
    const fade = spotlight.animate([{ opacity: getComputedStyle(spotlight).opacity }, { opacity: 0 }],
      { duration: 240, easing: "ease-in", fill: "forwards" });
    fade.id = "guide-fade";
    fade.finished.then(() => {
      fade.cancel();
      if (!frameRect && !morph) spotlight.hidden = true;
    }, () => {});
  }

  // Track moving targets (a drawer sliding in, a card growing) for a moment
  // after each step so the frame and the card arrive together with them.
  function moving(node) {
    return !!node && document.getAnimations().some((a) => {
      const el = a.effect?.target;
      return a.playState === "running" && el?.nodeType === 1 && el !== coach && !coach.contains(el) &&
        (el.contains(node) || node.contains(el)) && a.effect.getComputedTiming().endTime !== Infinity;
    });
  }
  function follow(ms = 0) {
    followUntil = Math.max(followUntil, performance.now() + ms);
    if (following) return;
    following = true;
    requestAnimationFrame(function tick(now) {
      if (!stage || !current) { following = false; return; }
      place();
      if (morph || now < followUntil || moving(target)) requestAnimationFrame(tick);
      else following = false;
    });
  }
  async function settle(node, live) {
    const until = performance.now() + 1000;
    while (live() && moving(node) && performance.now() < until) await new Promise((resolve) => requestAnimationFrame(resolve));
  }

  function mark(node) {
    if (target === node) return;
    if (target) {
      delete target.dataset.guideTarget;
      delete target.dataset.guidePassage;
      const ids = (target.getAttribute("aria-describedby") || "").split(/\s+/).filter(id => id && id !== "guide-hint");
      if (ids.length) target.setAttribute("aria-describedby", ids.join(" "));
      else target.removeAttribute("aria-describedby");
    }
    if (target) sizeObserver.unobserve(target);
    clearCue();
    target = node;
    if (!target) return;
    sizeObserver.observe(target);
    target.dataset.guideTarget = "";
    if (current.action === "select") {
      target.dataset.guidePassage = "";
      cue = sampleRange();
      if (cue && CSS.highlights) CSS.highlights.set("sn-guide-cue", new Highlight(cue));
    }
    const previous = target.getAttribute("aria-describedby");
    target.setAttribute("aria-describedby", previous ? previous + " guide-hint" : "guide-hint");
  }

  function mount(host) {
    if (coach.parentElement !== host) {
      coach.hidePopover?.();
      host.append(coach);
    }
    coach.hidden = false;
    if (coach.showPopover && !coach.matches(":popover-open")) coach.showPopover();
  }

  const step = (id, target, title, hint, action = "click") => ({ id, target, title, hint, action });

  function nextStep() {
    if (stage === "welcome") return step("welcome", null, "在页面上走一遍", "从打开一篇笔记，到选句提问、查看用量。可以自己操作，也可以观看演示。", "");
    const modal = find("dialog:modal:not([data-closing])");
    if (modal && !(stage === "usage" && modal.id === "settings-dialog") && !(stage === "chat" && modal.id === "ai-drawer")) {
      const close = modal.querySelector('button[aria-label^="关闭"], button[id^="close-"], .annot-close');
      return step("return", close, "回到练习", "先收起当前面板，继续刚才的操作。");
    }
    if (!noteReady() && stage !== "usage") {
      if (!$("reader-shell").hidden) {
        if (!$("load-error").hidden) return step("retry", find("#load-error button"), "重新打开笔记", "这篇笔记加载失败，点页面上的「重试」。");
        return step("loading", null, "正在打开笔记", "正文加载后就可以练习提问。", "");
      }
      if ($("workspace").hidden) return step("workspace", $("view-workspace"), "回到工作台", "点击顶部的工作台图标。");
      const card = find("#workspace-timeline [data-open-note]");
      if (!card) return step("all-notes", find(".brand"), "查看全部笔记", "点左上角的「一起复习」，回到全部课程的时间线。");
      return step("note", card, "打开一篇笔记", "点亮起的卡片，打开这篇笔记。");
    }
    if (stage === "lesson") stage = "chat";
    if (stage === "chat") {
      if (!$("ai-drawer").open) {
        if (!answered) return step("open-chat", $("ai-chat-button"), "打开 AI 提问", "点顶栏的星形按钮，给正在阅读的笔记提问。");
        stage = "inline";
      } else if (!$("ai-stop").hidden) {
        return step("wait-chat", $("ai-stop"), "等待回复", "回复会出现在你的问题下方，生成时可以点「停止」。", "");
      } else if (answered) {
        return step("close-chat", $("close-ai"), "读完回复，收起面板", "示例回复就在你的问题下方。点右上角的关闭按钮，回到正文。");
      } else if (find("#ai-messages .error button")) {
        return step("retry-chat", find("#ai-messages .error button"), "示例已停止", "点击「重试」继续练习。", "");
      } else if (typing || !$("ai-question").value.trim()) {
        return step("type-chat", $("ai-question"), "在输入框里写问题", "试着输入「" + wholeQuestion + "」", "type-chat");
      } else {
        return step("send-chat", $("ai-send"), "发送这个问题", "点击发送，看看回复在对话里出现的位置。");
      }
    }
    if (stage === "review") {
      const close = find('.annot-card[data-practice] .annot-close');
      if (close) return step("close-card", close, "在原文旁读回复", "回复挂在这句话旁边；句末的小圆点能随时再打开它。读完后收起卡片。");
      stage = "usage";
    }
    if (stage === "inline") {
      const pending = find('.annot-mark[data-status="pending"], .annot-line[data-status="pending"]');
      if (pending) {
        const card = find(`.annot-pop[data-id="${CSS.escape(pending.dataset.id)}"] .annot-card`) || find(".annot-card");
        return step("wait-inline", card || pending, "等待回复", "回复会直接写在这句话旁边的卡片里。", "");
      }
      const toolbar = find(".annot-toolbar:not(.is-leaving)");
      if (toolbar && !toolbar.classList.contains("is-shared")) {
        const field = toolbar.querySelector("textarea");
        if (field) {
          if (typing || !field.value.trim()) return step("type-inline", field, "针对选中的话提问", "试着输入「" + quoteQuestion + "」", "type-inline");
          return step("send-inline", toolbar.querySelector('[type="submit"]'), "发送原文问题", "点输入框旁的箭头，在原句旁查看回复。");
        }
        return step("compose", toolbar.querySelector('[data-intent="custom"]'), "点「自己提问」", "选中文字后会弹出这个菜单。点「自己提问」，选中的原文会带进提问框。");
      }
      if (!paragraph?.isConnected) paragraph = sampleBlock();
      if (!paragraph) return step("another", $("view-workspace"), "换一篇笔记试试", "这篇没有可选的正文段落。回到工作台，打开另一篇。");
      return step("select-inline", paragraph, "选中一句原文",
        "拖选下划线标出的这句（手机上长按）。也可以直接轻点它。", "select");
    }
    if (!$("settings-dialog").open) {
      return step("settings", $("settings-button"), "打开设置，查看用量", "点亮起的齿轮，在账号设置里查看今天的 AI 用量。");
    }
    if ($("settings-account").hidden) return step("account", find('[data-settings-tab="account"]'), "进入账号设置", "点「账号」查看 AI 统计。");
    const usageHint = $("account-ai-statistics-retry").hidden
      ? "标题右侧的绿色标签显示今天的免费剩余次数和已调用次数。"
      : "统计暂时没有载入。点下方的「重试」可以重新读取，也可以先结束练习。";
    return step("done", $("account-ai-statistics-title"), "在这里查看 AI 用量", usageHint, "finish");
  }

  function section() {
    if (stage === "lesson") return 0;
    if (stage === "chat") return 1;
    if (stage === "inline" || stage === "review") return 2;
    return 3;
  }

  function render() {
    if (!stage) return;
    const next = nextStep();
    const changed = current?.id !== next.id || current.hint !== next.hint || target !== next.target;
    current = next;
    coach.dataset.step = next.id;
    mount(next.target?.closest("dialog[open]:not([data-closing])") || find("dialog:modal:not([data-closing])") || document.body);
    if (changed) {
      if (next.id === "done") stopPlayback();
      if (!playing) pointer.setAttribute("hidden", "");
      mark(next.target);
      $("guide-position").textContent = stage === "welcome" ? "使用指南" : `${section() + 1} / ${sectionNames.length} · ${sectionNames[section()]}`;
      coach.style.setProperty("--guide-progress", String((section() + 1) / sectionNames.length));
      if (!reducedMotion.matches) {
        for (const animation of copy.getAnimations()) animation.cancel();
        copy.animate([{ opacity: .35, transform: "translateY(3px)" }, { opacity: 1, transform: "translateY(0)" }], { duration: 200, easing: "ease-out" });
      }
      $("guide-title").textContent = next.title;
      $("guide-hint").textContent = next.hint;
    }
    select.hidden = next.action !== "select" || playing;
    start.hidden = stage !== "welcome" && next.id !== "done";
    start.textContent = next.id === "done" ? "完成" : "跟着做";
    $("guide-mcp-note").hidden = next.id !== "done";
    play.hidden = next.id === "done";
    play.textContent = playing ? "暂停演示" : stage === "welcome" ? "看演示" : "演示给我看";
    const dock = place(changed);
    if (changed) {
      follow(700);
      if (next.action === "select" && cue && innerWidth <= 760) {
        const rect = cue.getBoundingClientRect();
        const header = find(".topbar").getBoundingClientRect().bottom + 18;
        const above = dock.top - header - 14;
        const below = innerHeight - dock.bottom - 24;
        const areaTop = above >= below ? header : dock.bottom + 14;
        const room = Math.max(above, below);
        if (rect.top < areaTop || rect.bottom > areaTop + room) {
          const y = areaTop + Math.max(0, (room - rect.height) / 2);
          window.scrollBy({ top: rect.top - y, behavior: reducedMotion.matches ? "instant" : "smooth" });
        }
      } else if (target) {
        const rect = target.getBoundingClientRect();
        if (rect.top < 68 || rect.bottom > innerHeight - 14 || next.id === "done")
          target.scrollIntoView({ block: "center", inline: "nearest", behavior: reducedMotion.matches ? "instant" : "smooth" });
      }
      queueAction();
    }
  }

  function schedule() {
    if (stage && !frame) frame = requestAnimationFrame(() => { frame = 0; render(); });
  }

  function queueAction() {
    clearTimeout(timer);
    if (!playing || acting || !current?.action || current.action === "finish") return;
    const reading = ["close-chat", "close-card", "settings"].includes(current.id);
    timer = setTimeout(() => void perform(), reading ? 2900 : 1150);
  }

  async function perform() {
    const entry = current, node = target, token = run;
    if (!playing || acting || !entry || !node?.isConnected) return;
    const live = () => token === run && playing && node.isConnected;
    acting = true;
    try {
      const range = entry.action === "select" ? sampleRange() : null;
      const startPoint = () => {
        if (range) {
          const first = range.getClientRects()[0];
          return { x: first.left + 1, y: first.top + first.height / 2 };
        }
        const r = node.getBoundingClientRect();
        return { x: r.left + Math.min(r.width / 2, 110), y: r.top + Math.min(r.height / 2, 30) };
      };
      await settle(node, live);
      if (!live()) return;
      await approach(startPoint, live);
      if (!live() || current.id !== entry.id) return;
      if (range) {
        const { startContainer, startOffset, endOffset } = range;
        const selection = document.getSelection();
        let previous = -1;
        dragging = true;
        await tween(Math.min(1500, 450 + (endOffset - startOffset) * 21), live, t => {
          const end = Math.round(startOffset + (endOffset - startOffset) * t);
          if (end === previous) return;
          previous = end;
          range.setEnd(startContainer, end);
          selection.removeAllRanges();
          selection.addRange(range);
          const last = [...range.getClientRects()].at(-1);
          if (last) movePointer(last.right, last.top + last.height / 2);
        });
        if (live()) {
          dragging = false;
          annotations.selectPracticeRange(range);
        }
      } else if (entry.action.startsWith("type-")) {
        const message = entry.action === "type-chat" ? wholeQuestion : quoteQuestion;
        typing = true;
        node.focus({ preventScroll: true });
        for (const char of message) {
          if (!live()) return;
          node.value += char;
          node.dispatchEvent(new Event("input", { bubbles: true }));
          if (!reducedMotion.matches) await delay(50);
        }
      } else if (entry.action === "click") {
        node.focus({ preventScroll: true });
        if (!reducedMotion.matches) {
          pointer.firstElementChild.animate(
            [{ transform: "scale(1)" }, { transform: "scale(.75)" }, { transform: "scale(1)" }], 260);
          ripple();
          await delay(140);
          if (!live()) return;
        }
        node.click();
      }
    } finally {
      if (token === run) {
        acting = dragging = typing = false;
        render();
        queueAction();
      }
    }
  }

  function ripple() {
    if (!lastPointer) return;
    const ring = document.createElement("span");
    ring.className = "guide-ripple";
    ring.style.left = lastPointer.x + "px";
    ring.style.top = lastPointer.y + "px";
    coach.append(ring);
    ring.animate([{ scale: .2, opacity: .9 }, { scale: 1, opacity: 0 }], { duration: 520, easing: "cubic-bezier(.22,1,.36,1)" })
      .finished.finally(() => ring.remove());
  }
  // The demo pointer leaves from the button that started it.
  function pointerFrom(button) {
    const r = button.getBoundingClientRect();
    if (r.width) lastPointer = { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }

  function stopPlayback() {
    ++run;
    playing = acting = dragging = typing = false;
    clearTimeout(timer);
    lastPointer = null;
    pointer.setAttribute("hidden", "");
  }

  function finish(completed = false, restore = true) {
    if (!stage) return;
    const wasPracticing = stage && stage !== "welcome";
    stage = "";
    stopPlayback();
    cancelAnimationFrame(frame);
    frame = 0;
    observer.disconnect();
    listeners?.abort();
    gesture = null;
    mark(null);
    sizeObserver.disconnect();
    current = paragraph = null;
    frameRect = morph = cardAt = null;
    side = "";
    const leave = () => {
      if (stage) return;
      spotlight.hidden = true;
      coach.hidePopover?.();
      coach.hidden = true;
      document.body.append(coach);
    };
    if (reducedMotion.matches || coach.hidden) leave();
    else coach.animate([{ opacity: 1 }, { opacity: 0, translate: "0 6px" }], { duration: 200, easing: "ease-in" }).finished.then(leave, leave);
    // Set before leaving practice: restoring the page emits account-sync, which would reopen the guide.
    if (owner && sync.user?.id === owner) dismissedFor = owner;
    if (wasPracticing) {
      document.getSelection()?.removeAllRanges();
      annotations.endPractice();
      ai.endPractice(() => endTimeline(restore && owner === sync.user?.id));
    }
    if (owner && sync.user?.id === owner) {
      if (completed && !sync.get("preference", GUIDE_PREFERENCE)?.seen) {
        try {
          sync.put("preference", GUIDE_PREFERENCE, { seen: true });
          void sync.flush({ keepalive: true });
        } catch { /* Still dismissed for this page when storage is unavailable. */ }
      }
    }
    if ($("settings-dialog").open) $("open-site-guide").focus({ preventScroll: true });
    if (restore && owner === sync.user?.id) onExit?.();
  }

  function open() {
    if (stage) return;
    owner = sync.user?.id;
    if (!owner) return;
    for (const a of coach.getAnimations()) a.cancel();
    stage = "welcome";
    coach.classList.add("is-entering");
    setTimeout(() => coach.classList.remove("is-entering"), 400);
    listeners = new AbortController();
    const options = { signal: listeners.signal };
    for (const event of ["input", "click", "close", "selectionchange"]) document.addEventListener(event, schedule, { ...options, capture: true });
    document.addEventListener("scroll", schedule, { ...options, capture: true, passive: true });
    window.addEventListener("resize", schedule, options);
    window.visualViewport?.addEventListener("resize", schedule, options);
    window.visualViewport?.addEventListener("scroll", schedule, options);
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !event.isComposing) {
        event.preventDefault();
        event.stopImmediatePropagation();
        finish();
      } else if (playing && event.isTrusted && !coach.contains(event.target)) { stopPlayback(); schedule(); }
    }, { ...options, capture: true });
    document.addEventListener("pointerdown", event => {
      if (playing && event.isTrusted && !coach.contains(event.target)) { stopPlayback(); schedule(); }
    }, { ...options, capture: true });
    // Let native drag/long-press and scrolling finish. Only a short tap
    // inside the indicated passage invokes assisted selection.
    root.addEventListener("pointerdown", e => {
      gesture = null;
      if (current?.action !== "select" || !paragraph.contains(e.target) || e.target.closest("a,button,[data-annot-ui]") || !e.isPrimary || e.button !== 0) return;
      gesture = { x: e.clientX, y: e.clientY, time: performance.now() };
    }, options);
    root.addEventListener("pointercancel", () => { gesture = null; }, options);
    root.addEventListener("click", e => {
      const tap = gesture;
      gesture = null;
      if (!tap || current?.action !== "select" || !paragraph.contains(e.target) || performance.now() - tap.time > 450 ||
        Math.hypot(e.clientX - tap.x, e.clientY - tap.y) > 9 || !document.getSelection().isCollapsed) return;
      e.preventDefault();
      e.stopPropagation();
      selectExample();
    }, { ...options, capture: true });
    sizeObserver.observe(card);
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["open", "hidden", "aria-busy"] });
    render();
    $("guide-title").focus({ preventScroll: true });
  }

  function selectExample() {
    if (current?.action !== "select" || !paragraph?.isConnected) return;
    const range = sampleRange();
    if (range) annotations.selectPracticeRange(range);
  }

  function begin(autoplay) {
    if (!ai.beginPractice(() => { answered = true; schedule(); })) {
      $("guide-hint").textContent = "当前 AI 正在回答，等回复结束后即可开始练习。";
      return;
    }
    if (!showTimeline()) {
      ai.endPractice();
      $("guide-hint").textContent = "课程目录还在加载，请稍后再点一次。";
      return;
    }
    annotations.beginPractice({
      canSelect: () => stage === "inline",
      isDragging: () => dragging,
      onAnswer() { stage = "review"; schedule(); },
    });
    $("settings-dialog").close();
    if ($("ai-drawer").open) $("close-ai").click();
    answered = false;
    stage = "lesson";
    playing = autoplay;
    if (autoplay) pointerFrom(play);
    render();
    if (!autoplay) target?.focus({ preventScroll: true });
  }

  function maybeOpen() {
    $("open-site-guide").hidden = !sync.user;
    if (stage && owner !== sync.user?.id) finish(false);
    if (!automatic || stage || !sync.user || document.hidden || dismissedFor === sync.user.id || find("dialog:modal:not([data-closing])") || sync.get("preference", GUIDE_PREFERENCE)?.seen) return;
    open();
  }
  select.onclick = selectExample;
  // Pressing the guide card must not drop the reader's text selection.
  coach.addEventListener("mousedown", (event) => event.preventDefault());
  $("open-site-guide").onclick = open;
  $("close-site-guide").onclick = () => finish();
  start.onclick = () => {
    if (stage === "welcome") begin(false);
    else if (current?.id === "done") finish(true);
  };
  play.onclick = () => {
    if (stage === "welcome") return begin(true);
    if (playing) stopPlayback();
    else {
      playing = true;
      pointerFrom(play);
    }
    render();
    queueAction();
  };
  window.addEventListener("account-sync", maybeOpen);
  document.addEventListener("close", maybeOpen, true);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && playing) { stopPlayback(); schedule(); }
    else maybeOpen();
  });
  return {
    get active() { return !!stage; },
    leaveForNavigation() { if (stage) finish(false, false); },
    noteLoaded() { paragraph = null; schedule(); },
    start({ replay = false } = {}) { automatic = true; if (replay) open(); else maybeOpen(); },
  };
}
