const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const code = fs.readFileSync(path.join(__dirname, '../static/js/note-download.js'), 'utf8');
const modulePromise = import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);

function browser(response) {
  const clicked = [];
  globalThis.fetch = async () => response;
  globalThis.URL.createObjectURL = () => 'blob:note';
  globalThis.URL.revokeObjectURL = () => {};
  globalThis.document = {body: {append() {}}, createElement: () => ({click() { clicked.push(this.download); }, remove() {}})};
  return clicked;
}
const headers = values => ({get: name => values[name.toLowerCase()] ?? null});
// The helper keeps the blob URL alive for a minute; do not hold the test process open.
const realSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => { const timer = realSetTimeout(fn, ms, ...args); if (ms >= 60000) timer.unref?.(); return timer; };

test('the note downloads as Markdown with the server file name', async () => {
  const {downloadNoteMarkdown} = await modulePromise;
  const clicked = browser({ok: true, status: 200, blob: async () => 'md',
    headers: headers({'content-type': 'text/markdown; charset=utf-8',
      'content-disposition': "attachment; filename*=UTF-8''%E8%AF%BE%E5%A0%82-%E8%AF%BE%E5%90%8E%E5%A4%8D%E4%B9%A0%E7%AC%94%E8%AE%B0.md"})});
  const notices = [];
  await downloadNoteMarkdown('/api/recordings/a/download/ai-summary', {title: '课堂', onStatus: text => notices.push(text)});
  assert.deepEqual(clicked, ['课堂-课后复习笔记.md']);
  assert.match(notices.at(-1), /Markdown/);
});

test('a busy record keeps the reader open and asks for a retry; a PDF response is rejected', async () => {
  const {downloadNoteMarkdown} = await modulePromise;
  browser({ok: false, status: 409, json: async () => ({detail: '这条录音正在处理，请完成后再操作'}), headers: headers({})});
  await assert.rejects(downloadNoteMarkdown('/busy'), /请稍后重试下载/);
  browser({ok: true, status: 200, blob: async () => 'pdf', headers: headers({'content-type': 'application/pdf'})});
  await assert.rejects(downloadNoteMarkdown('/legacy'), /不是 Markdown/);
});
