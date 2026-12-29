// Typesets every formula of the questions on stdin the way the site does, but strictly:
// the site shows a broken formula in red, here it is reported.
//   [{label, statement, solution}] -> [{label, problem}]
import {readFileSync} from 'node:fs';
import {lexMarkdown, protectMarkdownMath} from '../sharingnotes_local/docs/render.js';

// The browser build of KaTeX, handed the module object it looks for.
const built = {exports: {}};
new Function('module', 'exports', readFileSync(new URL('../sharingnotes_local/docs/vendor/katex/katex.min.js', import.meta.url), 'utf8'))(built, built.exports);
const katex = built.exports;
const problems = [];
for (const {label, ...texts} of JSON.parse(readFileSync(0, 'utf8'))) {
  for (const [name, title] of [['statement', '题干'], ['solution', '解析']]) {
    const report = problem => problems.push({label, problem: title + '：' + problem});
    const {text, tokens} = protectMarkdownMath(texts[name]);
    for (const {text: formula, display} of tokens) {
      try { katex.renderToString(formula, {displayMode: display, throwOnError: true, trust: false, strict: 'ignore', maxExpand: 500}); }
      catch (error) { report('公式无法排版 ' + formula.slice(0, 80).replace(/\n/g, ' ') + ' —— ' + error.message.split('\n')[0].slice(0, 160)); }
    }
    // What is left after the formulas and the code are taken out is read as plain words.
    const visit = token => {
      if (['code', 'codespan', 'html'].includes(token.type)) return;
      const children = token.tokens || token.items || (token.type === 'table' ? [...token.header, ...token.rows.flat()] : null);
      if (children) return children.forEach(visit);
      const words = token.text || '';
      if (/(?<!\\)\$/.test(words)) report('有落单的 $：' + words.slice(0, 60).replace(/\n/g, ' '));
      if (words.includes('**')) report('加粗没有生效：' + words.slice(0, 60).replace(/\n/g, ' '));
      if (/\\(?:frac|sqrt|theta|lambda|alpha|times|approx|mathrm|text)\b/.test(words)) report('公式没有放在 $ 里：' + words.slice(0, 60).replace(/\n/g, ' '));
    };
    lexMarkdown(text).forEach(visit);
  }
}
process.stdout.write(JSON.stringify(problems));
