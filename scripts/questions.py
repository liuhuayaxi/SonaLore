#!/usr/bin/env python3
"""整理课后作业和往年试卷。说明见 docs/题目与试卷.md。

  .venv/bin/python scripts/questions.py status                 本地与线上是否一致
  .venv/bin/python scripts/questions.py list [课程]             已有的课程、章节和题数
  .venv/bin/python scripts/questions.py check 文件.md           只检查，不改任何东西
  .venv/bin/python scripts/questions.py preview 文件.md [--shots 目录]   用阅读页面查看，不保存
  .venv/bin/python scripts/questions.py add 文件.md [--replace] [--draft]  存进资料库，几秒后自动上线
  .venv/bin/python scripts/questions.py export homework 课程 章节 -o 目录   把一章取出来改
  .venv/bin/python scripts/questions.py history homework       线上以前的版本
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sonalore_app import question_files as files  # noqa: E402
from sonalore_app.sharingnotes_publish import BANKS_PATH, PublishConfig, PublishError  # noqa: E402

NAMES = {'homework': '课后作业', 'papers': '往年试卷'}
SITE = os.environ.get('SHARINGNOTES_PUBLISH_URL') or 'https://coursenote.dczxyy.uk'
service = httpx.Client(base_url=os.environ.get('SONALORE_URL', 'http://127.0.0.1:8765'), timeout=300,
                       headers={'X-SonaLore-Client': 'course-files'})


def ask(method, path, **more):
    try:
        response = service.request(method, path, **more)
    except httpx.HTTPError:
        raise ValueError(f'连不上 SonaLore（{service.base_url}），请先打开它') from None
    if response.status_code == 409:
        raise ValueError(response.json()['detail'] + '\n别的会话或工作台刚改过这些题。重新 export，把改动并进去再 add')
    if response.status_code >= 400:
        detail = response.json().get('detail') if 'json' in response.headers.get('content-type', '') else response.text[:200]
        raise files.Invalid(str(detail).split('\n'))
    return response


def rows_of(kind, course=''):
    return ask('GET', '/api/homework', params={'bank': files.BANKS[kind], 'category': course}).json()['questions']


def chapters(rows):
    counts = {}
    for row in rows:
        name = row['course'], row['chapter']
        shown, drafts = counts.get(name, (0, 0))
        counts[name] = (shown + row['publish'], drafts + (not row['publish']))
    return counts


def show(args):
    for kind, name in NAMES.items():
        for (course, chapter), (shown, drafts) in sorted(chapters(rows_of(kind)).items()):
            if args.course in course:
                print(f'{name}　{course}　{chapter}　{shown} 题' + (f'，另有草稿 {drafts} 题' if drafts else ''))


def typeset(questions):
    """Formulas and bold text that readers would see broken."""
    asked = [{'label': q.number, 'statement': q.statement, 'solution': q.solution} for q in questions]
    done = subprocess.run(['node', str(ROOT / 'scripts/check_questions.mjs')], input=json.dumps(asked), capture_output=True, text=True)
    if done.returncode:
        raise ValueError('公式检查没能运行：\n' + done.stderr[-600:])
    return [f"{found['label']}：{found['problem']}" for found in json.loads(done.stdout)]


def read(args):
    """The file and what it changes, once nothing is wrong with it."""
    batch = files.parse(args.file)
    problems, notes = files.check(batch)
    problems += typeset(batch.questions)
    courses = ask('GET', '/api/homework', params={'bank': 'none'}).json()['courses']
    if batch.course not in courses:
        raise files.Invalid([*problems, f'资料库里没有“{batch.course}”这门课。已有：' + '、'.join(courses)])
    rows = rows_of(batch.bank, batch.course)
    there = [chapter for _, chapter in sorted(chapters(rows))]
    if batch.chapter not in there:
        notes.append(f'“{batch.course} · {batch.chapter}”是新的一章。这门课已有：' + ('、'.join(there) or '（还没有）'))
    for note in notes:
        print('留意：' + note, flush=True)
    if problems:
        raise files.Invalid(problems)
    return batch, rows, files.plan(batch, rows, replace=getattr(args, 'replace', False), publish=not getattr(args, 'draft', False))


def tell(plan):
    for number in plan.added:
        print('新增 ' + number)
    for number, what in plan.updated:
        print(f'更新 {number}：' + '、'.join(what))
    if plan.unchanged:
        print(f'没有变化 {len(plan.unchanged)} 题')
    for number in plan.removed:
        print('撤下 ' + number)
    if plan.left:
        print(f'文件里没有、保留在资料库里的 {len(plan.left)} 题：' + '、'.join(files.key(number) for number in plan.left))


def check(args):
    batch, _, plan = read(args)
    print(f'{NAMES[batch.bank]} · {batch.course} · {batch.chapter}：{len(batch.questions)} 题、'
          f'{sum(len(q.figures) for q in batch.questions)} 张图，检查通过。存入后：')
    tell(plan)


def add(args):
    batch, _, plan = read(args)
    tell(plan)
    if not plan.changes:
        return None
    send = [('message', ('questions.json', json.dumps({'questions': plan.changes}, ensure_ascii=False).encode(), 'application/json'))]
    send += [('files', (path.name, path.read_bytes())) for path in plan.files.values()]
    print(f"已存进资料库（{ask('POST', '/api/homework/batch', files=send).json()['changed']} 题有改动）", flush=True)
    return wait(files.BANKS[batch.bank])


def compare(bank):
    """(here, online) as (hash, number of questions), from what readers of each place get."""
    here = ask('GET', f'/sharingnotes/{bank}/catalog.json').content
    try:
        online = httpx.get(f'{SITE}/{bank}/catalog.json', timeout=30, headers={'User-Agent': 'SonaLore-sharingnotes-publisher/1', 'Cache-Control': 'no-cache'})
        online.raise_for_status()
        online = online.content
    except httpx.HTTPError as exc:
        raise ValueError(f'读不到线上的题库：{exc}') from None
    return [(hashlib.sha256(text).hexdigest(), len(json.loads(text)['questions'])) for text in (here, online)]


def wait(bank, seconds=120):
    until = time.monotonic() + seconds
    while True:
        here, online = compare(bank)
        if here == online:
            print(f'线上与本地一致，{here[1]} 题')
            return 0
        state = ask('GET', '/api/homework/online').json()
        last = state['banks'].get(bank) or {}
        if not state['enabled']:
            raise ValueError('这台机器没有打开自动发布')
        if last.get('status') in {'held', 'rejected', 'error', 'unsupported'} or time.monotonic() > until:
            raise ValueError('已存进资料库，但还没有上线：' + (last.get('error') or '自动发布还在排队，过一会儿用 status 再看'))
        time.sleep(2)


def status(_args):
    same = True
    for kind, bank in files.BANKS.items():
        here, online = compare(bank)
        same &= here == online
        print(f'{NAMES[kind]}　本地 {here[1]} 题，线上 {online[1]} 题，' + ('逐字节一致' if here == online else '内容不同'))
        last = ask('GET', '/api/homework/online').json()['banks'].get(bank)
        if here != online and last and last.get('error'):
            print('　　　　　' + last['error'])
    print('笔记和课件用 .venv/bin/python scripts/publish_sharingnotes.py --compare 核对')
    return 0 if same else 1


def export(args):
    rows = [row for row in rows_of(args.bank, args.course) if row['chapter'] == args.chapter]
    if not rows:
        raise ValueError(f'{NAMES[args.bank]}里没有 {args.course} · {args.chapter}，用 list 查看名称')
    print('已写出 ' + str(files.export(args.bank, rows, args.output, lambda row, asset: ask(
        'GET', f"/api/homework/{row['id']}/files/{asset['file']}", params={'course': row['course']}).content)))


def preview(args):
    batch, rows, _ = read(args)
    pairs, bank = files.match([row for row in rows if row['chapter'] == batch.chapter], batch), files.BANKS[batch.bank]
    with tempfile.TemporaryDirectory(prefix='sonalore-preview-') as folder:
        (Path(folder) / 'figures').mkdir()
        shown = []
        for order, question in enumerate(batch.questions, 1):
            row = {'id': (pairs[question.number] or {}).get('id') or hashlib.md5(question.number.encode()).hexdigest(), 'course': batch.course,
                   'chapter': batch.chapter, 'number': question.number, 'position': order, 'statement': question.statement, 'solution': question.solution, 'attachments': []}
            for figure in question.figures:
                data = (batch.folder / figure.file).read_bytes()
                kind = files.image_type(data)
                name = f'figures/{hashlib.sha256(data).hexdigest()}.{kind}'
                (Path(folder) / name).write_bytes(data)
                row['attachments'].append({'name': figure.caption, 'type': files.TYPES[kind], 'path': name, 'role': figure.role})
            shown.append(row)
        (Path(folder) / 'catalog.json').write_text(json.dumps({'schemaVersion': 1, 'questions': shown}, ensure_ascii=False))
        command = ['node', str(ROOT / 'scripts/preview_questions.mjs'), folder, 'homework' if batch.bank == 'homework' else bank, batch.course, batch.chapter]
        try:
            return subprocess.run(command + ([str(Path(args.shots).resolve())] if args.shots else []), cwd=ROOT).returncode
        except KeyboardInterrupt:
            return 0


def history(args):
    """Every catalog that has been online is kept there."""
    config = PublishConfig.load()
    if not config.configured:
        raise ValueError('这台机器没有配置发布')
    transport, bank = config.transport(), files.BANKS[args.bank]
    if not args.version:
        for version in transport.request('GET', f'{BANKS_PATH}/{bank}/history')[1]['versions'][:args.limit]:
            print(f"{version['publishedAt']}　{version['questions']} 题　{version['name']}")
        return
    status, catalog = transport.request('GET', f'{BANKS_PATH}/{bank}/history/{args.version}')
    if status != 200:
        raise ValueError('没有这个版本')
    Path(args.output or args.version).write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')
    print('已写出 ' + str(args.output or args.version))


def main():
    parser = argparse.ArgumentParser(description='整理课后作业和往年试卷，说明见 docs/题目与试卷.md')
    commands = parser.add_subparsers(dest='command', required=True)

    def command(name, run, words):
        made = commands.add_parser(name, help=words)
        made.set_defaults(run=run)
        return made

    command('status', status, '本地与线上是否一致')
    command('list', show, '已有的课程、章节和题数').add_argument('course', nargs='?', default='')
    for name, run, words in (('check', check, '检查一份题目文件'), ('add', add, '存进资料库并等它上线'), ('preview', preview, '用阅读页面查看，不保存')):
        made = command(name, run, words)
        made.add_argument('file')
        if name == 'preview':
            made.add_argument('--shots', help='把每题的电脑、手机截图存到这个目录')
        else:
            made.add_argument('--replace', action='store_true', help='文件里没有的题，从这一章撤下')
            made.add_argument('--draft', action='store_true', help='只存在本地，先不发布')
    made = command('export', export, '把一章取出来改')
    for name, more in (('bank', {'choices': files.BANKS}), ('course', {}), ('chapter', {})):
        made.add_argument(name, **more)
    made.add_argument('-o', '--output', required=True)
    made = command('history', history, '线上以前的版本')
    made.add_argument('bank', choices=files.BANKS)
    made.add_argument('version', nargs='?', help='写出这个版本的内容')
    made.add_argument('-o', '--output')
    made.add_argument('--limit', type=int, default=20)
    args = parser.parse_args()
    return args.run(args) or 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except files.Invalid as error:
        print(f'有 {len(error.problems)} 处要改：\n  ' + '\n  '.join(error.problems), flush=True)
        sys.exit(1)
    except (ValueError, OSError, PublishError, subprocess.CalledProcessError) as error:
        print('没有完成：' + str(error), flush=True)
        sys.exit(1)
