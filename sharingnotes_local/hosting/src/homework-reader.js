import {homeworkUrl} from '../../docs/homework-links.js';
import {readerUrl} from './origin.js';
import {fold} from './search-text.js';

const catalogPath = '/homework-bank/catalog.json';
const order = new Intl.Collator('zh-CN', {numeric:true});
const compare = (a, b) => order.compare(a.course, b.course) || order.compare(a.chapter, b.chapter)
  || order.compare(a.number, b.number) || a.id.localeCompare(b.id);
const attachmentPaths = {
  'image/png': /^[a-f0-9]{32}\/[a-f0-9]{32}\.png$/,
  'image/jpeg': /^[a-f0-9]{32}\/[a-f0-9]{32}\.jpg$/,
  'image/webp': /^[a-f0-9]{32}\/[a-f0-9]{32}\.webp$/,
  'application/pdf': /^[a-f0-9]{32}\/[a-f0-9]{32}\.pdf$/,
};

const url = (course, chapter, id) => readerUrl(homeworkUrl(course, chapter, id));
const numberKey = value => fold(value).replace(/[‐‑‒–—−]/gu, '-').replace(/^习题(?=\d)/u, '');

function numberMatches(label, number) {
  const key = numberKey(label), requested = numberKey(number);
  return Boolean(requested && (key === requested || key.split('·', 1)[0] === requested));
}

function resolveCourse(rows, input) {
  const courses = [...new Set(rows.map(row => row.course))];
  const key = fold(input);
  const exact = courses.find(course => fold(course) === key);
  if (exact) return exact;
  const matches = courses.filter(course => key && fold(course).includes(key));
  if (matches.length === 1) return matches[0];
  if (matches.length) throw Error('课程简称对应多门课，请指定：' + matches.join('、'));
  return input;
}

function metadata(row) {
  const {id, course, chapter, number} = row;
  return {id, course, chapter, number, url:url(course, chapter, id)};
}

function attachments(row) {
  return row.attachments.flatMap(({path, name, type}, index) => {
    if (!Object.hasOwn(attachmentPaths, type) || !attachmentPaths[type].test(path) || !path.startsWith(row.id+'/')) return [];
    return [{index:index+1, name, type, url:readerUrl('/homework-bank/'+path), inline:type!=='application/pdf'}];
  });
}

function chapterSummaries(rows) {
  const chapters = new Map();
  for (const {course, chapter} of rows) {
    const link = url(course, chapter);
    if (!chapters.has(link)) chapters.set(link, {course, chapter, url:link, count:0});
    chapters.get(link).count++;
  }
  return [...chapters.values()];
}

function searchMatches(rows, query) {
  const terms = [...new Set(query.normalize('NFKC').trim().split(/\s+/u).map(fold).filter(Boolean))];
  if (!terms.length) return rows;
  return rows.map(row => {
    if (numberMatches(row.number, query)) return {row, score:terms.length * 4 + 1};
    const fields = [fold(row.number), fold(row.chapter), fold(row.statement), fold(row.course)];
    const matches = terms.map(term => fields.findIndex(field => field.includes(term)));
    const score = matches.every(index => index >= 0) ? matches.reduce((sum, index) => sum + 4 - index, 0) : 0;
    return {row, score};
  }).filter(match => match.score).sort((a,b) => b.score - a.score).map(match => match.row);
}

export class HomeworkReader {
  constructor(reader) {
    this.reader = reader;
  }

  async catalog() {
    let catalog;
    try { catalog = await this.reader.json(catalogPath); }
    catch { throw Error('课后作业目录暂时无法读取，请稍后重试'); }
    if (catalog?.schemaVersion !== 1 || !Array.isArray(catalog.questions)) throw Error('课后作业目录格式无效');
    return catalog.questions;
  }

  async list({course='', chapter='', number='', query='', offset=0, limit=20}) {
    const rows = await this.catalog();
    const canonicalCourse = course && resolveCourse(rows, course);
    const chapterKey = fold(chapter);
    const filtered = rows.filter(row => (!canonicalCourse || row.course === canonicalCourse)
      && (!chapterKey || fold(row.chapter).includes(chapterKey)) && (!number || numberMatches(row.number, number))).sort(compare);
    const results = searchMatches(filtered, query);
    return {
      total:results.length,
      chapters:chapterSummaries(results),
      questions:results.slice(offset, offset+limit).map(row => ({
        ...metadata(row), preview:[...row.statement.replace(/\s+/gu, ' ').trim()].slice(0, 180).join(''),
      })),
      next_offset:offset+limit < results.length ? offset+limit : null,
    };
  }

  async question(id) {
    const row = (await this.catalog()).find(item => item.id === id);
    if (!row) throw Error('找不到这道已发布的题，请用 list_homework 重新查找');
    return row;
  }

  async read({id, include_solution=true}) {
    const row = await this.question(id);
    return {...metadata(row), statement:row.statement, ...(include_solution ? {solution:row.solution} : {}), attachments:attachments(row)};
  }

  async image({id, index}) {
    const row = await this.question(id);
    const attachment = attachments(row).find(asset => asset.index === index);
    if (!attachment) throw Error('这道题没有该编号的已发布配图，请核对 read_homework 返回的 attachments');
    const result = {...attachment, question_url:url(row.course, row.chapter, row.id)};
    if (!attachment.inline) return {...result, message:'此附件为 PDF，请打开 url 查看原题'};
    const image = await this.reader.imageResponse('/homework-bank/'+row.attachments[index-1].path, attachment.type);
    return {...result, image};
  }
}
