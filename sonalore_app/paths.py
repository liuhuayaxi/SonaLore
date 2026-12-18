"""Where SonaLore keeps its private state.

Default: ``<project>/local-data`` (gitignored). Overrides:
- ``SONALORE_PRIVATE_DIR``: explicit private-state directory.
- ``SONALORE_DATA_DIR``: isolated data root (tests, previews) -> ``<root>/private``.
Older installs kept this state in ``~/.qwenasr``; it is moved here once.
"""
import json
import logging
import os
import plistlib
import re
import shutil
from pathlib import Path
from .database import migrate_all_json_to_sqlite
from .durable import atomic_bytes, atomic_json
from .platform_support import exclusive_lock
from .recovery_start import current_profile, profile_root

ROOT = Path(__file__).resolve().parent.parent
DATA_ROOT = Path(os.environ["SONALORE_DATA_DIR"]).expanduser() if os.getenv("SONALORE_DATA_DIR") else None
LEGACY_PRIVATE_ROOT = Path.home() / ".qwenasr"
DEFAULT_PRIVATE_ROOT = ROOT / "local-data"
if os.getenv("SONALORE_PRIVATE_DIR"):
    PRIVATE_ROOT = Path(os.environ["SONALORE_PRIVATE_DIR"]).expanduser()
elif DATA_ROOT:
    PRIVATE_ROOT = DATA_ROOT / "private"
else:
    PRIVATE_ROOT = DEFAULT_PRIVATE_ROOT

BASE_PRIVATE_ROOT = PRIVATE_ROOT.resolve()
ACTIVE_PROFILE = current_profile(BASE_PRIVATE_ROOT)
if ACTIVE_PROFILE:
    DATA_ROOT = profile_root(BASE_PRIVATE_ROOT, ACTIVE_PROFILE)
    PRIVATE_ROOT = DATA_ROOT / "private"

# Regenerated or stale entries that are not worth carrying over.
_LEGACY_JUNK = {"compute-leases", "diagnostics", "review-materials-cache", "agy-cli",
                "ideashell-chronological-repush.lock", ".DS_Store"}
_MIGRATION = '.legacy-private-migration.json'
_REWRITE_SKIP = {"backups", "note-backups", "runtimes", "mineru4", "local-git-backups",
                 "browser-profile", ".legacy-junk"}


def migrate_legacy_private_root(legacy: Path = LEGACY_PRIVATE_ROOT, target: Path = DEFAULT_PRIVATE_ROOT) -> list[str]:
    """Move private state and repair its paths, with an independent rewrite checkpoint."""
    legacy, target = legacy.absolute(), target.absolute()
    if legacy.resolve() == target.resolve() or not (legacy.is_dir() or target.is_dir()):
        return []
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive_lock(target / '.legacy-private-migration.lock'):
        return _migrate_locked(legacy, target)


def _migrate_locked(legacy: Path, target: Path) -> list[str]:
    journal = target / _MIGRATION
    location = {'legacy': str(legacy), 'target': str(target)}
    try:
        state = json.loads(journal.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        state = {}
    entries = sorted(legacy.iterdir()) if legacy.is_dir() else []
    moves = []
    for entry in entries:
        parent = target / '.legacy-junk' if entry.name in _LEGACY_JUNK else target
        destination = parent / entry.name
        if not os.path.lexists(destination):
            moves.append((entry, destination))
    moved = []
    if moves or state != {**location, 'phase': 'complete'}:
        if moves:
            atomic_json(journal, {**location, 'phase': 'moving'})
        for entry, destination in moves:
            destination.parent.mkdir(exist_ok=True, mode=0o700)
            shutil.move(str(entry), str(destination))
            if entry.name not in _LEGACY_JUNK:
                moved.append(entry.name)

        # Also repair installs interrupted before the journal existed, including
        # ones whose legacy directory was already removed.
        atomic_json(journal, {**location, 'phase': 'rewriting'})
        conflicts = {entry.name for entry in legacy.iterdir()} if legacy.is_dir() else set()
        rewritten = _rewrite_paths(target, str(legacy), str(target), conflicts)
        if rewritten and _verify_task_sources(legacy, target):
            atomic_json(journal, {**location, 'phase': 'complete'})
    try:
        legacy.rmdir()
    except OSError:
        pass
    return moved


def _rewrite_paths(root: Path, old: str, new: str, conflicts: set[str]) -> bool:
    """Rewrite saved absolute paths atomically, leaving conflicting sources where they are."""
    def relocate(value):
        if isinstance(value, dict):
            return {key: relocate(item) for key, item in value.items()}
        if isinstance(value, list):
            return [relocate(item) for item in value]
        if isinstance(value, str):
            if value == old:
                return new
            for separator in dict.fromkeys(('/', os.sep)):
                subpath = value.removeprefix(old + separator)
                if subpath != value and re.split(r'[\\/]', subpath, maxsplit=1)[0] not in conflicts:
                    return new + separator + subpath
        return value

    def walk_error(error):
        raise error

    ok = True
    for directory, folders, files in os.walk(root, onerror=walk_error):
        folders[:] = [name for name in folders if name not in _REWRITE_SKIP]
        for name in files:
            path = Path(directory) / name
            if name == _MIGRATION or path.is_symlink() or path.suffix not in {'.json', '.jsonl', '.plist'}:
                continue
            try:
                data = path.read_bytes()
                if old.encode() not in data and json.dumps(old)[1:-1].encode() not in data and not data.startswith(b'bplist'):
                    continue
                if path.suffix == '.json':
                    original = json.loads(data)
                elif path.suffix == '.jsonl':
                    original = [json.loads(line) for line in data.splitlines() if line.strip()]
                else:
                    original = plistlib.loads(data)
                updated = relocate(original)
                if original == updated:
                    continue
                if path.suffix == '.json':
                    atomic_json(path, updated)
                elif path.suffix == '.jsonl':
                    atomic_bytes(path, ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in updated).encode())
                else:
                    fmt = plistlib.FMT_BINARY if data.startswith(b'bplist') else plistlib.FMT_XML
                    atomic_bytes(path, plistlib.dumps(updated, fmt=fmt))
            except FileNotFoundError:
                continue
            except (OSError, ValueError, plistlib.InvalidFileException) as exc:
                logging.warning('旧版资料路径改写尚未完成：%s (%s)', path, type(exc).__name__)
                ok = False
    return ok


def _verify_task_sources(legacy: Path, target: Path) -> bool:
    """Check resumable upload/PDF inputs that live under either private root."""
    ok = True
    for relative in ('uploads/jobs.json', 'tasks/pdf-jobs.json'):
        try:
            try:
                jobs = json.loads((target / relative).read_text(encoding='utf-8'))
            except FileNotFoundError:
                continue
            for job in jobs:
                if job.get('status') == 'completed':
                    continue
                for item in job.get('files', [job]):
                    value = item.get('source_path')
                    if not value or item.get('status') == 'completed':
                        continue
                    path = Path(value)
                    if path.is_relative_to(legacy) or path.is_relative_to(target):
                        if not path.is_file():
                            raise FileNotFoundError(path)
                        with path.open('rb') as source:
                            source.read(1)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            logging.warning('旧版任务暂时无法验证：%s (%s)', relative, exc)
            ok = False
    return ok


if PRIVATE_ROOT == DEFAULT_PRIVATE_ROOT and not os.getenv("SONALORE_TESTING"):
    migrate_legacy_private_root()


def data_path(name, legacy):
    return DATA_ROOT / name if DATA_ROOT else Path(legacy)
