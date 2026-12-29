"""A chapter of homework or an exam paper as one Markdown file (docs/题目与试卷.md describes it).

Reads and checks such a file, works out what it changes in the library, and writes a chapter of the
library back out. It touches neither the library nor the network; scripts/questions.py does that.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .homework import FIGURE_LIMIT, HOMEWORK_BANK, IMAGE_NAME, PAPER_BANK, TYPES, file_type, natural

BANKS = {'homework': HOMEWORK_BANK, 'papers': PAPER_BANK}
FENCE = re.compile(r' {0,3}(`{3,}|~{3,})')
FIGURE = re.compile(r'!\[(.*)\]\(([^()\s]+)\)\s*')
PAGE = re.compile(r'<!--\s*page\s*[:：]\s*(\d+)\s*(?:/\s*(\d+)\s*)?-->\s*')  # in the PDF / as printed
OPTION = re.compile(r'(?:[A-H][.．、]|[（(][A-Ha-h1-9一二三四五六七八九][)）])\s*\S')
UNFINISHED = re.compile(r'TODO|FIXME|待补|（略）|\(略\)|此处省略')
DEAD_LINK = re.compile(r'\]\((?:/api/|/sharingnotes/|file:|https?://(?:127\.0\.0\.1|localhost)|[^)\s]*\.pdf(?:[#?)]))', re.I)


class Invalid(ValueError):
    """Everything that is wrong with a file, at once."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__('\n'.join(self.problems))


@dataclass
class Figure:
    caption: str
    file: str
    role: str  # statement or solution


@dataclass
class Question:
    number: str
    line: int
    page: int | None = None
    printed: int | None = None
    statement: str = ''
    solution: str = ''
    figures: list[Figure] = field(default_factory=list)


@dataclass
class Batch:
    bank: str
    course: str
    chapter: str
    questions: list[Question]
    folder: Path
    pdf: Path | None = None
    pdf_name: str = ''
    first_page: int = 1


def key(number):
    """五.4 · 方解石晶片 is question 五.4; the words after the dot may be reworded."""
    return number.split(' · ', 1)[0].strip()


def outside_code(text):
    """Each line, and whether it is ordinary text rather than code or a formula of its own."""
    fence, formula = '', False
    for line in text.split('\n'):
        mark = FENCE.match(line)
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not line.strip(' `~'):
                fence = ''
            yield line, False
        elif mark:
            fence = mark[1]
            yield line, False
        else:
            inside = formula
            if line.count('$$') % 2:
                formula = not formula
            yield line, not (inside or formula)


def break_options(text):
    """Markdown joins lines; the options of a choice question each need their own.

    Short options that share a line on purpose end in a full-width space and are left alone."""
    lines = []
    for line, plain in outside_code(text):
        if plain and lines and OPTION.match(line) and lines[-1].strip() and not lines[-1].endswith(('  ', '\\', '\u3000')) and not lines[-1].startswith('|'):
            lines[-1] += '  '
        lines.append(line)
    return '\n'.join(lines)


