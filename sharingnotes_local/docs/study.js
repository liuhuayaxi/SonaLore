import { accountSync, accountReady } from "./account-sync.js?v=guest-1";
const PREFIX = "shared-course-notes.study.v1.";
const DAY_MS = 86400000;
const BEIJING_OFFSET_MS = 8 * 3600000;
export const dayKey = (date) =>
  new Date(date.getTime() + BEIJING_OFFSET_MS).toISOString().slice(0, 10);
export function splitDays(start, end) {
  const parts = [];
  while (start < end) {
    const next = (Math.floor((start + BEIJING_OFFSET_MS) / DAY_MS) + 1) * DAY_MS - BEIJING_OFFSET_MS;
    const until = Math.min(end, next);
    parts.push([dayKey(new Date(start)), until - start]);
    start = until;
  }
  return parts;
}
// Monotonic intervals avoid wall-clock adjustments; skip suspended timer gaps.
export function createStudyClock({
  monotonic = () => performance.now(),
  wall = () => Date.now(),
  add,
}) {
  let active = false,
    last = monotonic();
  function flush() {
    const now = monotonic(),
      elapsed = now - last;
    last = now;
    if (active && elapsed > 0 && elapsed <= 30000) {
      const end = wall();
      for (const [day, ms] of splitDays(end - elapsed, end)) add(day, ms);
    }
  }
  return {
    flush,
    setActive(value) {
      flush();
      active = Boolean(value);
    },
    isActive: () => active,
  };
}
export function readStudyDays(storage) {
  const days = {};
  try {
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i);
      if (!key?.startsWith(PREFIX)) continue;
      let data;
      try {
        data = JSON.parse(storage.getItem(key));
      } catch {
        continue;
      }
      for (const [day, ms] of Object.entries(data || {}))
        if (/^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(ms) && ms > 0)
          days[day] = (days[day] || 0) + ms;
    }
  } catch {}
  return days;
}
export function duration(ms) {
  const minutes = Math.floor(ms / 60000);
  if (!minutes) return ms > 0 ? "不足 1 分钟" : "0 分钟";
  return minutes >= 60
    ? `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分钟`
    : `${minutes} 分钟`;
}
export function initStudy({ onFocus = () => {}, isAIPage = () => false } = {}) {
  const $ = (id) => document.getElementById(id),
    dialog = $("study-dialog");
  let saved = true,
    alive = true,
    selected = dayKey(new Date()),
    month = selected.slice(0, 7);
  const account = accountSync();
  const clock = createStudyClock({
    add(day, ms) {
      if (account.user?.id.startsWith('test:')) return;
      onFocus(ms);
      // Sub-millisecond slices (two focus events back to back) round to 0,
      // which the server rejects; skip them instead of queueing them.
      const whole = Math.round(ms);
      if (!account.user || whole < 1) return;
      try {
        account.put("study", "", { day, ms: whole, ...(isAIPage() && { source: "ai" }) });
        saved = true;
      } catch {
        saved = false;
      }
    },
  });
  function totals() {
    return account.study;
  }
  function render() {
    const days = totals(),
      today = dayKey(new Date());
    $("study-today").textContent = duration(days[today] || 0);
    $("study-button").title =
      `今日专注 ${duration(days[today] || 0)} · 查看复习热力图`;
    if (!dialog.open) return;
    $("study-state").textContent = saved
      ? clock.isActive()
        ? "正在计时 · 页面可见且有焦点"
        : "已暂停 · 返回此页面继续计时"
      : "浏览器未允许保存，当前时长仅在本页保留";
    $("study-total").textContent = duration(
      Object.values(days).reduce((a, b) => a + b, 0),
    );
    let monthTotal = 0,
      count = 0;
    const [year, number] = month.split("-").map(Number),
      start = new Date(Date.UTC(year, number - 1, 1)),
      end = Date.UTC(year, number, 1);
    const grid = $("study-grid"),
      focusedDay = document.activeElement?.dataset?.day;
    grid.replaceChildren();
    for (let i = 0; i < (start.getUTCDay() + 6) % 7; i++) {
      const blank = document.createElement("span");
      blank.className = "study-blank";
      grid.append(blank);
    }
    for (
      let date = new Date(start);
      date < end;
      date.setUTCDate(date.getUTCDate() + 1)
    ) {
      const day = date.toISOString().slice(0, 10),
        ms = days[day] || 0,
        future = day > today;
      monthTotal += ms;
      if (ms > 0) count++;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "study-day";
      button.dataset.day = day;
      button.classList.toggle("is-today", day === today);
      button.dataset.level =
        ms === 0
          ? "0"
          : ms < 15 * 60000
            ? "1"
            : ms < 30 * 60000
              ? "2"
              : ms < 60 * 60000
                ? "3"
                : "4";
      button.disabled = future;
      button.textContent = date.getUTCDate();
      button.title = `${day} · ${duration(ms)}`;
      button.setAttribute("aria-label", button.title);
      button.setAttribute("aria-pressed", String(day === selected));
      button.onclick = () => {
        selected = day;
        render();
      };
      grid.append(button);
      if (day === focusedDay) button.focus({ preventScroll: true });
    }
    $("study-month").value = month;
    $("study-month").max = today.slice(0, 7);
    $("study-next").disabled = month >= today.slice(0, 7);
    $("study-month-total").textContent = duration(monthTotal);
    $("study-days").textContent = count + " 天";
    $("study-detail").textContent =
      `${selected} · ${duration(days[selected] || 0)}`;
  }
  function sync() {
    clock.setActive(
      alive && document.visibilityState === "visible" && document.hasFocus(),
    );
    render();
  }
  window.addEventListener("focus", sync);
  window.addEventListener("blur", () => {
    clock.setActive(false);
    render();
  });
  document.addEventListener("visibilitychange", sync);
  window.addEventListener("pagehide", () => {
    clock.setActive(false);
    alive = false;
  });
  window.addEventListener("pageshow", () => {
    alive = true;
    sync();
  });
  window.addEventListener("storage", render);
  setInterval(() => {
    clock.flush();
    render();
  }, 5000);
  function changeMonth(value) {
    const today = dayKey(new Date());
    if (!/^\d{4}-\d{2}$/.test(value) || value > today.slice(0, 7))
      return;
    month = value;
    selected =
      month === today.slice(0, 7)
        ? today
        : month + "-01";
    render();
  }
  function stepMonth(step) {
    const [year, number] = month.split("-").map(Number);
    changeMonth(new Date(Date.UTC(year, number - 1 + step, 1)).toISOString().slice(0, 7));
  }
  $("study-prev").onclick = () => stepMonth(-1);
  $("study-next").onclick = () => stepMonth(1);
  $("study-month").onchange = (event) => changeMonth(event.target.value);
  $("study-current").onclick = () =>
    changeMonth(dayKey(new Date()).slice(0, 7));
  $("study-button").onclick = () => {
    clock.flush();
    dialog.showModal();
    render();
  };
  $("close-study").onclick = () => dialog.close();
  dialog.addEventListener("close", () =>
    $("study-button").focus({ preventScroll: true }),
  );
  sync();
  window.addEventListener("account-sync", render);
  void accountReady().then(render);
  return clock;
}
