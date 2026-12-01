"""Course homework, stored as one portable question and its figures per directory."""
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .durable import atomic_json
from .library_layout import HOMEWORK, metadata_path
from .storage import safe_component

ID = re.compile(r"[0-9a-f]{32}")
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "pdf": "application/pdf"}


def directory(settings, category):
    if category not in settings.categories or safe_component(category, "") != category:
        raise HTTPException(422, "请选择已有课程")
    root = settings.storage_root.resolve()
    path = metadata_path(root / category, HOMEWORK)
    if path.resolve() != path:
        raise HTTPException(422, "作业目录不能使用符号链接")
    return path


def read_question(folder):
    path = folder / "question.json"
    if folder.is_symlink() or path.is_symlink() or not path.is_file():
        raise HTTPException(404, "没有找到题目")
    return json.loads(path.read_text(encoding="utf-8"))


def file_type(header):
    if header.startswith(b"%PDF-"):
        return "pdf"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "webp"
    raise HTTPException(422, "支持 JPG、PNG、WebP 图片和 PDF 文件")


def homework_router(settings, guard, lock):
    router = APIRouter(prefix="/api/homework")

    @router.get("")
    async def listing(category: str = ""):
        categories = [category] if category else settings.categories
        questions = []
        for course in categories:
            folder = directory(settings, course)
            for path in sorted(folder.glob("*/question.json")):
                if ID.fullmatch(path.parent.name):
                    questions.append({**read_question(path.parent), "course": course})
        return {"schemaVersion": 1, "courses": settings.categories, "questions": questions}

    @router.post("")
    async def save(request: Request, course: str = Form(...), chapter: str = Form(...),
                   number: str = Form(...), statement: str = Form(""), solution: str = Form(""),
                   question_id: str = Form(...), revision: int = Form(0),
                   publish: bool = Form(False), files: list[UploadFile] = File(default=[])):
        guard(request)
        chapter, number = chapter.strip(), number.strip()
        if (not ID.fullmatch(question_id) or not chapter or not number or len(chapter) > 160
                or len(number) > 100 or max(len(statement), len(solution)) > 200000):
            raise HTTPException(422, "请检查章节、题号和正文长度")
        async with lock:
            root = directory(settings, course)
            root.mkdir(parents=True, exist_ok=True)
            folder = root / question_id
            previous = read_question(folder) if folder.exists() else {}
            if revision != previous.get("revision", 0):
                raise HTTPException(409, "题目已保存或更新，请刷新后核对")
            assets = list(previous.get("attachments", []))
            if len(files) + len(assets) > 24:
                raise HTTPException(422, "每题最多可附 24 个文件")
            with tempfile.TemporaryDirectory(dir=root, prefix=".draft-") as tmp:
                stage = Path(tmp)
                for upload in files:
                    data = await upload.read(1024 * 1024)
                    ext = file_type(data[:16])
                    name = uuid4().hex + "." + ext
                    size = 0
                    with (stage / name).open("wb") as out:
                        while data:
                            size += len(data)
                            if size > 100 * 1024 * 1024:
                                raise HTTPException(413, "单个附件上限为 100 MB")
                            out.write(data)
                            data = await upload.read(1024 * 1024)
                    assets.append({"file": name, "name": Path(upload.filename or name).name,
                                   "type": TYPES[ext]})
                if publish and not (statement.strip() and solution.strip()):
                    raise HTTPException(422, "发布前请填写题目和解析")
                if not statement.strip() and not assets:
                    raise HTTPException(422, "请填写题目或添加原题图片、PDF")
                item = {**previous, "id": question_id, "chapter": chapter, "number": number,
                        "statement": statement.strip(), "solution": solution.strip(),
                        "publish": publish, "attachments": assets, "revision": revision + 1}
                if previous:
                    for path in stage.iterdir():
                        os.replace(path, folder / path.name)
                    atomic_json(folder / "question.json", item)
                else:
                    ready = stage / ".ready"
                    ready.mkdir()
                    for asset in assets:
                        shutil.move(stage / asset["file"], ready / asset["file"])
                    atomic_json(ready / "question.json", item)
                    os.rename(ready, folder)
            return item

    @router.get("/{question_id}/files/{name}")
    async def asset(question_id: str, name: str, course: str):
        if not ID.fullmatch(question_id) or not re.fullmatch(r"[0-9a-f]{32}\.(?:png|jpg|webp|pdf)", name):
            raise HTTPException(404)
        folder = directory(settings, course) / question_id
        item = read_question(folder)
        path = folder / name
        if path.is_symlink() or not any(a["file"] == name for a in item["attachments"]) or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type=TYPES[path.suffix[1:]], headers={"X-Content-Type-Options": "nosniff"})

    return router
