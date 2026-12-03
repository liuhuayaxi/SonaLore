const paths = {
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="9" r="1.5"/><path d="m3 17 5-5 4 4 4-5 5 5"/>',
  retry: '<path d="M4 11a8 8 0 1 1 2 6M4 5v6h6"/>',
  share: '<path d="M12 15V3m-4 4 4-4 4 4M7 10H5v10h14V10h-2"/>',
  link: '<path d="M10 13a4 4 0 0 0 6 0l4-4a4 4 0 0 0-6-6l-2 2m2 6a4 4 0 0 0-6 0l-4 4a4 4 0 0 0 6 6l2-2"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  done: '<path d="m5 12 4 4L19 6"/>',
};

export function answerAction(icon, label, run, success = icon === "copy" ? "已复制" : label) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "quiet-button ai-icon-action";
  const setState = (name, text) => {
    button.innerHTML = `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name]}</svg>`;
    button.title = text;
    button.setAttribute("aria-label", text);
  };
  setState(icon, label);
  button.onclick = async () => {
    button.disabled = true;
    try {
      await run();
      setState(success === label ? icon : "done", success);
    } catch (error) {
      setState(icon, error.message || "操作失败");
    } finally {
      button.disabled = false;
      setTimeout(() => setState(icon, label), 1800);
    }
  };
  return button;
}

export const copyAnswer = markdown => answerAction("copy", "复制", () =>
  navigator.clipboard.writeText(markdown).catch(() => { throw Error("复制失败"); }));
