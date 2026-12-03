import { readJSON } from "./secure-data.js";
import { aiFileByteLength, aiFileNameValid, aiTextValid, maxAIFiles, maxAIFileBytes, unsupportedAIFile } from "../../docs/ai-files.js";

export async function readAIRequest(request) {
  let size = 0;
  const stream = request.body?.pipeThrough(new TransformStream({ transform(chunk, controller) { size += chunk.byteLength; controller.enqueue(chunk); } }));
  const body = await readJSON({ headers: request.headers, body: stream }, 18 * 1024 * 1024);
  if (!body || typeof body !== "object" || Array.isArray(body)) throw Error("AI 请求格式无效");
  const images = body.images === undefined ? [] : body.images;
  if (!Array.isArray(images) || images.length > 4) throw Error("每个问题最多添加 4 张图片");
  for (const url of images) {
    const match = typeof url === "string" && /^data:image\/(png|jpeg|webp|gif);base64,([A-Za-z0-9+/]+={0,2})$/.exec(url);
    if (!match || match[2].length % 4 || match[2].length / 4 * 3 - (match[2].endsWith("==") ? 2 : match[2].endsWith("=") ? 1 : 0) > 3 * 1024 * 1024)
      throw Error("图片格式无效或超过 3 MiB，请使用 PNG、JPEG、WebP 或 GIF");
  }
  if (!images.length && size > 2 * 1024 * 1024) throw Error("请求超过 2 MiB");
  const files = body.files === undefined ? [] : body.files;
  if (!Array.isArray(files) || files.length > maxAIFiles) throw Error("每个问题最多添加 4 个文件");
  let fileBytes = 0;
  for (const file of files) {
    if (!aiFileNameValid(file?.name) || !aiTextValid(file?.text)) throw Error(unsupportedAIFile);
    fileBytes += aiFileByteLength(file.text);
  }
  if (fileBytes > maxAIFileBytes) throw Error("文本附件总大小不能超过 200 KiB");
  return { ...body, images, files: files.map(({ name, text }) => ({ name, text })) };
}

export function imageContent(text, images, type) {
  return type === "responses"
    ? [{ type: "input_text", text }, ...images.map(url => ({ type: "input_image", image_url: url }))]
    : [{ type: "text", text }, ...images.map(url => ({ type: "image_url", image_url: { url } }))];
}
