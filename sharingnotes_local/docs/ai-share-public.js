import { decryptSnapshot } from "./ai-share-crypto.js?v=1";
import { answerImageAssets, classroomCitation, renderMarkdownInto } from "./render.js?v=quote-math-3";

const status = document.getElementById("share-status");
const id = location.pathname.split("/").at(-1);
try {
  const response = await fetch("/sharingnotes/api/ai-shared/" + id, { cache: "no-store", credentials: "omit" });
  if (!response.ok) throw Error("分享不存在或已取消");
  const { ciphertext } = await response.json();
  const snapshot = await decryptSnapshot(ciphertext, id, location.hash.slice(1));
  document.querySelector("h1").textContent = snapshot.title || "AI 对话分享";
  const root = document.getElementById("share-turns");
  for (const { question, answer } of snapshot.turns) {
    const turn = document.createElement("section");
    const asked = document.createElement("h2"), response = document.createElement("div");
    asked.textContent = question;
    response.className = "markdown-body";
    await renderMarkdownInto(response, answer, answerImageAssets(answer).map(asset => ({ ...asset, absolute: true })));
    const text = document.createTreeWalker(response, NodeFilter.SHOW_TEXT);
    for (let node; (node = text.nextNode()); ) {
      if (!node.parentElement.closest("a, pre, code, .katex, .math-pending"))
        node.data = node.data.replace(classroomCitation, "课堂 S$1$2");
    }
    for (const link of response.querySelectorAll("a[href]")) {
      const href = link.getAttribute("href");
      if (/^\?note=[a-f0-9]{20}(?:#(?:source-\d+|block-b[a-z0-9-]+))?$/.test(href)) {
        const source = !href.includes("#") && /^课堂\s*S(\d+)$/.exec(link.textContent.trim());
        link.href = "/sharingnotes/" + href + (source ? "#source-" + source[1] : "");
      }
      else if (!/^https?:\/\//.test(href)) { link.removeAttribute("href"); continue; }
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    turn.append(asked, response);
    root.append(turn);
  }
  status.remove();
} catch (error) {
  status.textContent = ["分享不存在或已取消", "分享链接不完整"].includes(error.message) ? error.message : "无法读取该分享，请检查公开链接";
}
