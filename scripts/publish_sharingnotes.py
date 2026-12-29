#!/usr/bin/env python3
"""Publish changed notes to Sharing Notes through the v1 publish API.

Only notes whose published content changed since the last accepted upsert are
sent; unchanged notes cost no request. Homework and exam papers are brought up
to date as well. The running app does this on its own
after every save when the publisher is configured; this command is for a
manual catch-up, a dry run, or testing against the in-process mock API.

  .venv/bin/python scripts/publish_sharingnotes.py --dry-run
  .venv/bin/python scripts/publish_sharingnotes.py --mock /tmp/sharingnotes-mock --courses 信号与系统
  .venv/bin/python scripts/publish_sharingnotes.py --serve-mock /tmp/sharingnotes-mock --port 8799
  .venv/bin/python scripts/publish_sharingnotes.py --session <recording-id>
  .venv/bin/python scripts/publish_sharingnotes.py --materials
  .venv/bin/python scripts/publish_sharingnotes.py --compare
  .venv/bin/python scripts/publish_sharingnotes.py --remove-material <material-id>
  .venv/bin/python scripts/publish_sharingnotes.py --delete <note-id> --expected-version <version>

Configure ``SHARINGNOTES_PUBLISH_URL`` / ``SHARINGNOTES_PUBLISH_TOKEN`` /
``SHARINGNOTES_PUBLISH_COURSES`` or ``<private data>/sharingnotes-publish/config.json``.
``"materials": "all"`` there also publishes courseware that no note uses.
On macOS, the official site can reuse the shared Keychain token.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sonalore_app.sharingnotes_export import export_note  # noqa: E402
from sonalore_app.sharingnotes_publish import (  # noqa: E402
    PublishConfig, PublishState, Publisher, build_upsert, course_selected, published_courses, state_path, store_loader)

SKIPPED_STATUSES = {'unchanged', 'skipped_course', 'skipped_unpublishable', 'skipped_deleted'}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--session', action='append', default=[], help='只发布指定录音（可重复）')
    parser.add_argument('--courses', help='逗号分隔的课程，* 为所有课程；覆盖配置')
    parser.add_argument('--force', action='store_true', help='内容未变也重新提交')
    parser.add_argument('--materials', action='store_true', help='只补发没有笔记用到的课件（仅限已有笔记上线的课程）')
    parser.add_argument('--dry-run', action='store_true', help='只在本机生成消息并统计，不发请求')
    parser.add_argument('--compare', action='store_true', help='逐项核对本地与线上的笔记、课件、作业和试卷，不改任何东西')
    parser.add_argument('--remove-material', metavar='ID', action='append', help='从线上撤下没有笔记用到的课件（可重复；编号见 --compare）')
    parser.add_argument('--mock', metavar='DIR', help='发到保存在 DIR 的本机模拟接口')
    parser.add_argument('--serve-mock', metavar='DIR', help='在 127.0.0.1:--port 运行保存在 DIR 的模拟接口')
    parser.add_argument('--port', type=int, default=8799)
    parser.add_argument('--state', metavar='FILE', help='发布状态文件（默认在私有数据目录）')
    parser.add_argument('--delete', metavar='NOTE_ID')
    parser.add_argument('--expected-version')
    parser.add_argument('--request-id', help='重试同一次删除时使用原 ID（32 位小写十六进制；默认生成新 ID）')
    args = parser.parse_args()
    if args.serve_mock:
        from sonalore_app.sharingnotes_mock_api import serve
        print(f'模拟发布接口：http://127.0.0.1:{args.port}（令牌 mock-token）', flush=True)
        return serve(args.serve_mock, args.port)

    config = PublishConfig.load()
    courses = [c.strip() for c in args.courses.split(',') if c.strip()] if args.courses is not None else config.courses
    from sonalore_app.storage import recording_store
    ids = args.session or [record.id for record in recording_store.iter_records()]

    if args.dry_run:
        counts, sizes = Counter(), 0
        for ident in ids:
            session = store_loader(recording_store, ident)()
            if not session or not course_selected(courses, session.get('category')):
                counts['skipped'] += 1
                continue
            try:
                exported = export_note(session)
            except ValueError as exc:
                counts['invalid'] += 1
                print(f'{ident}: {exc}', file=sys.stderr)
                continue
            if exported:
                counts['notes'] += 1
                sizes += len(json.dumps(build_upsert(exported), ensure_ascii=False).encode())
        print(json.dumps({**counts, 'messageBytes': sizes}, ensure_ascii=False))
        return

    if args.mock:
        from sonalore_app.sharingnotes_mock_api import MockPublishAPI
        transport = MockPublishAPI(args.mock)
        state = PublishState(args.state or Path(args.mock) / 'publisher-state.json')
    else:
        if not (config.url and config.token):
            raise SystemExit('没有配置发布接口：设置 SHARINGNOTES_PUBLISH_URL 和 SHARINGNOTES_PUBLISH_TOKEN')
        transport = config.transport()
        state = PublishState(args.state or state_path(config.url))
    from sonalore_app.course_files import CourseFiles
    from sonalore_app.sharingnotes_courseware import CoursewareSource
    from sonalore_app.storage import app_settings
    publisher = Publisher(transport, courses, state, courseware=CoursewareSource(CourseFiles(app_settings)))
    close_transport = getattr(transport, 'close', None)
    try:
        if args.remove_material:
            results = [{'id': ident, **publisher.remove_material(ident)} for ident in args.remove_material]
            print('\n'.join(json.dumps(item, ensure_ascii=False) for item in results))
            return int(any(item['status'] not in {'removed', 'absent'} for item in results))
        if args.compare:
            from sonalore_app.sharingnotes_compare import compare
            found = compare(transport, app_settings, filter(None, (store_loader(recording_store, ident)() for ident in ids)), set(courses),
                            publisher.courseware, {ident for ident, note in state.notes.items() if note.get('deleted')},
                            published_courses(recording_store, state) if config.all_materials else ())
            for name, part in found.items():
                print(f"{name}　{part['count']}，" + (f"图片 {part['images']}，" if 'images' in part else '')
                      + (f"有 {len(part['differences'])} 处不同：" if part['differences'] else '本地与线上一致'))
                for line in part['differences'][:40]:
                    print('　　' + line)
            return int(any(part['differences'] for part in found.values()))
        if args.delete:
            if not args.expected_version:
                raise SystemExit('删除需要 --expected-version（当前线上版本）')
            request_id = uuid4().hex if args.request_id is None else args.request_id
            result = publisher.delete_note(args.delete, args.expected_version, request_id=request_id)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result.get('status') == 'deleted' else 1
        if not courses:
            raise SystemExit('没有要发布的课程：设置 SHARINGNOTES_PUBLISH_COURSES 或 --courses')
        results = [] if args.materials else publisher.sync(
            [(ident, store_loader(recording_store, ident)) for ident in ids], force=args.force,
            loader=lambda ident: store_loader(recording_store, ident))
        if args.materials or (config.all_materials and not args.session):
            results += publisher.publish_materials(published_courses(recording_store, state))
        if not args.session and not args.materials:
            from sonalore_app.sharingnotes_questions import publish_questions
            results += publish_questions(publisher, app_settings)
        for item in results:
            if item['status'] not in SKIPPED_STATUSES:
                print(json.dumps(item, ensure_ascii=False))
        print(json.dumps(dict(Counter(item['status'] for item in results)), ensure_ascii=False))
        return int(any(item['status'] not in SKIPPED_STATUSES | {'accepted'} for item in results))
    finally:
        if callable(close_transport):
            close_transport()


if __name__ == '__main__':
    sys.exit(main())
