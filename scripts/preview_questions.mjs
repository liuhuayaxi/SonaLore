// Shows one chapter on the reader's own pages, before anything is saved (scripts/questions.py preview).
//   node scripts/preview_questions.mjs 目录 homework|past-papers 课程 章节 [截图目录]
// The first folder holds the catalog.json and figures/ of the chapter. With a folder for pictures it
// takes one of every question at the width of a computer and of a phone, and reports what a reader
// would notice. Without one it keeps serving.
import {createServer} from 'node:http';
import {mkdir, readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {extname, join, normalize} from 'node:path';
import {fileURLToPath} from 'node:url';

const [questions, view, course, chapter, folder] = process.argv.slice(2);
const docs = fileURLToPath(new URL('../sharingnotes_local/docs/', import.meta.url)), bank = /^\/(?:homework-bank|past-papers)\//;
const types = {'.html':'text/html; charset=utf-8', '.js':'text/javascript', '.mjs':'text/javascript', '.css':'text/css', '.json':'application/json',
  '.svg':'image/svg+xml', '.png':'image/png', '.jpg':'image/jpeg', '.webp':'image/webp', '.woff2':'font/woff2', '.woff':'font/woff', '.ttf':'font/ttf'};
// The workspace opens only when there is a note; readers never see this one.
const note = {id:'0'.repeat(20), course, title:'占位', date:'2026-01-01', chapters:['绪论'], abstract:'预览用的占位笔记', file:'notes/none.json', version:'1', headings:[], readingMinutes:1};
const data = {'catalog.json':{version:2, publishedAt:'2026-01-01T00:00:00+08:00', courses:[course], notes:[note]}, 'resources.json':{version:2, pdfs:[], noteMaterials:{}},
  'search-index.json':[], 'search-notes.json':[], 'search-sources.json':[]};

const server = createServer(async (request, response) => {
  const path = decodeURIComponent(new URL(request.url, 'http://localhost').pathname).replace(/^\/sharingnotes(?=\/)/, '');
  const made = path.startsWith('/data/') && data[path.slice(6)];
  try {
    const body = made ? JSON.stringify(made) : await readFile(bank.test(path) ? join(questions, normalize(path.replace(bank, '/'))) : join(docs, normalize(path === '/' ? '/index.html' : path)));
    response.writeHead(200, {'Content-Type':made ? 'application/json' : types[extname(path) || '.html'] || 'application/octet-stream', 'Cache-Control':'no-store'}).end(body);
  } catch { response.writeHead(404).end(); }
});
await new Promise(ready => server.listen(0, '127.0.0.1', ready));
const page = `http://127.0.0.1:${server.address().port}/sharingnotes/?` + new URLSearchParams({course, view, assignment:chapter});
if (!folder) {
  console.log('打开 ' + page + '\n按 Ctrl+C 结束');
} else {
  let found = 0;
  const say = words => { found++; console.log('要看一下：' + words); };
  // Not needed by SonaLore itself: from tests/browser, the site's repository beside this one, or installed globally.
  const {chromium} = ['../tests/browser/', '../../sharingnotes/', './'].flatMap(place => ['playwright', 'playwright-core'].map(name => {
    try { return createRequire(new URL(place, import.meta.url))(name); } catch { return null; }
  })).find(Boolean) || (() => { throw Error('截图需要 Playwright：在 tests/browser 里运行 npm ci'); })();
  const browser = await chromium.launch(process.env.CHROME_PATH ? {executablePath:process.env.CHROME_PATH} : process.platform === 'linux' ? {} : {channel:'chrome'});
  try {
    await mkdir(folder, {recursive:true});
    for (const [name, width] of [['电脑', 1180], ['手机', 390]]) {
      const tab = await browser.newPage({viewport:{width, height:1000}, deviceScaleFactor:width < 500 ? 2 : 1});
      await tab.goto(page, {waitUntil:'load', timeout:30000});
      await tab.waitForSelector('article.homework-question', {timeout:20000}).catch(() => { throw Error('页面上没有找到题目，请核对课程和章节的全名'); });
      // Questions out of view are not laid out, and what floats would lie over the pictures.
      await tab.addStyleTag({content:'*{content-visibility:visible!important;animation:none!important;transition:none!important} body::after,.topbar{display:none!important}'});
      await tab.evaluate(async () => {
        await document.fonts.ready;
        for (const node of document.querySelectorAll('body *')) if (/fixed|sticky/.test(getComputedStyle(node).position)) node.style.visibility = 'hidden';
        await Promise.all([...document.querySelectorAll('.homework-question img')].map(image => { image.loading = 'eager'; return image.decode().catch(() => {}); }));
      });
      const seen = await tab.evaluate(() => [...document.querySelectorAll('article.homework-question')].map(question => ({
        number:question.querySelector('h2').textContent,
        formulas:question.querySelectorAll('.katex').length,
        broken:[...question.querySelectorAll('.katex-error, .math-pending')].map(n => n.textContent.slice(0, 60)),
        images:[...question.querySelectorAll('img')].filter(i => !i.naturalWidth).map(i => i.alt),
        wide:[...question.querySelectorAll('*')].filter(n => n.clientWidth > 200 && n.scrollWidth > n.clientWidth + 1 && /auto|scroll|hidden/.test(getComputedStyle(n).overflowX))
          .map(n => [n.scrollWidth - n.clientWidth, n.matches('pre, pre *') ? '代码' : n.matches('table, table *') || n.querySelector('table') ? '表格' : (n.querySelector('annotation')?.textContent || '').slice(0, 60)]),
      })));
      for (const question of seen) {
        for (const text of question.broken) say(`${question.number}：公式没有排版 ${text}`);
        for (const text of question.images) say(`${question.number}：图片打不开 ${text}`);
        for (const [by, text] of question.wide) if (text !== '代码' && text !== '表格') say(`${question.number}：${name}上公式超出 ${by} 像素，可拆成几行 ${text.replace(/\s+/g, ' ')}`);
      }
      for (const [index, question] of (await tab.$$('article.homework-question')).entries())
        await question.screenshot({path:join(folder, `${String(index + 1).padStart(2, '0')}-${name}.png`)});
      console.log(`${name}：${seen.length} 题、${seen.reduce((sum, q) => sum + q.formulas, 0)} 处公式，截图在 ${folder}`);
      await tab.close();
    }
  } finally { await browser.close(); server.close(); }
  if (!found) console.log('没有发现公式、图片或宽度问题');
}
