"""Directory discovery and live notifications for the shared course library."""
import asyncio
import copy
import json
import shutil
import time
import uuid
from contextlib import nullcontext
from pathlib import Path

from .durable import atomic_bytes, atomic_json
from .library_layout import (AI_FILES, AI_NOTES, COURSE_ID, COURSE_PROFILE, HOMEWORK, INDEX,
                             NOTE_LIBRARY_MARKER, RECORDINGS, metadata_names, metadata_path, shared)
from .storage import default_course_profile, safe_component, local_now


def discover_courses(settings):
    if not shared(settings) or not settings.storage_root.is_dir():
        return False
    names = []
    changed = False
    for folder in sorted(settings.storage_root.iterdir()):
        if not folder.is_dir() or folder.is_symlink() or folder.name.startswith('.'):
            continue
        # The generated-note catalog lives under the same Desktop materials
        # root but is not a course and must never become a course category.
        if metadata_path(folder, NOTE_LIBRARY_MARKER).is_file():
            continue
        name = folder.name
        if safe_component(name, '') != name:
            continue
        names.append(name)
        marker = metadata_path(folder, COURSE_PROFILE)
        try:
            profile = json.loads(marker.read_text())
        except (OSError, ValueError):
            profile = {"category": name, **settings.category_profiles.get(name, default_course_profile(name))}
        old = profile.get('category')
        if old != name and old in settings.category_profiles and not (settings.storage_root / old).exists():
            settings.category_profiles[name] = settings.category_profiles.pop(old)
            changed = True
        settings.category_profiles.setdefault(name, {key: value for key, value in profile.items() if key != 'category'})
        if old != name or not marker.exists():
            atomic_json(marker, {**profile, 'category': name})
        (folder / RECORDINGS).mkdir(exist_ok=True)
    if '未分类' not in names:
        settings.add_category('未分类')
        names.append('未分类')
    names.sort(key=lambda name: (name != '未分类', name.casefold()))
    if names != settings.categories:
        settings.categories = names
        changed = True
    if changed:
        settings.save()
    return changed


class LibraryWatch:
    def __init__(self, settings, recordings):
        self.settings, self.recordings = settings, recordings
        self.listeners = set()
        self.task = None
        self.stop = asyncio.Event()
        self.revision = time.time_ns()
        self.draining = False
        self.on_change = None

    def publish(self, paths=None):
        from .background_wakeup import library_changes
        library_changes.notify(paths)
        self.revision = time.time_ns()
        for queue in tuple(self.listeners):
            if queue.empty():
                queue.put_nowait(self.revision)

    async def start(self):
        if shared(self.settings):
            discover_courses(self.settings)
            self.recordings.refresh()
            self.task = asyncio.create_task(self.run())

    async def close(self):
        self.stop.set()
        if self.task:
            await self.task

    async def run(self):
        from watchfiles import awatch
        watched_metadata = metadata_names(INDEX, COURSE_PROFILE)
        while not self.stop.is_set():
            root = self.settings.storage_root
            try:
                async for changes in awatch(root, debounce=500, step=500, stop_event=self.stop,
                                            yield_on_timeout=True, rust_timeout=30000, watch_filter=None):
                    if root != self.settings.storage_root:
                        break
                    relevant = [path for _, path in changes if not any(
                        part.startswith('.') and part not in watched_metadata
                        for part in Path(path).relative_to(root).parts
                    ) and not path.endswith(('.tmp', '.part'))]
                    if relevant:
                        discover_courses(self.settings)
                        self.recordings.refresh()
                        self.publish(relevant)
                        if self.on_change:
                            self.on_change()
            except (OSError, ValueError) as exc:
                print(f'资料文件夹监听暂未完成：{exc}', flush=True)
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=1)
                except asyncio.TimeoutError:
                    self.publish()

    async def events(self, request):
        queue = asyncio.Queue(maxsize=1)
        self.listeners.add(queue)
        try:
            yield f'data: {self.revision}\n\n'
            while not self.draining and not await request.is_disconnected():
                try:
                    revision = await asyncio.wait_for(queue.get(), timeout=15)
                    if self.draining:
                        break
                    yield f'data: {revision}\n\n'
                except asyncio.TimeoutError:
                    yield ': keepalive\n\n'
        finally:
            self.listeners.discard(queue)


