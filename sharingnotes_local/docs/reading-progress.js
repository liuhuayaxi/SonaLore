import { accountSync, accountReady } from "./account-sync.js?v=guest-1";
const PREFIX = "shared-course-notes.progress.";
const blocks = (body) => [
  ...body.querySelectorAll("h1,h2,h3,h4,h5,h6,p,li,pre,table,blockquote"),
];
export function readingPercent(body, win = window) {
  const top = body.getBoundingClientRect().top + win.scrollY;
  const available = Math.max(1, body.offsetHeight - win.innerHeight + 140);
  return Math.max(0, Math.min(100, ((win.scrollY - top + 100) / available) * 100));
}
export function saveReadingPosition(note, body, win = window, storage) {
  if (!note || !body) return;
  const list = blocks(body);
  let index = list.findIndex(
    (node) => node.getBoundingClientRect().bottom > 110,
  );
  if (index < 0) index = list.length - 1;
  const block = list[index],
    rect = block?.getBoundingClientRect();
  const value = {
    version: note.version,
    percent: Math.floor(readingPercent(body, win)),
    top: win.scrollY,
    index,
    fraction: rect
      ? Math.max(0, Math.min(1, (110 - rect.top) / Math.max(1, rect.height)))
      : 0,
    text: block?.textContent.slice(0, 100) || "",
    updatedAt: Date.now(),
  };
  try {
    if (storage) storage.setItem(PREFIX + note.id, JSON.stringify(value));
    else if (accountSync().user) accountSync().put("progress", note.id, value);
  } catch {}
}
export async function restoreReadingPosition(
  note,
  body,
  win = window,
  storage,
) {
  let value;
  if (storage) {
    try {
      value = JSON.parse(storage.getItem(PREFIX + note.id) || "null");
    } catch {}
  } else {
    const before=win.scrollY;
    await accountReady();
    if(win.scrollY!==before)return;
    value = accountSync().get("progress", note.id);
  }
  if (!value || value.version !== note.version) {
    win.scrollTo({ top: 0, behavior: "instant" });
    return;
  }
  const block = Number.isInteger(value.index)
    ? blocks(body)[value.index]
    : null;
  const rect = block?.getBoundingClientRect();
  const top =
    rect && block.textContent.slice(0, 100) === value.text && value.top > 110
      ? rect.top +
        win.scrollY +
        Math.max(0, Math.min(1, Number(value.fraction) || 0)) * rect.height -
        110
      : Number(value.top) || 0;
  const target = Math.max(0, top);
  if (win.matchMedia?.("(prefers-reduced-motion: reduce)").matches || Math.abs(win.scrollY - target) < 2) {
    win.scrollTo({ top: target, behavior: "instant" });
    return;
  }
  if (!win.addEventListener) {
    win.scrollTo({ top: target, behavior: "smooth" });
    return;
  }
  win.scrollTo({ top: 0, behavior: "instant" });
  return new Promise((resolve) => {
    let timer, frame;
    const finish = () => {
      clearTimeout(timer);
      win.cancelAnimationFrame(frame);
      win.removeEventListener("scrollend", finish);
      win.removeEventListener("wheel", finish);
      win.removeEventListener("touchstart", finish);
      resolve();
    };
    frame = win.requestAnimationFrame(() => {
      win.addEventListener("scrollend", finish, { once: true });
      win.addEventListener("wheel", finish, { once: true, passive: true });
      win.addEventListener("touchstart", finish, { once: true, passive: true });
      timer = setTimeout(finish, 1800);
      win.scrollTo({ top: target, behavior: "smooth" });
    });
  });
}
