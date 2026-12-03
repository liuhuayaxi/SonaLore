import {renderMarkdown} from './markdown-reader.js';

const $ = id => document.getElementById(id);
const category = new URLSearchParams(location.search).get('category') || '';
const form = $('questionForm');
const fields = form.elements;
const collator = new Intl.Collator('zh-CN', {numeric:true});
let catalog, editing, openKey;

if (category) {
  $('homeworkCourse').textContent = category;
  $('homeworkCourse').hidden = false;
  $('homeworkBack').href = '/workspace?' + new URLSearchParams({category});
}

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
  article.append(header, markdown(question.statement));
  for (const asset of question.attachments) {
    const link = el('a');
    link.href = '/api/homework/' + question.id + '/files/' + encodeURIComponent(asset.file) + '?' + new URLSearchParams({course:question.course});
    link.target = '_blank';
    link.rel = 'noopener';
    if (asset.type.startsWith('image/')) {
      const img = el('img');
      img.alt = asset.name; img.loading = 'lazy'; img.src = link.href;
      link.append(img);
    } else link.textContent = '查看 PDF · ' + asset.name;
    article.append(link);
  }
  article.append(el('h4', '解析'), markdown(question.solution || '待补解析'));
  if (!question.publish) article.append(el('small', '仅在本地整理'));
  return article;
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
      const questions = rows.filter(q => q.chapter === chapter).sort((a,b) => collator.compare(a.number,b.number));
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
  $('status').textContent = catalog.questions.length ? '' : category ? '这门课还没有作业。' : '目前还没有课后作业。';
}
async function load() {
  const response = await fetch('/api/homework?' + new URLSearchParams({category}), {cache:'no-store'});
  if (!response.ok) throw new Error('读取作业失败（' + response.status + '）');
  catalog = await response.json();
  render();
  $('add').disabled = false;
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
  fields.publish.checked = Boolean(q?.publish);
  for (const key of ['chapter','number','statement','solution']) fields[key].value = q?.[key] || '';
  if (!q && openKey) {
    const [course,chapter] = JSON.parse(openKey);
    if (courses.includes(course)) { fields.course.value = course; listChapters(); fields.chapter.value = chapter; }
  }
  $('editorTitle').textContent = q ? '编辑题目' : '添加题目';
  $('existing').textContent = (q?.attachments || []).map(asset => asset.name).join('、');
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
  payload.set('question_id', editing.id); payload.set('revision', editing.revision);
  button.disabled = true;
  try {
    const response = await fetch('/api/homework', {method:'POST', headers:{'X-SonaLore-Client':'course-files'}, body:payload});
    if (!response.ok) throw new Error((await response.json()).detail || '保存失败');
    openKey = JSON.stringify([fields.course.value, fields.chapter.value.trim()]);
    $('editor').close();
    await load().catch(error => { $('status').textContent = '题目已保存。' + error.message; });
  } catch (error) { $('editStatus').textContent = error.message; }
  finally { button.disabled = false; }
};
load().catch(error => { $('status').textContent = error.message; });
