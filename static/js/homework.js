import {renderMarkdown} from './markdown-reader.js';

const $ = id => document.getElementById(id);
const query = new URLSearchParams(location.search);
const category = query.get('category') || '';
const papers = query.get('bank') === 'past-papers', bank = papers ? 'past-papers' : 'homework-bank', bankName = papers ? '往年试卷' : '课后作业';
const form = $('questionForm');
const fields = form.elements;
const collator = new Intl.Collator('zh-CN', {numeric:true});
let catalog, editing, openKey, kept = [];

if (category) {
  $('homeworkCourse').textContent = category;
  $('homeworkCourse').hidden = false;
  $('homeworkBack').href = '/workspace?' + new URLSearchParams({category});
}

for (const link of $('banks').children) {
  const target = new URLSearchParams(query);
  target.set('bank', link.dataset.bank);
  link.href = '?' + target;
  if (link.dataset.bank === bank) link.setAttribute('aria-current', 'page');
}
document.querySelector('.homework-heading h1').textContent = bankName;
document.title = bankName + ' · SonaLore';
$('chapterLabel').textContent = papers ? '试卷' : '章节';

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function markdown(text) {
  const node = el('div', '', 'markdown');
  node.innerHTML = renderMarkdown(text);
  return node;
}
function card(question) {
  const article = el('article'), header = el('header', '', 'homework-question-header');
  const edit = el('button', '编辑', 'ui-button');
  edit.type = 'button';
  edit.onclick = () => editQuestion(question);
  header.append(el('h3', question.number), edit);
  article.append(header, markdown(question.statement), ...files(question, false));
  if (question.source) article.append(el('small', '原卷 ' + question.source.name + ' · PDF 第 ' + question.source.page + ' 页'));
  article.append(el('h4', '解析'), markdown(question.solution || '待补解析'), ...files(question, true));
  if (!question.publish) article.append(el('small', '草稿，只在本地'));
  return article;
}
function files(question, solution) {
  return question.attachments.filter(asset => (asset.role === 'solution') === solution).map(asset => {
    const link = el('a');
    link.href = '/api/homework/' + question.id + '/files/' + encodeURIComponent(asset.file) + '?' + new URLSearchParams({course:question.course});
    link.target = '_blank';
    link.rel = 'noopener';
    if (asset.type.startsWith('image/')) {
      const img = el('img');
      img.alt = asset.name; img.loading = 'lazy'; img.src = link.href;
      link.append(img);
    } else link.textContent = '查看 PDF · ' + asset.name;
    return link;
  });
}
function render() {
  const root = $('courses');
  root.replaceChildren();
  for (const course of catalog.courses) {
    const rows = catalog.questions.filter(q => q.course === course);
    if (!rows.length) continue;
    const section = el('section', '', 'homework-course');
    section.append(el('h2', course));
    const chapters = [...new Set(rows.map(q => q.chapter))].sort(collator.compare);
    for (const chapter of chapters) {
      const questions = rows.filter(q => q.chapter === chapter).sort((a,b) => (a.position || 0) - (b.position || 0) || collator.compare(a.number,b.number));
      const details = el('details'), summary = el('summary', chapter);
      summary.append(el('small', questions.length + ' 题'));
      details.append(summary);
      const key = JSON.stringify([course,chapter]);
      function show() {
        if (details.children.length === 1) details.append(...questions.map(card));
      }
      if (key === openKey) { details.open = true; show(); }
      details.ontoggle = () => { if (details.open) { openKey = key; show(); } };
      section.append(details);
    }
    root.append(section);
  }
  $('status').textContent = catalog.questions.length ? '' : (category ? '这门课还没有' : '目前还没有') + bankName + '。';
}
async function load() {
  const response = await fetch('/api/homework?' + new URLSearchParams({category, bank}), {cache:'no-store'});
  if (!response.ok) throw new Error('读取' + bankName + '失败（' + response.status + '）');
  catalog = await response.json();
  render();
  $('add').disabled = false;
}
// Saved questions go online by themselves within seconds; say when they have, or why not.
let watching = 0;
async function watchOnline(tries = 40) {
  const turn = ++watching;
  for (; tries > 0 && turn === watching; tries--) {
    const state = await fetch('/api/homework/online', {cache:'no-store'}).then(response => response.json()).catch(() => null);
    if (turn !== watching) return;
    const last = state?.banks?.[bank], failed = Boolean(last?.error), settled = !state?.waiting && Boolean(last);
    $('online').dataset.state = failed ? 'error' : '';
    $('online').textContent = !state?.enabled ? '这台电脑没有打开自动发布' : failed ? '还没有上线：' + last.error
      : settled ? '线上与本地一致 · ' + new Date(last.at).toLocaleTimeString('zh-CN', {hour:'2-digit', minute:'2-digit'}) : '正在同步到线上…';
    if (!state?.enabled || settled && !failed) return;
    await new Promise(next => setTimeout(next, 1500));
  }
}
function listKept() {
  $('existing').replaceChildren(...kept.map(asset => {
    const row = el('li'), remove = el('button', '移除', 'ui-button');
    remove.type = 'button';
    remove.onclick = () => { kept = kept.filter(other => other !== asset); listKept(); };
    row.append(el('span', asset.name));
    if (asset.type.startsWith('image/')) {
      const place = el('select', '', 'field-select');
      place.setAttribute('aria-label', asset.name + ' 放在');
      place.append(new Option('题目里', 'statement'), new Option('解析里', 'solution'));
      place.value = asset.role || 'statement';
      place.onchange = () => { asset.role = place.value; };
      row.append(place);
    }
    row.append(remove);
    return row;
  }));
}
function listChapters() {
  const names = catalog.questions.filter(q => q.course === fields.course.value).map(q => q.chapter);
  $('chapterList').replaceChildren(...[...new Set(names)].map(name => new Option(name, name)));
}
function editQuestion(q) {
  form.reset();
  editing = q || {id:crypto.randomUUID().replaceAll('-', ''), revision:0};
  const courses = q ? [q.course] : category ? [category] : catalog.courses;
  fields.course.replaceChildren(...courses.map(course => new Option(course, course)));
  if (!q && !category) fields.course.prepend(new Option('选择课程', '', true, true));
  listChapters();
  fields.publish.checked = q ? Boolean(q.publish) : true;
  for (const key of ['chapter','number','statement','solution']) fields[key].value = q?.[key] || '';
  if (!q && openKey) {
    const [course,chapter] = JSON.parse(openKey);
    if (courses.includes(course)) { fields.course.value = course; listChapters(); fields.chapter.value = chapter; }
  }
  $('editorTitle').textContent = q ? '编辑题目' : '添加题目';
  kept = (q?.attachments || []).map(asset => ({...asset}));
  listKept();
  $('remove').hidden = !q;
  $('remove').textContent = '删除题目';
  $('editStatus').textContent = '';
  $('editor').showModal();
}
fields.course.onchange = listChapters;
$('add').onclick = () => editQuestion(null);
$('cancel').onclick = () => $('editor').close();
form.onsubmit = async event => {
  event.preventDefault();
  const button = form.querySelector('[type=submit]'), payload = new FormData(form);
  if (!fields.files.files.length) payload.delete('files');
  payload.set('question_id', editing.id); payload.set('revision', editing.revision); payload.set('bank', bank);
  payload.set('keep', JSON.stringify(kept.map(({file, name, role}) => ({file, name, role}))));
  await send('/api/homework', payload, button);
};
async function send(address, body, button) {
  button.disabled = true;
  try {
    const response = await fetch(address, {method:'POST', headers:{'X-SonaLore-Client':'course-files'}, body});
    if (!response.ok) throw new Error((await response.json()).detail || '保存失败');
    openKey = JSON.stringify([fields.course.value, fields.chapter.value.trim()]);
    $('editor').close();
    $('online').textContent = '正在同步到线上…';
    setTimeout(watchOnline, 1000);
    await load().catch(error => { $('status').textContent = '已保存。' + error.message; });
  } catch (error) { $('editStatus').textContent = error.message; }
  finally { button.disabled = false; }
}
$('remove').onclick = async event => {
  const button = event.currentTarget;
  if (button.textContent !== '确认删除') { button.textContent = '确认删除'; return; }
  const {id, course, revision, chapter, number} = editing, body = new FormData();
  body.set('message', new Blob([JSON.stringify({questions:[{id, course, revision, chapter, number, delete:true}]})]), 'questions.json');
  await send('/api/homework/batch', body, button);
};
watchOnline(3);
load().catch(error => { $('status').textContent = error.message; });
