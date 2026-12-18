import { accountSync, accountReady } from "./account-sync.js?v=guest-1";
import { loadingIndicator } from "./loading.js?v=qa-1";
import { renderAIUsage } from "./ai-usage-view.js?v=free-calls-1";
const $ = (id) => document.getElementById(id),
  sync = accountSync();
const accountUsage = $("account-ai-statistics");
const usageBadge = accountUsage.querySelector("[data-free-calls]");
const usageStatus = accountUsage.querySelector("[data-ai-usage-status]");
const usageRetry = $("account-ai-statistics-retry");
let usageUser, usageRequest, usageResetTimer;

async function loadAccountUsage(force = false) {
  const userId = sync.user?.id;
  if (!$("settings-dialog").open || $("settings-account").hidden || !userId) return;
  if (!force && usageUser === userId) return;
  usageRequest?.abort();
  clearTimeout(usageResetTimer);
  const request = new AbortController();
  usageUser = userId;
  usageRequest = request;
  usageBadge.hidden = accountUsage.querySelector("[data-ai-usage-summary]").hidden = true;
  usageStatus.hidden = false;
  usageStatus.replaceChildren(loadingIndicator("读取 AI 统计"));
  usageRetry.hidden = true;
  try {
    const response = await fetch("/sharingnotes/api/ai/usage", {
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(15000)]),
    });
    if (!response.ok) throw Error("usage");
    const usage = await response.json();
    if (usageRequest !== request) return;
    renderAIUsage(accountUsage, usage);
    usageRetry.hidden = true;
    const resetAt = usage.giftedQuota?.resetAt;
    if (resetAt) usageResetTimer = setTimeout(() => {
      usageUser = undefined;
      void loadAccountUsage();
    }, Math.max(0, resetAt - Date.now()) + 500);
  } catch {
    if (usageRequest !== request) return;
    renderAIUsage(accountUsage, null);
    usageRetry.hidden = false;
  }
}

export function openSettings(tab = "account") {
  const dialog = $("settings-dialog");
  selectTab(tab);
  if (!dialog.open) dialog.showModal();
  void loadAccountUsage();
}
const quietMotion = matchMedia("(prefers-reduced-motion: reduce)");
function selectTab(tab) {
  for (const panel of document.querySelectorAll("[data-settings-panel]")) {
    const show = panel.dataset.settingsPanel === tab;
    // A newly chosen panel slides in from the side of the tab list.
    if (show && panel.hidden && $("settings-dialog").open && !quietMotion.matches)
      panel.animate([{ opacity: 0, translate: "10px 0" }, { opacity: 1, translate: "0 0" }], { duration: 260, easing: "cubic-bezier(.22,1,.36,1)" });
    panel.hidden = !show;
  }
  for (const button of document.querySelectorAll("[data-settings-tab]")) {
    if (button.dataset.settingsTab === tab)
      button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
}
for (const button of document.querySelectorAll("[data-settings-tab]"))
  button.onclick = () => {
    selectTab(button.dataset.settingsTab);
    void loadAccountUsage();
  };
$("settings-button").onclick = () => openSettings();
$("close-settings").onclick = () => $("settings-dialog").close();
window.addEventListener("ai-quota-changed", () => void loadAccountUsage(true));
usageRetry.onclick = () => void loadAccountUsage(true);
function render() {
  const user = sync.user;
  if (usageUser && usageUser !== user?.id) {
    usageRequest?.abort();
    clearTimeout(usageResetTimer);
    usageRequest = usageUser = undefined;
    usageBadge.hidden = accountUsage.querySelector("[data-ai-usage-summary]").hidden = true;
    usageStatus.hidden = true;
    usageRetry.hidden = true;
  }
  void loadAccountUsage();
  $("account-name").textContent = user?.name || "本机用户";
  const queuedSettings = sync.pending().some(({ kind }) => kind !== "study");
  const state = sync.state === "待同步" && !queuedSettings ? "已同步" : sync.state;
  if (state === "同步中")
    $("sync-status").replaceChildren(loadingIndicator("保存本机设置"));
  else $("sync-status").textContent =
    state === "重试" ? "稍后重试" : state === "已同步" && sync.lastSyncedAt !== null
      ? "上次同步 " + new Date(sync.lastSyncedAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false })
      : state;
  $("sync-status").title =
    state === "待同步"
      ? "改动已保存在本机，页面在前台时每分钟同步一次"
      : state === "重试"
        ? "暂时无法连接，下一分钟自动重试"
        : state === "未保存"
          ? "有改动超出保存上限，服务器没有保存"
          : "";
  $("sync-status").dataset.state =
    state === "已同步"
      ? "synced"
      : state === "同步中"
        ? "syncing"
        : state === "待同步"
          ? "pending"
          : "error";
  if (!$("sync-retry").disabled)
    $("sync-retry").textContent =
      sync.state === "重试" ? "重试同步" : "立即同步";
}
$("sync-retry").onclick = async () => {
  const button = $("sync-retry");
  button.disabled = true;
  button.replaceChildren(loadingIndicator("保存本机设置"));
  button.setAttribute("aria-busy", "true");
  try {
    await sync.pull();
    await sync.flush();
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    render();
  }
};
window.addEventListener("account-sync", render);
void accountReady().then(render);
// Account and AI share the one bootstrap request, including across module imports.
const viewport = window.visualViewport;
function fitViewport() {
  document.documentElement.style.setProperty(
    "--visual-height",
    (viewport?.height || innerHeight) + "px",
  );
  document.documentElement.style.setProperty(
    "--visual-top",
    (viewport?.offsetTop || 0) + "px",
  );
}
viewport?.addEventListener("resize", fitViewport);
viewport?.addEventListener("scroll", fitViewport);
fitViewport();

$("settings-dialog").addEventListener("close", () => {
  $("ai-api-key").value = "";
  usageRequest?.abort();
  clearTimeout(usageResetTimer);
  usageRequest = usageUser = undefined;
});
