import { accountSync, accountReady } from "./account-sync.js?v=guest-1";
import { loadingIndicator } from "./loading.js?v=qa-1";
const $ = (id) => document.getElementById(id),
  sync = accountSync();
const legacyPreference = "shared-course-notes.preferences.v1";
const allowedKinds = new Set(["progress", "pdf", "annotation", "preference"]);
// Erase removed fields in-place. They are never exported or migrated.
function eraseRemovedData() {
  for (let i = localStorage.length - 1; i >= 0; i--) {
    const key = localStorage.key(i);
    if (/^(shared-course-notes\.).*(favorites|bookmarks)/i.test(key)) {
      localStorage.removeItem(key);
      continue;
    }
    if (key === legacyPreference) {
      try {
        const value = JSON.parse(localStorage.getItem(key));
        localStorage.setItem(
          key,
          JSON.stringify({
            theme: value.theme,
            size: value.size,
            lastNote: value.lastNote,
          }),
        );
      } catch {
        localStorage.removeItem(key);
      }
    }
  }
}
try {
  eraseRemovedData();
} catch {}
function legacyItems(items) {
  const result = [];
  for (const [key, text] of Object.entries(items)) {
    try {
      if (/^shared-course-notes\.personal\.[a-f0-9]{20}$/.test(key))
        result.push({
          kind: "annotation",
          key: key.split(".").at(-1),
          value: { text },
        });
      else if (/^shared-course-notes\.progress\.[a-f0-9]{20}$/.test(key))
        result.push({
          kind: "progress",
          key: key.split(".").at(-1),
          value: JSON.parse(text),
        });
      else if (key === legacyPreference) {
        const value = JSON.parse(text);
        result.push({
          kind: "preference",
          key: "reading",
          value: {
            theme: value.theme,
            size: value.size,
            lastNote: value.lastNote,
          },
        });
      } else if (/^shared-course-notes\.study\.v1\./.test(key)) {
        for (const [day, ms] of Object.entries(JSON.parse(text)))
          if (/^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(ms) && ms > 0)
            result.push({
              kind: "study",
              key: "",
              value: { day, ms: Math.round(ms) },
              legacyId: key + ":" + day,
            });
      }
    } catch {}
  }
  return result;
}
const digest = async (value) =>
  [
    ...new Uint8Array(
      await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)),
    ),
  ]
    .map((x) => x.toString(16).padStart(2, "0"))
    .join("");
