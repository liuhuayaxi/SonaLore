import { providerUsage } from "./ai-shared-prompt.js";

export const AI_RESPONSE_LIMIT = 8 * 1024 * 1024;

const primaryChoice = (data) => Array.isArray(data?.choices)
  ? (data.choices.find((item) => item?.index === 0) ?? data.choices[0]) : null;

export function upstreamInterruption(data, type) {
  if (type === "responses") {
    if (data?.status !== "incomplete") return data?.status === "failed" ? "upstream_error" : "";
    if (data.incomplete_details?.reason === "max_output_tokens") return "output_limit";
    if (data.incomplete_details?.reason === "content_filter") return "output_filtered";
    return "upstream_error";
  }
  const reason = primaryChoice(data)?.finish_reason;
  return reason === "length" ? "output_limit" : reason === "content_filter" ? "output_filtered" : "";
}

export async function readUpstreamAI(response, type, signal, { onText, onThinking, onReasoning }) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = "", bytes = 0, measured = null, text = "", finished = false, thinking = false, reason = "";
  const result = () => ({ text: text.trim(), measured, reason });
  const cancel = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener("abort", cancel, { once: true });
  try {
    while (true) {
      signal.throwIfAborted();
      const { value, done } = await reader.read();
      signal.throwIfAborted();
      if (value && (bytes += value.byteLength) > AI_RESPONSE_LIMIT) throw Error("stream_size");
      pending += done ? decoder.decode() : decoder.decode(value, { stream: true });
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(pending))) {
        const frame = pending.slice(0, boundary.index);
        pending = pending.slice(boundary.index + boundary[0].length);
        const payload = frame.split(/\r?\n/).filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).replace(/^ /, "")).join("\n");
        if (!payload) continue;
        if (payload.trim() === "[DONE]") {
          if (type === "responses") throw Error("stream_incomplete");
          return result();
        }
        const event = JSON.parse(payload);
        const kind = event?.type || "";
        if (event?.error || ["error", "response.failed"].includes(kind))
          throw Error("stream_upstream");
        const choice = primaryChoice(event);
        const delta = choice?.delta;
        const reasoning = type === "responses"
          ? kind.startsWith("response.reasoning") || event?.item?.type === "reasoning"
          : delta?.reasoning_content || delta?.reasoning;
        if (reasoning && !thinking && !text.trim()) {
          thinking = true;
          onThinking();
        }
        const reasoningText = type === "responses" && kind.startsWith("response.reasoning") && kind.endsWith(".delta")
          ? event.delta : type === "chat-completions" ? reasoning : "";
        if (typeof reasoningText === "string" && reasoningText.trim()) onReasoning?.();
        const token = type === "responses" ? (kind === "response.output_text.delta" ? event.delta : null) : delta?.content;
        if (typeof token === "string" && token) {
          text += token;
          const firstTextCheck = onText(text, token);
          if (firstTextCheck) await firstTextCheck;
        }
        measured = providerUsage(type === "responses" ? event?.response : event) ?? measured;
        if (type === "responses" && (kind === "response.completed" || kind === "response.incomplete")) {
          reason = upstreamInterruption(event.response, type) || (kind === "response.incomplete" ? "upstream_error" : "");
          return result();
        }
        if (type === "chat-completions") {
          reason ||= upstreamInterruption(event, type);
          if (reason || choice?.finish_reason === "stop") finished = true;
        }
      }
      if (done) break;
    }
    if (!finished) throw Error("stream_incomplete");
    return result();
  } finally {
    signal.removeEventListener("abort", cancel);
    cancel();
  }
}

function annotationPreview(text, field, wrapper) {
  const start = text.toLowerCase().indexOf("<" + field + ">");
  if (start < 0) return "";
  const closing = "</" + field + ">";
  let body = text.slice(start + field.length + 2);
  const end = body.toLowerCase().indexOf(closing);
  if (end >= 0) return body.slice(0, end).trimStart();
  if (wrapper && /(?:^|\n)[ \t]*(?:`{3,}|~{3,})[ \t]*\s*$/.test(body)) {
    let nested;
    for (const line of body.matchAll(/^[ \t]*(`{3,}|~{3,})([^\r\n]*)/gm)) {
      const [, marker, info] = line;
      if (nested) {
        if (marker[0] === nested[0] && marker.length >= nested.length && !info.trim()) nested = null;
      } else if (marker[0] === wrapper[0] && marker.length >= wrapper.length &&
        !body.slice(line.index + line[0].length).trim() && !info.trim()) {
        body = body.slice(0, line.index);
        break;
      } else if (marker[0] === "~" || !info.includes("`")) nested = marker;
    }
  }
  const tail = body.lastIndexOf("<");
  return (tail >= 0 && closing.startsWith(body.slice(tail).toLowerCase()) ? body.slice(0, tail) : body).trimStart();
}

export function annotationPartial(text, intent) {
  const quiz = intent === "quiz";
  const fields = quiz ? ["question>", "hint>", "answer>"] : ["summary>", "body>", "sources>"];
  const body = quiz ? "question" : "body";
  const protocol = (content, marker) => {
    const opener = /^<\/?([a-z]*)(>?)/i.exec(content);
    if (!opener || !fields.some(name => name.startsWith((opener[1] + opener[2]).toLowerCase()))) return null;
    if (opener[2]) return annotationPreview(content, body, marker);
    return content.trimEnd() === opener[0] ? "" : null;
  };
  const leading = text.trimStart();
  let fence;
  for (const line of leading.matchAll(/^([^\r\n]*)(?:\r?\n|$)/gm)) {
    const marker = /^ {0,3}(`{3,}|~{3,})([^\r\n]*)$/.exec(line[1]);
    const [, chars, info] = marker || [];
    if (fence) {
      if (chars?.[0] === fence[0] && chars.length >= fence.length && !info.trim()) fence = null;
      continue;
    }
    if (marker && (chars[0] === "~" || !info.includes("`"))) {
      const rest = leading.slice(line.index + line[0].length).trimStart();
      const wrapped = protocol(rest, chars);
      if (wrapped !== null) return wrapped;
      if (!line.index && (!rest || (rest.trim().length >= chars.length && [...rest.trim()].every(char => char === chars[0]))))
        return "";
      fence = chars;
      continue;
    }
    const inline = !quiz && /<summary>[\s\S]*?<\/summary>[ \t]*<body>/i.exec(line[1]);
    const start = line.index + (inline ? inline.index : 0);
    const tagged = protocol(leading.slice(start).trimStart());
    if (tagged !== null) return tagged;
  }
  if (/^\s*(?:`{1,2}|`{3,}[^`\r\n]*|~{3,}[^\r\n]*)$/.test(text)) return "";
  if (fence) return text;
  return text.replace(/<\/?([a-z]{2,})$/, (fragment, field) =>
    fields.some(name => name.startsWith(field)) ? "" : fragment);
}
