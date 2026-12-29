import {homeworkUrl, paperUrl} from '../../docs/homework-links.js';
import {readerUrl} from './origin.js';
import {fold} from './search-text.js';

const bank = '/past-papers/';
const types = {png:'image/png', jpg:'image/jpeg', webp:'image/webp'};
const order = new Intl.Collator('zh-CN', {numeric:true});
const assetPattern = /^figures\/[a-f0-9]{64}\.(png|jpg|webp)$/;
const numberKey = text => fold(text).replace(/[‐‑‒–—−]/gu, '-').replace(/^习题(?=\d)/u, '');
const matchesNumber = (row, input) => {
  const key = numberKey(row.number), wanted = numberKey(input);
  return wanted && (key === wanted || key.split('·', 1)[0] === wanted);
};
const matchesText = (text, filters) => filters.every(term => fold(text).includes(term));
export const searchTerms = text => [...new Set(text.normalize('NFKC').split(/[\s,，、;；]+/u).map(fold).filter(Boolean))];

function source(row) {
  const ref = row.source;
  if (!ref || !/^[a-f0-9]{32}\.pdf$/.test(ref.file) || !/^[a-f0-9]{64}$/.test(ref.sha256) || !Number.isSafeInteger(ref.page) || ref.page < 1) return null;
  return {name:ref.name, pdf_page:ref.page, printed_page:ref.printedPage,
    url:readerUrl(paperUrl(ref))};
}

export class PastPaperReader {
  constructor(reader) {
    this.reader = reader;
  }

  async catalog() {
    const catalog = await this.reader.json(bank + 'catalog.json');
    if (catalog?.schemaVersion !== 1 || !Array.isArray(catalog.questions)) throw Error('题目目录格式无效');
    return catalog.questions;
  }

  url(row, question = true) {
    return readerUrl(homeworkUrl(row.course, row.chapter, question ? row.id : '', 'past-papers'));
  }

  metadata(row) {
    return {id:row.id, course:row.course, paper:row.chapter, number:row.number, url:this.url(row), source:source(row)};
  }

  async list({course='', paper='', number='', query='', offset=0, limit=20, groupsOnly=false} = {}) {
    const rows = await this.catalog();
    const courses = [...new Set(rows.map(row => row.course))];
    const key = fold(course);
    const exact = courses.find(name => fold(name) === key);
    const matched = exact ? [exact] : courses.filter(name => fold(name).includes(key));
    if (key && matched.length > 1) throw Error('请指定课程全名：' + matched.join('、'));
    const groupKey = fold(paper);
    const terms = searchTerms(query);
    const filtered = rows.filter(row => (!key || row.course === matched[0])
      && fold(row.chapter).includes(groupKey) && (!number || matchesNumber(row, number)))
      .sort((a,b) => order.compare(a.course,b.course) || order.compare(a.chapter,b.chapter)
        || (a.position ?? Infinity) - (b.position ?? Infinity) || order.compare(a.number,b.number) || order.compare(a.id,b.id));
    const results = !terms.length ? filtered : groupsOnly
      ? filtered.filter(row => matchesText(row.course + ' ' + row.chapter, terms))
      : filtered.map(row => {
          const fields = [row.number, row.chapter, row.statement, row.course, row.solution].map(fold);
          const hits = terms.map(term => fields.findIndex(field => field.includes(term)));
          return {row, score:hits.every(index => index >= 0) ? hits.reduce((sum,index) => sum + 5 - index, 0) : 0};
        }).filter(hit => hit.score).sort((a,b) => b.score - a.score).map(hit => hit.row);
    const groups = new Map();
    for (const row of results) {
      const url = this.url(row,false);
      if (!groups.has(url)) groups.set(url,{course:row.course, paper:row.chapter,
        count:0, url, source:source(row)});
      groups.get(url).count++;
    }
    const groupList = [...groups.values()];
    if (groupsOnly) return {total:groupList.length, papers:groupList.slice(offset, offset+limit),
      next_offset:offset+limit < groupList.length ? offset+limit : null};
    return {total:results.length, papers:groupList,
      questions:results.slice(offset, offset+limit).map(row => ({...this.metadata(row),
        preview:[...row.statement.replace(/\s+/gu,' ').trim()].slice(0,180).join('')})),
      next_offset:offset+limit < results.length ? offset+limit : null};
  }

  async question(id) {
    const row = (await this.catalog()).find(item => item.id === id);
    if (!row) throw Error('没有找到题目，请从题目列表重新获取 id');
    return row;
  }

  attachments(row) {
    return row.attachments.flatMap(({path,name,type,role}, index) => {
      const match = assetPattern.exec(path);
      if (!match || types[match[1]] !== type) return [];
      return [{index:index+1,path,name,type,role:role || 'statement',url:readerUrl(bank+path)}];
    });
  }

  async read({id, include_solution=true}) {
    const row = await this.question(id);
    return {...this.metadata(row), statement:row.statement, ...(include_solution ? {solution:row.solution} : {}),
      attachments:this.attachments(row).filter(asset => include_solution || asset.role !== 'solution')
        .map(({path,...asset}) => asset)};
  }

  async image({id,index}) {
    const row = await this.question(id);
    const attachment = this.attachments(row).find(asset => asset.index === index && asset.type.startsWith('image/'));
    if (!attachment) throw Error('这道题没有该编号的配图，请核对读题工具返回的 attachments');
    const {path,...asset} = attachment;
    return {...asset, question_url:this.url(row), image:await this.reader.imageResponse(bank+path, asset.type)};
  }

  async original({id,include_image=true}) {
    const row = await this.question(id);
    const ref = source(row);
    if (!ref) throw Error('这道题尚未登记原卷页');
    const scan = row.source.scan;
    const expected = 'scans/' + row.source.file.slice(0,-4) + '-' + ref.pdf_page + '.jpg';
    const page = {...ref, question_url:this.url(row), text:'', text_truncated:false};
    if (include_image && scan === expected) page.image = await this.reader.imageResponse(bank + scan, 'image/jpeg');
    return page;
  }
}
