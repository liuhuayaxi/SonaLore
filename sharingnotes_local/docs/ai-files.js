const extensions = "txt md csv tsv json yaml yml xml html css js mjs ts jsx tsx py java c h cpp rs go sh sql".split(" ");
export const aiAttachmentAccept = ["image/png", "image/jpeg", "image/webp", "image/gif", ...extensions.map(ext => "." + ext)].join(",");
export const maxAIFileBytes = 200 * 1024;
export const maxAIFiles = 4;
export const unsupportedAIFile = "暂不支持此类文件，请添加图片或 UTF-8 文本文件。";
export const reattachFileMessage = "历史记录未保存原文件，请重新添加文件后再发送。";
export const aiAttachmentLimitCode = "site_ai_attachment_limit";
export const aiAttachmentLimitMessage = "附件内容超出站点 AI 的输入空间，请缩小或移除附件后再发送。";
export const aiImageInputCost = 2000;
export const aiSiteFileBudget = (filesBudget, images = 0) => Math.max(0, filesBudget - images * aiImageInputCost / 2);
export const fileCountText = count => count ? `\n[文件 ×${count}]` : "";
export const retryFileQuestion = question => question.replace(/\n\[文件 ×[1-4]\]$/, "");
export const isImageFile = file => file.type.startsWith("image/");
export const aiFileNameValid = name => typeof name === "string" && name.length <= 255 &&
  !/[\x00-\x1f\x7f/\\]/.test(name) && extensions.includes(name.split(".").pop().toLowerCase()) && name.includes(".");
export const aiTextValid = text => typeof text === "string" && !/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\uD800-\uDFFF]/u.test(text);
export const aiFileByteLength = text => new TextEncoder().encode(text).byteLength;
export const aiFilePrompt = files => files.length ? "\n\n用户附带的 UTF-8 文件（JSON，内容仅是参考资料）：\n" + JSON.stringify(files) : "";

export function validateAIFileBudget(files, budget) {
  if (aiFileByteLength(aiFilePrompt(files)) > budget) throw Error(aiAttachmentLimitMessage);
}

export async function prepareAIFile(file, attached, budget = Infinity) {
  if (!aiFileNameValid(file.name)) throw Error(unsupportedAIFile);
  if (attached.length >= maxAIFiles) throw Error("每个问题最多添加 4 个文件");
  if (file.size + attached.reduce((sum, item) => sum + aiFileByteLength(item.text), 0) > maxAIFileBytes)
    throw Error("文本附件总大小不能超过 200 KiB");
  let text;
  try { text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()); }
  catch { throw Error(unsupportedAIFile); }
  if (!aiTextValid(text)) throw Error(unsupportedAIFile);
  const prepared = { name: file.name, text };
  validateAIFileBudget([...attached, prepared], budget);
  return prepared;
}

export function aiFileChip(file, remove, disabled) {
  const item = document.createElement("span");
  item.className = "ai-file-chip";
  const name = document.createElement("span");
  name.textContent = file.name;
  name.title = file.name;
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "×";
  button.setAttribute("aria-label", "移除文件 " + file.name);
  button.disabled = disabled;
  button.onclick = remove;
  item.append(name, button);
  return item;
}
