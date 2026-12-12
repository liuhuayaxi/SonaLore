"""Human-readable layout shared by Finder and the local workbench."""
from datetime import datetime
from pathlib import Path
import json
import os
import re

from . import database as _database  # noqa: F401

RECORDINGS = "上课录音"
AI_FILES = "AI友好型"
AI_NOTES = "AI生成笔记"
HOMEWORK = ".sonalore-homework"
INDEX = ".sonalore-files"
NOTE_LIBRARY_MARKER = ".sonalore-note-library.json"
COURSE_PROFILE = ".sonalore-course.json"
COURSE_ID = ".sonalore-course-id.json"
MATERIALS_MARKER = ".sonalore-materials.json"
SHARED_LAYOUT = "shared-courses-v1"


def metadata_names(*names):
    return {*names, *(name.replace('.sonalore-', '.qwenasr-', 1) for name in names)}


def metadata_path(folder, name):
    """Use the existing sidecar in an older library; brand new files use SonaLore."""
    path = Path(folder) / name
    legacy = path.with_name(name.replace('.sonalore-', '.qwenasr-', 1))
    if path.exists() or path.is_symlink() or not (legacy.exists() or legacy.is_symlink()):
        return path
    return legacy


def program_library_root(program: Path | None = None) -> Path | None:
    """Keep course files beside, never inside, the private SQLite directory."""
    program = (program or Path(__file__).resolve().parents[1]).resolve()
    if any(part.casefold().endswith(".app") for part in program.parts):
        return None
    library = program / "library"
    if library.is_symlink() or (library.exists() and not library.is_dir()):
        return None
    if not os.access(library if library.exists() else program, os.W_OK):
        return None
    return library


def default_library_root(program: Path | None = None) -> Path:
    """Use an isolated data root or preserve a pre-existing Documents library."""
    if os.getenv("SONALORE_DATA_DIR"):
        return Path(os.environ["SONALORE_DATA_DIR"]).expanduser() / "library"
    local = program_library_root(program)
    if local and (local / ".sonalore-portable.zip").is_file():
        return local
    documents = Path.home() / "Documents"
    current = documents / "SonaLore资料库"
    legacy = documents / "QwenASR资料库"
    for existing in (current, legacy):
        if existing.is_dir():
            return existing
    return local or current


def manifest_time(directory):
    try:
        manifest = json.loads((Path(directory) / '课程来源.json').read_text())
    except (OSError, ValueError):
        return None
    values = sorted(item['start'] for item in manifest.get('sources', [])
                    if isinstance(item, dict) and isinstance(item.get('start'), str))
    if values:
        return values[0]
    match = re.search(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?', str(manifest.get('title') or ''))
    return match.group(0) if match else None


def shared(settings):
    return getattr(settings, "library_layout", "") == SHARED_LAYOUT


def recording_time(metadata):
    sources = (metadata.get("course_stream") or {}).get("sources") or []
    candidates = [item.get("start") for item in sources if isinstance(item, dict)]
    candidates = sorted(value for value in candidates if isinstance(value, str) and len(value) >= 16)
    for value in [*candidates, metadata.get("recorded_at"), metadata.get("started_at")]:
        if not value:
            continue
        try:
            return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H-%M-%S")
        except ValueError:
            continue
    raise ValueError("录音缺少有效时间，无法生成时间目录")


def recording_path(root, category, metadata):
    folder = Path(root) / category / RECORDINGS / recording_time(metadata)
    if folder.exists():
        import json
        try:
            if json.loads((folder / "session.json").read_text()).get("id") == metadata.get("id"):
                return folder
        except (ValueError, OSError):
            pass
        folder = folder.with_name(folder.name + "-" + str(metadata["id"]).rsplit("-", 1)[-1])
    return folder