def parse(path):
    path = Path(path)
    lines = path.read_text(encoding='utf-8-sig').replace('\r\n', '\n').split('\n')
    problems, head, at = [], {}, 0
    if lines[0].strip() == '---':
        for at, line in enumerate(lines[1:], 1):
            if line.strip() == '---':
                break
            name, colon, value = line.partition(':')
            if line.strip() and not colon:
                problems.append(f'第 {at + 1} 行：文件头应写成“名称: 内容”')
            elif line.strip():
                head[name.strip()] = value.strip()
        else:
            raise Invalid(['文件头没有结束，缺少第二行 ---'])
    else:
        raise Invalid(['第 1 行应为 ---，后面写 bank、course、chapter'])
    unknown = set(head) - {'bank', 'course', 'chapter', 'pdf', 'pdf_name', 'first_page'}
    if unknown:
        problems.append('文件头有不认识的项目：' + '、'.join(sorted(unknown)))
    bank = head.get('bank', '')
    if bank not in BANKS:
        problems.append('文件头的 bank 应为 homework（课后作业）或 papers（往年试卷）')
    for name in ('course', 'chapter'):
        if not head.get(name):
            problems.append('文件头缺少 ' + name)
    if head.get('first_page') and not head['first_page'].isdigit():
        problems.append('first_page 应为本卷第一页在 PDF 中的页码')

    questions, body, solving = [], {}, False
    for index, (line, plain) in enumerate(outside_code('\n'.join(lines[at + 1:])), at + 2):
        title = re.fullmatch(r'##\s+(\S.*?)\s*', line) if plain else None
        if title:
            questions.append(Question(title[1], index))
            body[len(questions) - 1] = {'statement': [], 'solution': []}
            solving = False
            continue
        if not questions:
            if line.strip():
                problems.append(f'第 {index} 行：第一个“## 题号”之前不应有内容')
            continue
        question, texts = questions[-1], body[len(questions) - 1]
        role = 'solution' if solving else 'statement'
        if plain and not solving and re.fullmatch(r'###\s+解析\s*', line):
            solving = True
            continue
        if plain and re.match(r'#\s', line):
            problems.append(f'第 {index} 行：题干和解析里不要用一级标题')
        page = PAGE.fullmatch(line) if plain else None
        if page:
            question.page, question.printed = int(page[1]), int(page[2]) if page[2] else None
            continue
        figure = FIGURE.fullmatch(line) if plain else None
        if figure:
            question.figures.append(Figure(IMAGE_NAME.sub('', figure[1].strip()), figure[2], role))
            if texts[role] and not texts[role][-1].strip():
                texts[role].pop()  # the blank line that set the figure apart
            continue
        texts[role].append(line)
    for index, question in enumerate(questions):
        question.statement = break_options('\n'.join(body[index]['statement']).strip())
        question.solution = break_options('\n'.join(body[index]['solution']).strip())
    if problems:
        raise Invalid(problems)
    pdf = path.parent / head['pdf'] if head.get('pdf') else None
    return Batch(bank, head['course'], head['chapter'], questions, path.parent, pdf,
                 head.get('pdf_name') or (pdf.name if pdf else ''), int(head.get('first_page') or 1))


def image_type(data):
    """The extension the content asks for, or None when readers could not see it."""
    try:
        kind = file_type(data[:16])
    except Exception:  # noqa: BLE001 - said in the words of check()
        return None
    return None if kind == 'pdf' else kind


