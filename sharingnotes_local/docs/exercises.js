import {renderMarkdown} from './render.js?v=quote-math-3';
import {homeworkUrl as exercisePath, homeworkAnchor as questionAnchor, paperUrl} from './homework-links.js?v=papers-1';

const $ = id => document.getElementById(id);
const order = new Intl.Collator('zh-CN', {numeric:true});
let catalogRequest;

export function exerciseSection(params) {
  return ['homework', 'past-papers'].includes(params.get('view')) ? params.get('view') : '';
}

export function homeworkUrl(course, assignment = '', section = 'homework') {
  return '/sharingnotes' + exercisePath(course, assignment, '', section);
}

function bank(section) {
  return section === 'past-papers' ? '/sharingnotes/past-papers/' : '/sharingnotes/homework-bank/';
}

async function loadCatalog(section) {
  const response = await fetch(bank(section) + 'catalog.json', {cache:'no-cache', signal:AbortSignal.timeout(15000)});
  if (!response.ok) throw new Error('题目目录读取失败');
  const catalog = await response.json();
  if (catalog.schemaVersion !== 1 || !Array.isArray(catalog.questions)) throw new Error('题目目录格式无效');
  return catalog.questions;
}

export function loadHomework(section) {
  if (section === 'past-papers') return loadCatalog(section);
  catalogRequest ??= loadCatalog(section)
    .catch(error => { catalogRequest = null; throw error; });
  return catalogRequest;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function chapterLink(group, className) {
  const link = el('a', className);
  link.href = homeworkUrl(group.course, group.title, group.section);
  link.dataset.courseSection = group.section;
  return link;
}

function summary(group) {
  const figures = group.questions.flatMap(q => q.attachments).filter(a => a.type.startsWith('image/')).length;
  return group.questions.length + ' 道题' + (figures ? ' · ' + figures + ' 幅配图' : '');
}

function chapterCard(group) {
  const card = el('article', 'workspace-note');
  const link = chapterLink(group, 'workspace-note-open homework-card');
  const first = group.questions[0];
  const preview = el('div', 'homework-preview');
  // Keep the first paragraph's typeset math; omit block formulas and tables in the list.
  const body = el('div');
  body.innerHTML = renderMarkdown(first.statement.split(/\n\s*\n/)[0]);
  const paragraph = body.querySelector('p');
  if (paragraph) {
    for (const a of paragraph.querySelectorAll('a')) a.replaceWith(...a.childNodes);
    preview.append(paragraph);
  }
  link.append(el('span', 'course-badge', group.course), el('h3', '', group.title), preview,
    el('span', 'workspace-note-meta', summary(group)));
  card.append(link);
  return card;
}

function attachment(asset, section) {
  const figure = el('figure', 'homework-figure');
  const link = el('a');
  link.href = bank(section) + asset.path;
  link.target = '_blank';
  link.rel = 'noopener';
  if (asset.type.startsWith('image/')) {
    const img = el('img');
    img.alt = asset.name;
    img.src = link.href;
    img.loading = 'lazy';
    link.append(img);
    figure.append(link, el('figcaption', '', asset.name));
  } else {
    link.textContent = '查看原题 PDF · ' + asset.name;
    figure.append(link);
  }
  return figure;
}

function renderChapter(group) {
  const body = document.createDocumentFragment();
  const toc = document.createDocumentFragment();
  for (const q of group.questions) {
    const article = el('article', 'homework-question');
    const heading = el('h2', '', q.number);
    heading.id = questionAnchor(q.id);
    const question = el('div'), solution = el('div');
    question.innerHTML = renderMarkdown(q.statement);
    solution.innerHTML = renderMarkdown(q.solution);
    article.append(heading, question);
    if (q.source) {
      const link = el('a', 'quiet-button', '原题 · 卷面第 ' + q.source.printedPage + ' 页');
      link.href = '/sharingnotes' + paperUrl(q.source);
      link.target = '_blank';
      link.rel = 'noopener';
      article.append(link);
    }
    const assets = q.attachments;
    article.append(...assets.filter(asset => asset.role !== 'solution').map(asset => attachment(asset, group.section)),
      el('h4', 'homework-solution-title', '解析'), solution,
      ...assets.filter(asset => asset.role === 'solution').map(asset => attachment(asset, group.section)));
    body.append(article);
    const jump = el('button', '', q.number);
    jump.type = 'button';
    jump.dataset.anchor = heading.id;
    jump.dataset.depth = '2';
    toc.append(jump);
  }
  $('homework-meta').textContent = summary(group);
  $('homework-body').replaceChildren(body);
  $('toc').replaceChildren(toc);
  $('toc-count').textContent = group.questions.length;
}

export function renderHomework(rows, course, assignment, section) {
  const exams = section === 'past-papers';
  for (const button of $("course-list").querySelectorAll("[data-course]")) {
    const name = button.dataset.course;
    button.querySelector(".course-count").textContent = name ? rows.filter(q => q.course === name).length : rows.length;
  }
  const groups = new Map();
  for (const row of rows) {
    if (course && row.course !== course) continue;
    const key = homeworkUrl(row.course, row.chapter, section);
    if (!groups.has(key)) groups.set(key, {course:row.course, title:row.chapter, questions:[], section});
    groups.get(key).questions.push(row);
  }
  const sorted = [...groups.values()].sort((a,b) => order.compare(a.course,b.course) || order.compare(a.title,b.title));
  for (const group of sorted) group.questions.sort((a,b) =>
    (a.position ?? Infinity) - (b.position ?? Infinity) || order.compare(a.number,b.number));
  $('lesson-list').replaceChildren(...sorted.map(group => {
    const link = chapterLink(group, 'lesson-button homework-chapter-link');
    link.append(el('span', 'lesson-title', group.title), el('span', 'lesson-meta', (course ? '' : group.course + ' · ') + summary(group)));
    if (course === group.course && assignment === group.title) {
      link.classList.add('active');
      link.setAttribute('aria-current','page');
    }
    return link;
  }));
  if (assignment) {
    const selected = groups.get(homeworkUrl(course, assignment, section));
    if (selected) renderChapter(selected);
    else $('homework-body').textContent = exams ? '当前课程没有这套试卷。' : '当前课程没有这组作业。';
    return;
  }
  const total = sorted.reduce((count, group) => count + group.questions.length, 0);
  const overview = $('homework-overview');
  overview.replaceChildren();
  if (total) {
    for (const [value, unit] of [[sorted.length,exams ? ' 套试卷' : ' 组作业'], [total,' 道题']]) {
      const stat = el('span');
      stat.append(el('strong', '', String(value)), unit);
      overview.append(stat);
    }
    $('homework-list').replaceChildren(...sorted.map(chapterCard));
  } else {
    $('homework-list').replaceChildren(el('p', 'workspace-empty', exams ? '暂无往年试卷。' : '这门课暂时还没有已发布的课后作业。'));
  }
}