async function importItems(items) {
  await accountReady();
  if (!sync.user) throw Error("请登录");
  const totals = {};
  for (const item of items)
    if (item.kind === "study")
      totals[item.value.day] = (totals[item.value.day] || 0) + item.value.ms;
  items = items.filter((item) => item.kind !== "study");
  for (const [day, total] of Object.entries(totals)) {
    const missing = Math.max(0, Math.round(total - (sync.study[day] || 0)));
    if (missing)
      items.push({
        kind: "study",
        key: "",
        value: { day, ms: missing },
        legacyId: "day-total:" + day + ":" + total,
      });
  }
  let count = 0;
  for (const item of items) {
    if (!allowedKinds.has(item.kind) && item.kind !== "study") continue;
    if (item.kind === "preference" && item.key === "reading") {
      const p = item.value || {};
      item.value = { theme: p.theme, size: p.size, lastNote: p.lastNote };
    }
    // Imports never silently replace an existing annotation. A stale revision
    // creates a server-side conflict copy, which the reader can inspect.
    const exists = sync.get(item.kind, item.key);
    const id =
      "import:" +
      (await digest(
        JSON.stringify({
          kind: item.kind,
          key: item.key,
          value: item.value,
          legacyId: item.legacyId || "",
        }),
      ));
    sync.put(item.kind, item.key, item.value, {
      id,
      baseRevision: exists ? 0 : undefined,
    });
    count++;
  }
  await sync.flush();
  return count;
}
$("data-export").onclick = async () => {
  const button = $("data-export");
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.replaceChildren(loadingIndicator("导出阅读数据"));
  try {
    await accountReady();
    if (!sync.user) throw Error("请重新登录");
    const items = sync.items
      .filter((i) => allowedKinds.has(i.kind))
      .map(({ kind, key }) => ({ kind, key, value: sync.get(kind, key) }));
    for (const pending of sync.pending())
      if (
        allowedKinds.has(pending.kind) &&
        !items.some((i) => i.kind === pending.kind && i.key === pending.key)
      )
        items.push({
          kind: pending.kind,
          key: pending.key,
          value: pending.value,
        });
    const value = {
      format: "sharingnotes-reader-data",
      version: 2,
      items,
      study: sync.study,
    };
    const link = document.createElement("a");
    link.href = URL.createObjectURL(
      new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }),
    );
    link.download = "课程笔记-阅读记录.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    $("data-status").textContent = "已导出";
  } catch (error) {
    $("data-status").textContent = error.message;
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.textContent = "导出记录";
  }
};
$("data-import").onclick = () => $("data-file").click();
$("data-file").onchange = async () => {
  if (!$("data-file").files[0]) return;
  const button = $("data-import");
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.replaceChildren(loadingIndicator("导入阅读数据"));
  $("data-status").textContent = "";
  try {
    const file = $("data-file").files[0];
    if (!file || file.size > 5 * 1024 ** 2)
      throw Error("请选择 5 MB 以内的 JSON 文件");
    const data = JSON.parse(await file.text());
    let items;
    if (data.format === "sharingnotes-reader-backup" && data.version === 1)
      items = legacyItems(data.items || {});
    else if (
      data.format === "sharingnotes-reader-data" &&
      data.version === 2 &&
      Array.isArray(data.items)
    ) {
      items = data.items;
      for (const [day, ms] of Object.entries(data.study || {}))
        if (/^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isInteger(ms) && ms > 0)
          items.push({
            kind: "study",
            key: "",
            value: { day, ms },
            legacyId: "export:" + day,
          });
    } else throw Error("文件格式不匹配");
    $("data-status").textContent =
      "已导入 " + (await importItems(items)) + " 项";
  } catch (e) {
    $("data-status").textContent = e.message;
  } finally {
    $("data-file").value = "";
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.textContent = "导入记录";
  }
};
function legacyAI() {
  for (const key of ["shared-course-notes.ai.v1", "sn_ai_settings_v1"]) {
    const text = localStorage.getItem(key);
    if (text) {
      try {
        return { key, settings: JSON.parse(text) };
      } catch {}
    }
  }
  return null;
}
function legacy() {
  const items = {};
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i);
    if (
      key === legacyPreference ||
      /^shared-course-notes\.(personal|progress|study\.v1)\./.test(key)
    )
      items[key] = localStorage.getItem(key);
  }
  return items;
}
try {
  $("data-migrate").hidden = !Object.keys(legacy()).length && !legacyAI();
} catch {}
$("data-migrate").onclick = async () => {
  const button = $("data-migrate");
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.replaceChildren(loadingIndicator("导入旧记录"));
  $("data-status").textContent = "";
  try {
    const items = legacy();
    const count = await importItems(legacyItems(items));
    const oldAI = legacyAI();
    if (oldAI) {
      const response = await fetch("/sharingnotes/api/credentials", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          userId: sync.user.id,
          revision: sync.credentials?.revision || 0,
          ai: oldAI.settings,
        }),
      });
      if (!response.ok) throw Error("AI 配置导入失败，请重试");
      sync.credentials = await response.json();
      localStorage.removeItem(oldAI.key);
    }
    for (const key of Object.keys(items)) localStorage.removeItem(key);
    $("data-migrate").hidden = true;
    $("data-status").textContent = "已导入 " + count + " 项";
  } catch (e) {
    $("data-status").textContent = e.message;
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.textContent = "导入旧记录到当前账号";
  }
};
