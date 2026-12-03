import { titleParts } from "./ai-title-parts.js?v=2";

export { titleParts };

export function fillTitle(node, value, prefix = "") {
  const parts = titleParts(value);
  const doc = node.ownerDocument, fragment = doc.createDocumentFragment();
  if (prefix) fragment.append(prefix);
  for (const part of parts) {
    if (!part.math) {
      fragment.append(part.text);
      continue;
    }
    try {
      const formula = doc.createElement("bdi");
      formula.className = "ai-title-math";
      window.katex.render(part.text, formula, {
        throwOnError: true, trust: false, strict: "ignore", maxExpand: 500,
      });
      fragment.append(formula);
    } catch {
      fragment.append("…");
    }
  }
  node.replaceChildren(fragment);
  if (!window.katex && parts.some(part => part.math))
    doc.getElementById("katex-lib")?.addEventListener("load", () => fillTitle(node, value, prefix), { once: true });
}