def check(batch):
    """Problems that must be put right, and things worth a look."""
    problems, notes, seen = [], [], {}
    if not batch.questions:
        problems.append('文件里没有题目，每题以“## 题号”开头')
    pages = 0
    if batch.pdf:
        if batch.bank != 'papers':
            problems.append('只有往年试卷使用 pdf')
        elif not batch.pdf.is_file() or batch.pdf.read_bytes()[:5] != b'%PDF-':
            problems.append('找不到原卷 PDF：' + str(batch.pdf))
        else:
            import pymupdf
            with pymupdf.open(batch.pdf) as document:
                pages = len(document)
    used = set()
    for question in batch.questions:
        where = f'{question.number}（第 {question.line} 行）'
        if question.number in seen:
            problems.append(f'{where}：题号重复，第 {seen[question.number]} 行已有')
        seen[question.number] = question.line
        if not question.statement:
            problems.append(where + '：没有题干')
        if not question.solution:
            problems.append(where + '：没有解析，题干后面写一行“### 解析”再写解析')
        if pages and not question.page:
            problems.append(where + '：没有写原卷页码，在题号下面加 <!-- page: 页码 -->')
        elif pages and question.page > pages:
            problems.append(f'{where}：原卷只有 {pages} 页，页码写成了 {question.page}')
        for text in (question.statement, question.solution):
            plain = '\n'.join(line for line, ordinary in outside_code(text) if ordinary)
            if UNFINISHED.search(plain):
                problems.append(f'{where}：还有没写完的内容“{UNFINISHED.search(plain)[0]}”')
            if DEAD_LINK.search(plain):
                problems.append(f'{where}：链接指向本机或 PDF，读者打不开：{DEAD_LINK.search(plain)[0]}')
            if re.search(r'!\[[^\]]*\]\(', plain):
                problems.append(where + '：图片要单独占一行，文件名里不要有空格和括号')
        for figure in question.figures:
            file = batch.folder / figure.file
            used.add(file.resolve())
            if not file.is_file():
                problems.append(f'{where}：找不到图片 {figure.file}')
            elif not image_type(file.read_bytes()[:16]):
                problems.append(f'{where}：{figure.file} 不是 PNG、JPG 或 WebP')
            elif file.stat().st_size > FIGURE_LIMIT:
                problems.append(f'{where}：{figure.file} 超过 25 MB')
            if not figure.caption:
                problems.append(f'{where}：{figure.file} 没有图注')
            if figure.role == 'statement' and re.search(r'解答|答案|解析', figure.caption):
                notes.append(f'{where}：“{figure.caption}”放在题干里，看题时就会看到答案；解答图应放在“### 解析”之后')
    for folder in {file.parent for file in used if file.parent.is_dir()}:
        spare = [file.name for file in sorted(folder.iterdir()) if file.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'} and file.resolve() not in used]
        if spare:
            notes.append('没有题目用到的图片：' + '、'.join(spare))
    return problems, notes


@dataclass
class Plan:
    """What the file changes: ``changes`` as the library saves them, ``files`` the figures and the
    paper they need, by their hash. The rest is for telling the user."""
    changes: list = field(default_factory=list)
    files: dict = field(default_factory=dict)
    added: list = field(default_factory=list)
    updated: list = field(default_factory=list)  # (number, what)
    unchanged: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    left: list = field(default_factory=list)  # in the library, not in the file


LABELS = {'number': '题号', 'statement': '题干', 'solution': '解析', 'position': '顺序', 'source': '原卷页', 'attachments': '配图', 'publish': '发布'}


def view(row):
    """What readers see of a question; what parse() tidies by itself is no edit."""
    source = row.get('source') or {}
    return {**{k: row.get(k) for k in ('number', 'position')}, 'publish': bool(row.get('publish')),
            **{k: break_options(row[k].strip()) for k in ('statement', 'solution')},
            'source': [source.get(k) for k in ('sha256', 'page', 'printedPage', 'name')],
            'attachments': sorted(((a.get('sha256') or a.get('file'), IMAGE_NAME.sub('', a['name']), a.get('role') or 'statement')
                                   for a in row['attachments'] if not is_sheet(a)), key=lambda a: a[2] == 'solution')}


def is_sheet(asset):
    """A PDF kept with a question in the workbench. It is not published, and no file mentions it."""
    return asset.get('type') == TYPES['pdf']


def match(rows, batch):
    """The question each part of the file means: by its whole number, else by the number before the dot."""
    whole, short = {row['number']: row for row in rows}, {}
    for row in rows:
        short.setdefault(key(row['number']), []).append(row)
    asked = [key(question.number) for question in batch.questions]
    pairs = {}
    for question in batch.questions:
        same = short.get(key(question.number), [])
        pairs[question.number] = whole.get(question.number) or (
            same[0] if len(same) == 1 and asked.count(key(question.number)) == 1 else None)
    return pairs


def plan(batch, rows, replace=False, publish=True):
    """``rows``: the course as /api/homework lists it. Questions that the file leaves out stay as they are."""
    bank = BANKS[batch.bank]
    rows = [row for row in rows if row['course'] == batch.course and row['chapter'] == batch.chapter and row['bank'] == bank]
    pairs, result, paper = match(rows, batch), Plan(), None
    if batch.pdf:
        content = batch.pdf.read_bytes()
        paper = {'sha256': hashlib.sha256(content).hexdigest(), 'name': batch.pdf_name, 'first': batch.first_page}
        result.files[paper['sha256']] = batch.pdf
    elif sources := [row['source'] for row in rows if row.get('source')]:
        paper = {'sha256': sources[0]['sha256'], 'name': sources[0]['name'], 'first': sources[0]['page'] - sources[0]['printedPage'] + 1}
    whole = replace or {row['id'] for row in rows} <= {row['id'] for row in pairs.values() if row}
    last = max((row.get('position') or 0 for row in rows), default=0)
    for order, question in enumerate(batch.questions, 1):
        old = pairs[question.number]
        attachments = [{'file': a['file'], 'name': a['name'], 'type': a['type']} for a in old['attachments'] if is_sheet(a)] if old else []
        for figure in question.figures:
            path = batch.folder / figure.file
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            result.files[sha] = path
            attachments.append({'sha256': sha, 'name': figure.caption, 'role': figure.role})
        alone = batch.bank == 'papers' and sum(key(q.number) == key(question.number) for q in batch.questions) == 1
        label = '|'.join((batch.course, batch.chapter, key(question.number) if alone else question.number))
        new = {'id': old['id'] if old else hashlib.md5((('past-paper|' if batch.bank == 'papers' else 'homework|') + label).encode()).hexdigest(),
               'bank': bank, 'course': batch.course, 'chapter': batch.chapter, 'number': question.number, 'revision': old['revision'] if old else 0,
               'statement': question.statement, 'solution': question.solution, 'publish': publish, 'attachments': attachments}
        if batch.bank == 'papers':
            if whole or not old:
                last += 1
            new['position'] = order if whole else old['position'] if old else last
            new['source'] = None
            if paper and question.page:
                new['source'] = {'sha256': paper['sha256'], 'name': paper['name'], 'page': question.page,
                                 'printedPage': question.printed or question.page - paper['first'] + 1}
        if not old:
            result.added.append(question.number)
        else:
            before, after = view(old), view(new)
            what = [text for name, text in LABELS.items() if before[name] != after[name]]
            if not what:
                result.unchanged.append(question.number)
                continue
            result.updated.append((question.number, what))
        result.changes.append(new)
    meant = {row['id'] for row in pairs.values() if row}
    rest = [row for row in rows if row['id'] not in meant]
    if replace:
        result.removed = [row['number'] for row in rest]
        result.changes += [{'id': row['id'], 'course': row['course'], 'chapter': row['chapter'], 'number': row['number'],
                            'revision': row['revision'], 'delete': True} for row in rest]
    else:
        result.left = [row['number'] for row in rest]
    needed = {a.get('sha256') for change in result.changes for a in change.get('attachments', [])}
    needed |= {(change.get('source') or {}).get('sha256') for change in result.changes}
    result.files = {sha: path for sha, path in result.files.items() if sha in needed}
    return result


def export(bank, rows, folder, fetch):
    """Write a chapter as a file that plan() takes back without a change. ``fetch(row, asset)`` returns the bytes of a figure."""
    folder = Path(folder)
    rows = sorted(rows, key=lambda row: (row.get('position') or 0, natural(row['number'])))
    out = ['---', 'bank: ' + bank, 'course: ' + rows[0]['course'], 'chapter: ' + rows[0]['chapter'], '---', '']
    (folder / 'figures').mkdir(parents=True, exist_ok=True)

    def figures(row, role):
        for asset in row['attachments']:
            if is_sheet(asset) or (asset.get('role') or 'statement') != role:
                continue
            name = f"figures/{asset['sha256'][:16]}{Path(asset['file']).suffix}"
            (folder / name).write_bytes(fetch(row, asset))
            out.extend([f"![{IMAGE_NAME.sub('', asset['name'])}]({name})", ''])
    for row in rows:
        out.extend(['## ' + row['number'], ''])
        if row.get('source'):
            out.extend([f"<!-- page: {row['source']['page']} / {row['source']['printedPage']} -->", ''])
        out.extend([row['statement'], ''])
        figures(row, 'statement')
        out.extend(['### 解析', '', row['solution'], ''])
        figures(row, 'solution')
    file = folder / 'questions.md'
    file.write_text('\n'.join(out), encoding='utf-8')
    return file
