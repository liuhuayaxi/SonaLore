const asDataURL = blob => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result);
  reader.onerror = reject;
  reader.readAsDataURL(blob);
});

async function inlineAsset(url) {
  const target = new URL(url, location.href);
  if (target.origin !== location.origin) throw Error("只能导出站内图片");
  const response = await fetch(target.href, { mode: "same-origin" });
  if (!response.ok) throw Error("无法读取配图或字体");
  return asDataURL(await response.blob());
}

async function inlineFonts() {
  const href = document.querySelector('link[href*="/katex"][href*=".css"]')?.href;
  if (!href) return "";
  const response = await fetch(href, { mode: "same-origin" });
  if (!response.ok) throw Error("无法读取数学字体");
  const fonts = Array.from((await response.text()).matchAll(/@font-face\s*\{[^}]*\}/g));
  return (await Promise.all(fonts.map(async ([rule]) => {
    const [source, url] = rule.match(/url\(([^)]*\.woff2)\)/) || [];
    if (!source) return "";
    return rule.replace(/src:[^;}]*/, `src:url("${await inlineAsset(new URL(url, href))}") format("woff2")`);
  }))).join("");
}

export async function downloadAnswerImage(question, answer) {
  await document.fonts.ready;
  const card = document.createElement("section");
  card.style.cssText = "box-sizing:border-box;width:760px;padding:40px;background:#fff;color:#202124;font:16px/1.65 system-ui,sans-serif;overflow-wrap:anywhere";
  const prompt = document.createElement("p");
  prompt.textContent = question;
  prompt.style.cssText = "white-space:pre-wrap;font-weight:650;margin:0 0 24px;padding-bottom:20px;border-bottom:1px solid #ddd";
  const copy = answer.cloneNode(true);
  copy.querySelectorAll(".ai-answer-actions,.ai-citation,.ai-references,button").forEach(node => node.remove());
  copy.style.cssText = "line-height:1.65;max-width:none;color:inherit";
  const stage = document.createElement("div");
  stage.style.cssText = "position:fixed;left:-10000px;top:0;pointer-events:none";
  card.append(prompt, copy);
  stage.append(card);
  document.body.append(stage);
  try {
    for (const code of copy.querySelectorAll("pre, pre code")) {
      code.style.whiteSpace = "pre-wrap";
      code.style.overflowWrap = "anywhere";
    }
    for (const block of copy.querySelectorAll("pre")) {
      block.style.color = "#202124";
      block.style.backgroundColor = "#f4f6f2";
      block.style.borderColor = "#cdd2cb";
    }
    for (const code of copy.querySelectorAll("pre code")) {
      code.style.color = "inherit";
      code.style.backgroundColor = "transparent";
    }
    for (const formula of copy.querySelectorAll(".katex-display > .katex")) {
      formula.style.width = "max-content";
      formula.style.marginInline = "auto";
    }
    for (const image of copy.querySelectorAll("img")) {
      image.loading = "eager";
      image.removeAttribute("srcset");
      image.src = await inlineAsset(image.src);
      await image.decode();
    }
    const fonts = copy.querySelector(".katex") ? await inlineFonts() : "";
    const overflow = Math.max(0, ...[copy, ...copy.querySelectorAll(".katex-display, table")].map(
      element => element.scrollWidth - element.clientWidth,
    ));
    if (overflow) card.style.width = card.offsetWidth + overflow + 2 + "px";
    for (const node of copy.querySelectorAll("*")) {
      const computed = getComputedStyle(node);
      for (const prop of ["display","position","top","left","box-sizing","width","height","font-family","font-size","font-style","font-weight","line-height","vertical-align","white-space","overflow-wrap","margin","padding","border-width","border-style","background-color","text-align","min-width","max-width","overflow","clip","transform"])
        node.style.setProperty(prop, computed.getPropertyValue(prop));
    }
    const width = card.offsetWidth, height = card.offsetHeight;
    const style = document.createElement("style");
    style.textContent = fonts;
    card.prepend(style);
    const xml = new XMLSerializer().serializeToString(card);
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}"><foreignObject width="100%" height="100%">${xml}</foreignObject></svg>`;
    const picture = new Image();
    picture.src = await asDataURL(new Blob([svg], { type: "image/svg+xml" }));
    await picture.decode();
    const scale = Math.min(2, 16384 / height, 16384 / width, Math.sqrt(32000000 / (width * height)));
    const canvas = document.createElement("canvas");
    canvas.width = Math.ceil(width * scale);
    canvas.height = Math.ceil(height * scale);
    canvas.getContext("2d").drawImage(picture, 0, 0, canvas.width, canvas.height);
    const png = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
    if (!png) throw Error("无法生成图片");
    const url = URL.createObjectURL(png), link = document.createElement("a");
    link.href = url;
    link.download = "AI 问答.png";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  } finally {
    stage.remove();
  }
}
