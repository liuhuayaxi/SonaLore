import { createLiveMarkdown } from "./ai-live-markdown.js?v=ai-reader-16";

const streamType = "application/x-ndjson";

const interruptions = {
  stall_timeout: "AI 生成停顿过久",
  total_timeout: "AI 回答超过总时限",
  upstream_error: "AI 服务报告错误",
  stream_closed: "AI 服务提前结束了回答",
  output_limit: "AI 回答达到模型输出上限",
  output_filtered: "AI 服务的内容过滤提前结束了回答",
};
export const interruptionMessage = (reason) => (interruptions[reason] || "AI 回答中断") + "，回答未完成，请重新提问";

export async function requestAI(body, { signal, onUpdate, fetcher = fetch } = {}) {
  const response = await fetcher("/sharingnotes/api/ai", {
    method: "POST", credentials: "same-origin", signal,
    headers: { "Content-Type": "application/json", ...(onUpdate ? { Accept: streamType } : {}) },
    body: JSON.stringify(body),
  });
  const result = (data, ok, status) => {
    if (ok) return data;
    throw Object.assign(Error(data?.error || "AI 请求失败"), { code: data?.code, reason: data?.reason, status, partial: data?.partial || "" });
  };
  if (!response.ok || !response.headers.get("Content-Type")?.startsWith(streamType))
    return result(await response.json(), response.ok, response.status);
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = "", closed = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new TypeError("Incomplete AI response");
      buffer += decoder.decode(value, { stream: true });
      const events = buffer.split("\n");
      buffer = events.pop();
      for (const line of events) {
        if (!line) continue;
        const event = JSON.parse(line);
        if (event.type === "done" || event.type === "error") {
          // Let the server close the stream so the request ends cleanly instead of being cancelled.
          let late = false;
          const deadline = new Promise((resolve) => setTimeout(() => { late = true; resolve({ done: true }); }, 1000));
          try {
            while (!(await Promise.race([reader.read(), deadline])).done);
            closed = !late;
          } catch {}
          return result(event.data, event.type === "done", event.status);
        }
        onUpdate?.(event);
      }
    }
  } finally {
    if (!closed) void reader.cancel().catch(() => {});
  }
}

export function createAILiveView(turn, className, decorate) {
  const view = document.createElement("div");
  const status = document.createElement("span");
  const text = document.createElement("div");
  status.setAttribute("role", "status");
  status.className = "ai-generation-status";
  text.className = "ai-stream-text markdown-body " + className;
  text.setAttribute("aria-live", "off");
  view.append(status, text);
  const paintDraft = createLiveMarkdown(text);
  const opened = Date.now(), asked = turn.startedAt || Number(turn.createdAt) || Date.parse(turn.createdAt) || opened;
  const since = asked <= opened ? asked : opened;
  let tick = 0;
  view.update = () => {
    const draft = turn.draft || "";
    const thinking = turn.phase === "thinking";
    status.hidden = Boolean(draft);
    const seconds = Math.floor((Date.now() - since) / 1000);
    const label = (thinking ? "正在思考" : "等待 AI 响应") + (seconds >= 3 ? ` · 已等待 ${seconds} 秒` : "…");
    clearTimeout(tick);
    if (!draft) tick = setTimeout(() => { if (view.isConnected && turn.status === "pending") view.update(); }, 1000);
    if (status.textContent !== label) status.textContent = label;
    status.classList.toggle("ai-thinking", thinking);
    paintDraft(draft);
    decorate?.(text, turn);
    text.hidden = !draft;
  };
  view.update();
  return view;
}

export function aiLiveUpdate(turn, event, render) {
  if (event.type === "delta") turn.draft = event.replace ? event.text : (turn.draft || "") + event.text;
  else if (event.type === "thinking" || event.type === "waiting") turn.phase = event.type;
  else return;
  if (turn.liveTimer) return;
  turn.liveTimer = setTimeout(() => {
    turn.liveTimer = 0;
    if (turn.status === "pending") render();
  }, 90);
}
