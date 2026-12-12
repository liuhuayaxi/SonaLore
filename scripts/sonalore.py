#!/usr/bin/env python3
"""SonaLore 命令行助手（仅标准库）：让 Claude/终端代替浏览器点击。

写操作默认只演示（dry-run），加 --yes 才真正执行。服务地址可用 SONALORE_URL 覆盖。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sonalore_app.environment import adopt_legacy_environment
from sonalore_app.library_layout import RECORDINGS, default_library_root

adopt_legacy_environment()
BASE = os.environ.get('SONALORE_URL', f"http://127.0.0.1:{os.getenv('SONALORE_PORT', '8765')}").rstrip('/')
LIVE_ROOT = Path(os.environ.get('SONALORE_ROOT') or Path(__file__).resolve().parents[1])
ACTIVE = {'running', 'queued', 'waiting_retry', 'stopping'}
FOLLOW_TYPES = {'summary', 'refinement', 'upload', 'course_queue'}
DEFAULT_SERVER = 'https://mcp.ideashell.cn/mcp'
SLEEP = time.sleep  # 测试时替换


class ApiError(Exception):
    def __init__(self, code, detail=''):
        super().__init__(f'HTTP {code} {detail}'.strip())
        self.code, self.detail = code, detail


def client_header(path):
    if path.startswith('/api/tasks'):
        return 'task-center'
    if path.startswith('/course/'):
        return 'smartclass'
    return ''


def http(method, path, body=None, timeout=60, raw=None, content_type='application/json'):
    headers = {'Origin': BASE}
    client = client_header(path)
    if client:
        headers['X-SonaLore-Client'] = client
    data = raw
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
    if data is not None:
        headers['Content-Type'] = content_type
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as exc:
        raise ApiError(exc.code, exc.read()[:300].decode('utf-8', 'replace')) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ApiError(0, f'无法连接 {BASE}：{exc}') from exc
    return json.loads(text) if text.strip() else {}


def say(*parts):
    print(*parts, flush=True)


def data_root():
    return Path(os.environ.get('SONALORE_PRIVATE_DIR') or (LIVE_ROOT / 'local-data')).expanduser()


def library_records(limit=100):
    out, offset = [], 0
    while True:
        page = http('GET', f'/api/library?limit={limit}&offset={offset}&include_settings=false')
        out += page.get('records', [])
        offset = page.get('next_offset')
        if offset is None:
            return out


# ---------------------------------------------------------------- status
def summarize_tasks(snapshot):
    tasks = snapshot.get('tasks', [])
    by = Counter((t.get('type'), t.get('status')) for t in tasks)
    running = [t for t in tasks if t.get('status') in ACTIVE]
    return by, running


def queue_states(path=None):
    path = path or data_root() / 'ideashell-auto-push.json'
    try:
        items = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return Counter(i.get('status', '?') for i in items if isinstance(i, dict)), [i for i in items if i.get('status') in {'failed', 'error'}]


def cmd_status(args):
    health = http('GET', '/api/health')
    say(f"服务: {health.get('service')} pid={health.get('pid')} 状态={health.get('status')} "
        f"待命模式={(health.get('standby') or {}).get('mode')} {health.get('detail', '')}")
    by, running = summarize_tasks(http('GET', '/api/tasks'))
    say('任务统计:')
    for (kind, status), n in sorted(by.items(), key=lambda x: (str(x[0][0]), str(x[0][1]))):
        say(f'  {kind:<16}{status:<12}{n}')
    say(f'运行中/排队任务: {len(running)}')
    for t in running:
        say(f"  [{t.get('status')}] {t.get('type')} {t.get('title', '')[:40]} {t.get('progress', '')}% {t.get('stage', '')[:40]}")
    queue = queue_states()
    say('自动推送队列:', dict(queue[0]) if queue else '（读取不到队列文件）')
    records = library_records()
    local = [r for r in records if (r.get('ideashell_sync') or {}).get('status') == 'local_changes']
    failed = [r for r in records if (r.get('summary_job') or {}).get('status') in {'failed', 'error'}
              or (r.get('ideashell_sync') or {}).get('status') in {'failed', 'error'}]
    say(f'本地有改动未推送(local_changes): {len(local)}')
    for r in local[:20]:
        say(f"  {r['id']} {r.get('category')} {r.get('title', '')[:30]}")
    say(f'失败笔记: {len(failed)}')
    for r in failed[:20]:
        say(f"  {r['id']} {r.get('title', '')[:30]} {(r.get('summary_job') or {}).get('error', '')[:60]}")


# ---------------------------------------------------------------- pending / import
def fetch_pending(days):
    try:
        return http('GET', f'/course/api/pending?days={days}')
    except ApiError as exc:
        if exc.code in {404, 405}:
            raise SystemExit('服务端还没有 /course/api/pending 接口（需要合并"待导入课次"功能后才能使用）。')
        raise


def fmt_item(i):
    return (f"{i.get('date')} {str(i.get('start', ''))[-8:-3] or i.get('start')}-{str(i.get('stop', ''))[-8:-3] or i.get('stop')} "
            f"{i.get('course_name')} {i.get('teacher', '')} {i.get('title', '')} ({i.get('periods', '')}节)")


def cmd_pending(args):
    data = fetch_pending(args.days)
    items, hidden = data.get('items', []), data.get('hidden', [])
    say(f'待导入 {len(items)} 节（最近 {args.days} 天）:')
    for i in items:
        say('  ' + fmt_item(i))
    if hidden:
        say(f'已按规则隐藏 {len(hidden)} 节:')
        for i in hidden:
            say(f"  {fmt_item(i)}  [{i.get('hidden_reason', '')}]")


def cmd_import(args):
    items = fetch_pending(args.days).get('items', [])
    if not items:
        return say('没有待导入的课次。')
    say(f'将导入 {len(items)} 节:')
    for i in items:
        say('  ' + fmt_item(i))
    if not args.yes:
        return say('（dry-run）加 --yes 才会真正导入。')
    ids = [i['group_id'] for i in items]
    for k in range(0, len(ids), 30):
        say('导入请求:', http('POST', '/course/api/import', {'ids': ids[k:k + 30]}))


# ---------------------------------------------------------------- follow
def active_work(snapshot):
    return [t for t in snapshot.get('tasks', []) if t.get('status') in ACTIVE and t.get('type') in FOLLOW_TYPES]


def cmd_follow(args):
    deadline = time.time() + args.timeout
    last = None
    while True:
        work = active_work(http('GET', '/api/tasks'))
        line = ' | '.join(f"{t.get('type')}:{(t.get('title') or '')[:16]} {t.get('progress', '')}%" for t in work)
        if not work:
            return say('所有摘要/精修/导入任务已结束。')
        if line != last:
            say(f'进行中 {len(work)}: {line}')
            last = line
        if time.time() >= deadline:
            say('等待超时，任务仍在进行。')
            return 2
        SLEEP(args.interval)


# ---------------------------------------------------------------- resume
def resumable(snapshot):
    out = []
    for t in snapshot.get('tasks', []):
        if t.get('status') in {'failed', 'interrupted'} and not t.get('recovered') and not t.get('is_context'):
            action = 'retry' if 'retry' in t.get('actions', []) else 'continue' if 'continue' in t.get('actions', []) else ''
            if action:
                out.append((t, action))
    return out


def cmd_resume(args):
    todo = resumable(http('GET', '/api/tasks'))
    if not todo:
        return say('没有中断/失败的任务。')
    for t, action in todo:
        say(f"  {action:<9}{t.get('type')} {t.get('title', '')[:40]} {t.get('error', '')[:50]}")
    if not args.yes:
        return say('（dry-run）加 --yes 才会继续这些任务。')
    for action in ('continue', 'retry'):
        items = [{'id': t['id']} for t, a in todo if a == action]
        for k in range(0, len(items), 200):
            r = http('POST', '/api/tasks/bulk-action', {'action': action, 'items': items[k:k + 200]})
            say(f"{action}: 接受 {r.get('accepted')}/{r.get('requested')}")
            for res in r.get('results', []):
                if not res.get('ok'):
                    say('  失败', res.get('id'), res.get('error'))


# ---------------------------------------------------------------- push
def load_session(rid):
    try:
        return http('GET', f'/api/recordings/{rid}')['session']
    except ApiError:
        settings_path = LIVE_ROOT / Path(os.getenv('SONALORE_SETTINGS_PATH', 'app-settings.json')).expanduser()
        try:
            settings = json.loads(settings_path.read_text())
        except (OSError, ValueError):
            settings = {}
        saved_root = settings.get('storage_root') if isinstance(settings, dict) else None
        library = LIVE_ROOT / Path(os.getenv('SONALORE_STORAGE_ROOT') or saved_root or default_library_root(LIVE_ROOT)).expanduser()
        for p in library.glob(f'*/{RECORDINGS}/*/session.json'):
            try:
                d = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and d.get('id') == rid:
                return d
        raise


def op_status(sync):
    return (sync.get('create_operation') or {}).get('status')


def push_one(rid, backoff=60, sleep=None):
    sleep = sleep or SLEEP
    sess = load_session(rid)
    sync = sess.get('ideashell_sync') or {}
    title = (sess.get('title') or '')[:24]
    if sync.get('status') == 'synced':
        return rid, 'already-synced', title
    if op_status(sync) in {'sending', 'unknown'}:
        return rid, f'skip(create_operation={op_status(sync)})', title
    payload = {'content_mode': sync.get('content_mode') or 'combined', 'include_audio': False,
               'server_url': sync.get('server_url') or DEFAULT_SERVER}
    result = '?'
    for attempt in range(4):
        try:
            pv = http('POST', f'/api/recordings/{rid}/ideashell/preview', payload, timeout=300)
            res = http('POST', f'/api/recordings/{rid}/ideashell/push',
                       {**payload, 'preview_digest': pv['digest'], 'assets_digest': pv['assets_digest'], 'audio_sha256s': []}, timeout=300)
            return rid, ('OK' if res.get('synced') else 'not-synced:' + json.dumps(res, ensure_ascii=False)[:160]), title
        except ApiError as exc:
            result = str(exc)
            say(f'  {rid} 第 {attempt + 1} 次失败: {result[:120]}')
            # 成功回执之后不回读；若创建操作状态不明，绝不重推。
            try:
                if op_status(load_session(rid).get('ideashell_sync') or {}) in {'sending', 'unknown'}:
                    return rid, 'stop(create_operation unknown): ' + result[:100], title
            except ApiError:
                pass
            if exc.code not in {0, 429, 502, 503, 504} and attempt >= 1:
                break
            sleep(backoff * (attempt + 1))
    return rid, 'FAILED: ' + result[:120], title


def cmd_push(args):
    if args.ids:
        ids = args.ids
    elif args.local_changes:
        ids = [r['id'] for r in library_records() if (r.get('ideashell_sync') or {}).get('status') == 'local_changes']
    else:
        raise SystemExit('请指定 --local-changes 或 --ids ID …')
    if not ids:
        return say('没有需要推送的笔记。')
    say(f'待推送 {len(ids)} 条:')
    for rid in ids:
        say('  ' + rid)
    if not args.yes:
        return say('（dry-run）加 --yes 才会逐条 预览→推送。')
    for n, rid in enumerate(ids):
        say('结果:', *push_one(rid, args.backoff))
        if n < len(ids) - 1:
            SLEEP(args.gap)


# ---------------------------------------------------------------- doctor
def server_log_errors(path, limit=15):
    try:
        lines = Path(path).read_text(errors='replace').splitlines()
    except OSError:
        return None
    start = max((i for i, l in enumerate(lines) if 'Started server process' in l), default=0)
    groups = Counter()
    for line in lines[start:]:
        if re.search(r'\b(ERROR|Traceback|CRITICAL)\b|Error:|Exception', line) and not line.startswith(' '):
            groups[re.sub(r'\d{4}-\d\d-\d\d[ T][\d:.,]+|\b\d{3,}\b|0x[0-9a-f]+', '#', line.strip())[:140]] += 1
    return groups.most_common(limit)


def cmd_doctor(args):
    problems = 0
    log = server_log_errors(Path(args.log) if args.log else LIVE_ROOT / 'server.log')
    if log is None:
        say('server.log: 读取不到')
    else:
        say(f'server.log 自上次启动以来的错误: {sum(n for _, n in log)} 条，{len(log)} 类')
        for msg, n in log:
            say(f'  x{n} {msg}')
        problems += bool(log)
    queue = queue_states()
    if queue:
        bad = queue[1]
        say(f'自动推送失败: {len(bad)}')
        for i in bad[:10]:
            say(f"  {i.get('recording_id')} 尝试{i.get('attempts')}次 {str(i.get('error'))[:80]}")
        problems += bool(bad)
    snap = http('GET', '/api/tasks')
    stuck = resumable(snap)
    say(f'失败/中断任务: {len(stuck)}')
    for t, _ in stuck[:15]:
        say(f"  {t.get('type')} {t.get('title', '')[:30]} {t.get('error', '')[:60]}")
    problems += bool(stuck)
    say('诊断完成：' + ('发现问题，见上' if problems else '一切正常'))
    return 1 if problems else 0


# ---------------------------------------------------------------- add-audio
def build_course_time(date, start, end=None, tz='+08:00'):
    s = datetime.fromisoformat(f'{date}T{start}')
    if end:
        e = datetime.fromisoformat(f'{date}T{end}')
    else:
        e = s + timedelta(minutes=95)
    if e <= s:
        raise SystemExit('结束时间必须晚于开始时间')
    return {'start': s.isoformat(timespec='seconds') + tz, 'end': e.isoformat(timespec='seconds') + tz}


def multipart(fields, filename, blob):
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    mime = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode()
                 + blob + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


def cmd_add_audio(args):
    path = Path(args.path).expanduser()
    if not path.is_file():
        raise SystemExit(f'找不到音频文件: {path}')
    course_time = build_course_time(args.date, args.start, args.end)
    title = args.title or f'{args.course} {args.date}'
    config = {'manual_course': True, 'course_time': course_time, 'category': args.course, 'title': title}
    say(f'补录: {path.name} → 课程「{args.course}」 {course_time["start"]} ~ {course_time["end"]}')
    if not args.yes:
        return say('（dry-run）加 --yes 才会上传；服务端会校验课程存在且拒绝覆盖已有课次。')
    body, ctype = multipart({'config_json': json.dumps(config, ensure_ascii=False)}, path.name, path.read_bytes())
    try:
        job = http('POST', '/api/upload-jobs?background=true', raw=body, content_type=ctype, timeout=600)
    except ApiError as exc:
        raise SystemExit(f'补录被拒绝: {exc}')
    say('已创建上传任务:', job.get('id'), '（用 follow 查看进度）')


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status').set_defaults(fn=cmd_status)
    for name, fn in (('pending', cmd_pending), ('import', cmd_import)):
        s = sub.add_parser(name)
        s.add_argument('--days', type=int, default=3)
        if name == 'import':
            s.add_argument('--yes', action='store_true')
        s.set_defaults(fn=fn)
    s = sub.add_parser('follow')
    s.add_argument('--timeout', type=int, default=3600)
    s.add_argument('--interval', type=int, default=15)
    s.set_defaults(fn=cmd_follow)
    s = sub.add_parser('resume')
    s.add_argument('--yes', action='store_true')
    s.set_defaults(fn=cmd_resume)
    s = sub.add_parser('push')
    s.add_argument('--local-changes', action='store_true')
    s.add_argument('--ids', nargs='+')
    s.add_argument('--yes', action='store_true')
    s.add_argument('--backoff', type=int, default=60)
    s.add_argument('--gap', type=int, default=20)
    s.set_defaults(fn=cmd_push)
    s = sub.add_parser('doctor')
    s.add_argument('--log')
    s.set_defaults(fn=cmd_doctor)
    s = sub.add_parser('add-audio')
    s.add_argument('path')
    s.add_argument('--course', required=True)
    s.add_argument('--date', required=True, help='YYYY-MM-DD')
    s.add_argument('--start', required=True, help='HH:MM')
    s.add_argument('--end', help='HH:MM，默认开始后 95 分钟')
    s.add_argument('--title')
    s.add_argument('--yes', action='store_true')
    s.set_defaults(fn=cmd_add_audio)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return args.fn(args) or 0
    except ApiError as exc:
        print(f'请求失败: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