def change_shared_category(settings, recordings, category, name=None):
    if category == '未分类' or category not in settings.categories:
        raise ValueError('请选择一个可以修改的课程分类')
    target_name = '未分类' if name is None else str(name).strip()
    if safe_component(target_name, '') != target_name or not target_name or '\\' in target_name:
        raise ValueError('请输入有效的分类名称')
    source = settings.storage_root / category
    target = settings.storage_root / target_name
    if source.is_symlink() or target.is_symlink():
        raise ValueError('不能修改符号链接课程目录')
    if target_name == category:
        return {'category': category, 'deleted': False}
    if name is not None and (target.exists() or target_name in settings.categories):
        raise ValueError('已有同名分类，请使用其他名称')
    from .knowledge.store import KnowledgeStore

    db_path = settings.storage_root / '.knowledge.db'
    knowledge = KnowledgeStore(db_path) if db_path.is_file() else None

    def course_id(folder):
        path = metadata_path(folder, COURSE_ID)
        if path.is_symlink():
            raise ValueError('课程编号文件不能是符号链接')
        if path.exists():
            value = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(value, dict) or not isinstance(value.get('course_id'), str) or not value['course_id']:
                raise ValueError('课程编号文件损坏，请先核对课程目录')
            return value['course_id']
        saved = knowledge.get_course(folder.name) if knowledge else None
        return saved['course_id'] if saved else None

    # A merge retains the destination identity. Internal sidecars are metadata,
    # not user originals competing for a filename in the destination folder.
    source_id = course_id(source)
    target_id = (course_id(target) if name is None else None) or source_id or 'c_' + uuid.uuid4().hex[:12]
    previous_categories = list(settings.categories)
    previous_profiles = copy.deepcopy(settings.category_profiles)
    moves = []
    incoming, existing = {}, {}
    if name is None:
        # Merge direct originals, AI outputs, recording directories and stable
        # indexes. Reject collisions before any move; never overwrite a file.
        sidecars = metadata_names(COURSE_PROFILE, COURSE_ID, INDEX)
        homework_names = metadata_names(HOMEWORK)
        for child in source.iterdir():
            if child.name in sidecars:
                continue
            destination = metadata_path(target, HOMEWORK) if child.name in homework_names else target / child.name
            if child.name in {AI_FILES, AI_NOTES, RECORDINGS, *homework_names} and destination.is_dir():
                moves.extend((item, destination / item.name) for item in child.iterdir())
            else:
                moves.append((child, destination))
        if any(destination.exists() or destination.is_symlink() for _, destination in moves):
            raise ValueError('“未分类”中已有同名内容，请先改名后再删除分类')
        def index(folder):
            path = metadata_path(folder, INDEX) / 'index.json'
            return json.loads(path.read_text()) if path.exists() else {}
        incoming, existing = index(source), index(target)
        if incoming.keys() & existing.keys():
            raise ValueError('目标分类已有相同文件编号，请先核对重复资料')
    snapshots = {}
    completed = []
    created = []

    def snapshot(path):
        if path.is_symlink():
            raise ValueError('课程元数据不能是符号链接')
        snapshots[path] = path.read_bytes() if path.exists() else None

    def mkdir(path):
        missing = []
        while not path.exists():
            missing.append(path)
            path = path.parent
        for folder in reversed(missing):
            folder.mkdir()
            created.append(folder)

    def move(old, new):
        try:
            shutil.move(str(old), str(new))
        except BaseException:
            if new.exists() and not old.exists():
                completed.append((old, new))
            raise
        completed.append((old, new))

    for filename in (COURSE_PROFILE, COURSE_ID):
        snapshot(metadata_path(source if name is not None else target, filename))
    target_index = metadata_path(target, INDEX) / 'index.json'
    if name is None:
        snapshot(target_index)
    transaction = knowledge.category_transaction(category, target_name, target_id, source, target) if knowledge else nullcontext()
    try:
        with transaction:
            if name is not None:
                move(source, target)
                profile = settings.category_profiles.get(category, default_course_profile(category))
                atomic_json(metadata_path(target, COURSE_PROFILE), {**profile, 'category': target_name})
                settings.categories = [target_name if value == category else value for value in settings.categories]
                settings.category_profiles[target_name] = settings.category_profiles.pop(category, profile)
            else:
                mkdir(target)
                for old, new in moves:
                    mkdir(new.parent)
                    move(old, new)
                mkdir(target_index.parent)
                atomic_json(target_index, {**existing, **incoming})
                settings.categories.remove(category)
                settings.category_profiles.pop(category, None)
            atomic_json(metadata_path(target, COURSE_ID), {'course_id': target_id, 'category': target_name})
            settings.save()
            if name is None:
                # Archiving the removed identity is part of the transaction;
                # failure must restore its user files and both catalogs too.
                from .storage import TRASH_ROOT
                backup = TRASH_ROOT / ('分类-' + category + '-' + str(time.time_ns()))
                mkdir(backup.parent)
                move(source, backup)
    except BaseException as exc:
        errors = []
        for old, new in reversed(completed):
            try:
                shutil.move(str(new), str(old))
            except OSError as rollback_error:
                errors.append(str(rollback_error))
        for path, saved in snapshots.items():
            try:
                if saved is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_bytes(path, saved)
            except OSError as rollback_error:
                errors.append(str(rollback_error))
        settings.categories, settings.category_profiles = previous_categories, previous_profiles
        try:
            settings.save()
        except OSError as rollback_error:
            errors.append(str(rollback_error))
        for folder in reversed(created):
            try:
                folder.rmdir()
            except OSError:
                pass
        if errors:
            raise RuntimeError('分类更新未完成，部分文件需要恢复，请保留原目录和回收站：' + '; '.join(errors)) from exc
        raise
    discover_courses(settings)
    recordings.refresh()
    return {'category': target_name, 'deleted': name is None}
