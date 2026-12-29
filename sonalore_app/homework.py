"""Homework and exam papers: one question and its figures per directory, inside the course's folder.

This library is the original. The questions marked for publication make up two catalogs, whose
bytes are the same here, in the local reader and online: sharingnotes_publish.py sends them.
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .background_wakeup import library_changes
from .durable import atomic_json
from .library_layout import HOMEWORK, metadata_path
from .storage import safe_component

ID = re.compile(r"[0-9a-f]{32}")
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "pdf": "application/pdf"}
HOMEWORK_BANK, PAPER_BANK = "homework-bank", "past-papers"
BANKS = {HOMEWORK_BANK: "课后作业", PAPER_BANK: "往年试卷"}
IMAGE_NAME = re.compile(r"\.(?:png|jpe?g|webp)$", re.I)
FILE_LIMIT, FIGURE_LIMIT = 100 * 1024 ** 2, 25 * 1024 ** 2  # of an attachment, of a figure online
LOCK = threading.RLock()  # a catalog is never read while questions are being saved
_hashes = {}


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


def file_sha(path):
    """The hash of a file, read again only after the file has changed."""
    stat = path.stat()
    stamp = (stat.st_mtime_ns, stat.st_size)
    known = _hashes.get(str(path))
    if not known or known[0] != stamp:
        known = _hashes[str(path)] = stamp, hashlib.sha256(path.read_bytes()).hexdigest()
    return known[1]


def natural(text):
    return [int(part) if index % 2 else part for index, part in enumerate(re.split(r"(\d+)", text))]


def bank_of(item):
    return item.get("bank") or HOMEWORK_BANK


def entries(settings, courses=None):
    """Every question of the library with its directory, deleted ones included."""
    for course in settings.categories if courses is None else courses:
        for path in sorted(directory(settings, course).glob("*/question.json")):
            if ID.fullmatch(path.parent.name):
                yield {**read_question(path.parent), "course": course}, path.parent


def published(settings, bank):
    """The catalog of a bank as readers get it, and where each file that belongs to it lies here."""
    questions, files = [], {}
    with LOCK:
        for item, folder in entries(settings):
            if bank_of(item) != bank or item.get("deleted") or not item.get("publish"):
                continue
            row = {key: item[key] for key in ("id", "course", "chapter", "number", "statement", "solution")}
            row["attachments"] = []
            for asset in item["attachments"]:
                if asset["type"] == TYPES["pdf"]:
                    continue  # the sheet a question was taken from stays here
                path = folder / asset["file"]
                address = f"figures/{file_sha(path)}{path.suffix}"
                files[address] = path
                row["attachments"].append({"name": IMAGE_NAME.sub("", asset["name"]).strip() or "配图", "type": asset["type"],
                                           "path": address, "role": asset.get("role") or "statement"})
            if bank == PAPER_BANK:
                row["position"] = item["position"]
                if source := item.get("source"):
                    paper = source["file"][:-4]
                    row["source"] = {**source, "scan": f"scans/{paper}-{source['page']}.jpg"}
                    original = f"originals/{source['sha256']}.pdf"
                    if original not in files:  # the viewer turns the pages of the whole paper
                        files[original] = folder.parent / source["file"]
                        files.update({"scans/" + page.name: page for page in folder.parent.glob(paper + "-*.jpg")})
            questions.append(row)
    questions.sort(key=lambda row: (row["course"], natural(row["chapter"]), row.get("position", 0), natural(row["number"]), row["id"]))
    text = json.dumps({"schemaVersion": 1, "questions": questions}, ensure_ascii=False, separators=(",", ":"))
    return text.encode(), files


def withdrawn(settings):
    """Questions that somebody has deleted here or keeps from being published."""
    with LOCK:
        return {item["id"] for item, _ in entries(settings) if item.get("deleted") or not item.get("publish")}


def render_pages(pdf, name):
    """The pages of a paper as readers see them, beside the PDF."""
    import pymupdf
    with pymupdf.open(pdf, filetype="pdf") as document:
        for number, page in enumerate(document, 1):
            scale = 1500 / max(page.rect.width, page.rect.height)
            picture = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            pdf.with_name(f"{name}-{number}.jpg").write_bytes(picture.tobytes("jpeg", jpg_quality=75))
        return len(document)


class _Draft:
    """One question as it is to be saved. Nothing is written before all of them are in order."""

    def __init__(self, settings, change, uploads, papers):
        self.change, self.uploads, self.papers, self.new_files = change, uploads, papers, {}
        self.where = f"{change.get('chapter', '')} {change.get('number', '')}".strip()
        ident = change.get("id")
        if not isinstance(ident, str) or not ID.fullmatch(ident):
            self.fail("题目编号无效")
        self.course = change.get("course")
        self.root = directory(settings, self.course)
        self.folder = self.root / ident
        self.previous = read_question(self.folder) if self.folder.exists() else {}
        revision = 0 if self.previous.get("deleted") and not change.get("revision") else self.previous.get("revision", 0)
        if change.get("revision", 0) != revision:
            raise HTTPException(409, f"{self.where or ident}：题目已保存或更新，请刷新后核对")
        self.item = self.deleted() if change.get("delete") else self.edited(ident)

    def fail(self, text):
        raise HTTPException(422, f"{self.where}：{text}" if self.where else text)

    def deleted(self):
        if not self.previous:
            self.fail("资料库里没有这道题")
        return {**self.previous, "deleted": True, "publish": False}

    def edited(self, ident):
        change = self.change
        texts = {key: change.get(key, "") for key in ("chapter", "number", "statement", "solution")}
        if not all(isinstance(value, str) for value in texts.values()):
            self.fail("章节、题号、题目和解析应为文字")
        texts = {key: value.strip() for key, value in texts.items()}
        if (not texts["chapter"] or not texts["number"] or len(texts["chapter"]) > 160 or len(texts["number"]) > 100
                or max(len(texts["statement"]), len(texts["solution"])) > 200000):
            self.fail("请检查章节、题号和正文长度")
        bank = change.get("bank") or bank_of(self.previous)
        if bank not in BANKS or self.previous and bank != bank_of(self.previous):
            self.fail("作业和试卷不能互换")
        attachments = self.attachments()
        publish = bool(change.get("publish"))
        if publish and not (texts["statement"] and texts["solution"]):
            self.fail("发布前请填写题目和解析")
        if not texts["statement"] and not attachments:
            self.fail("请填写题目或添加原题图片、PDF")
        item = {key: value for key, value in self.previous.items() if key not in ("deleted", "position", "source")}
        item.update({"id": ident, **texts, "publish": publish, "attachments": attachments})
        if bank == PAPER_BANK:
            item["bank"] = bank
            position = change.get("position") or self.previous.get("position")
            if position:
                item["position"] = position
            if source := self.source():
                item["source"] = source
        return item

    def attachments(self):
        known, result = self.previous.get("attachments", []), []
        for wanted in self.change.get("attachments", known):
            kept = next((asset for asset in known if asset["file"] == wanted.get("file") or wanted.get("sha256")
                         and file_sha(self.folder / asset["file"]) == wanted["sha256"]), None)
            if kept and kept["file"] not in {asset["file"] for asset in result}:
                asset = {"file": kept["file"], "type": kept["type"]}
            elif wanted.get("sha256") in self.uploads:
                path, kind = self.uploads[wanted["sha256"]]
                asset = {"file": uuid4().hex + "." + kind, "type": TYPES[kind]}
                if kind != "pdf" and path.stat().st_size > FIGURE_LIMIT:
                    self.fail("图片超过 25 MB，请压缩后再添加")
                self.new_files[asset["file"]] = path
            else:
                self.fail(f"缺少附件 {wanted.get('name') or wanted.get('file') or ''}")
            name = str(wanted.get("name") or (kept or {}).get("name") or asset["file"])
            asset = {"file": asset["file"], "name": name[:300], "type": asset["type"]}
            if wanted.get("role") == "solution" and asset["type"] != TYPES["pdf"]:
                asset["role"] = "solution"
            result.append(asset)
        if len(result) > 24:
            self.fail("每题最多可附 24 个文件")
        return result

    def source(self):
        source = self.change.get("source", self.previous.get("source"))
        if not source:
            return None
        sha, page, printed = source.get("sha256"), source.get("page"), source.get("printedPage")
        path, name, pages = self.paper(sha)
        if not all(type(number) is int and number > 0 for number in (page, printed)) or page > pages:
            self.fail(f"原卷共 {pages} 页，请核对页码")
        if path.parent != self.root:
            self.new_files["../" + name] = path
        return {"file": name, "page": page, "printedPage": printed, "name": str(source.get("name") or "原卷.pdf"), "sha256": sha}

    def paper(self, sha):
        """The original with this hash, already in the course or just uploaded: (path, name here, pages)."""
        if (self.root, sha) not in self.papers:
            path = next((path for path in self.root.glob("*.pdf") if file_sha(path) == sha), None)
            if not path and self.uploads.get(sha, (None, ""))[1] == "pdf":
                path = self.uploads[sha][0]
            if not path:
                self.fail("缺少原卷 PDF")
            import pymupdf
            with pymupdf.open(path, filetype="pdf") as document:
                self.papers[self.root, sha] = path, hashlib.md5(path.read_bytes()).hexdigest() + ".pdf", len(document)
        return self.papers[self.root, sha]

    def write(self):
        """Returns whether anything is different now. The figures come before the text that names them."""
        if {**self.previous, "revision": 0} == {**self.item, "revision": 0}:
            return False
        self.item["revision"] = self.previous.get("revision", 0) + 1
        for name, path in self.new_files.items():
            if name.startswith("../") and not (self.root / name[3:]).is_file():
                pdf = self.root / name[3:]
                shutil.copyfile(path, pdf)
                render_pages(pdf, pdf.stem)
        figures = {name: path for name, path in self.new_files.items() if not name.startswith("../")}
        if self.previous:
            for name, path in figures.items():
                shutil.copyfile(path, self.folder / name)
            atomic_json(self.folder / "question.json", self.item)
            for asset in self.previous["attachments"]:
                if asset["file"] not in {asset["file"] for asset in self.item["attachments"]}:
                    (self.folder / asset["file"]).unlink(missing_ok=True)
            return True
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".draft-") as stage:
            ready = Path(stage) / ".ready"
            ready.mkdir()
            for name, path in figures.items():
                shutil.copyfile(path, ready / name)
            atomic_json(ready / "question.json", self.item)
            os.rename(ready, self.folder)
        return True


def save(settings, changes, uploads):
    """Save questions together, or none of them when something is wrong with one.

    ``uploads``: the new files by their SHA-256, each as (path, extension)."""
    with LOCK:
        drafts, problems, papers, last = [], [], {}, {}
        for change in changes:
            try:
                drafts.append(_Draft(settings, change, uploads, papers))
            except HTTPException as exc:
                problems.append(exc)
        if len({draft.folder for draft in drafts}) != len(drafts):
            problems.append(HTTPException(422, "同一道题出现了两次"))
        if problems:
            conflict = any(exc.status_code == 409 for exc in problems)
            raise HTTPException(409 if conflict else 422, "\n".join(dict.fromkeys(str(exc.detail) for exc in problems)))
        for draft in drafts:  # a question added to a paper by hand comes last
            if bank_of(draft.item) != PAPER_BANK or draft.item.get("position"):
                continue
            chapter = draft.course, draft.item["chapter"]
            if chapter not in last:
                last[chapter] = max((item.get("position", 0) for item, _ in entries(settings, [draft.course])
                                     if bank_of(item) == PAPER_BANK and item["chapter"] == draft.item["chapter"]), default=0)
            last[chapter] += 1
            draft.item["position"] = last[chapter]
        for draft in drafts:
            draft.root.mkdir(parents=True, exist_ok=True)
        changed = [draft for draft in drafts if draft.write()]
    if changed:
        library_changes.notify([str(draft.folder / "question.json") for draft in changed])
    return [{**(draft.item if draft in changed else draft.previous), "course": draft.course} for draft in drafts], len(changed)


async def receive(files, folder):
    """Keep uploads in ``folder``; returns them by content, and their names in the order they came."""
    uploads, names = {}, []
    for upload in files:
        data = await upload.read(1024 * 1024)
        kind, digest, size = file_type(data[:16]), hashlib.sha256(), 0
        path = folder / uuid4().hex
        with path.open("wb") as out:
            while data:
                size += len(data)
                if size > FILE_LIMIT:
                    raise HTTPException(413, "单个附件上限为 100 MB")
                digest.update(data)
                out.write(data)
                data = await upload.read(1024 * 1024)
        uploads[digest.hexdigest()] = path, kind
        names.append((digest.hexdigest(), Path(upload.filename or "附件").name))
    return uploads, names


def homework_router(settings, guard, lock, online=lambda: {"enabled": False, "banks": {}}):
    router = APIRouter(prefix="/api/homework")

    @router.get("/online")
    def publication():
        """How the last automatic publication of each bank went."""
        return online()

    @router.get("")
    def listing(category: str = "", bank: str = ""):
        questions = []
        with LOCK:
            for item, folder in entries(settings, [category] if category else None):
                if item.get("deleted") or bank and bank_of(item) != bank:
                    continue
                attachments = [{**asset, "sha256": file_sha(folder / asset["file"])} if (folder / asset["file"]).is_file() else asset
                               for asset in item["attachments"]]
                questions.append({**item, "bank": bank_of(item), "attachments": attachments})
        return {"schemaVersion": 1, "courses": settings.categories, "questions": questions}

    @router.post("")
    async def save_one(request: Request, course: str = Form(...), chapter: str = Form(...),
                       number: str = Form(...), statement: str = Form(""), solution: str = Form(""),
                       question_id: str = Form(...), revision: int = Form(0), publish: bool = Form(False),
                       bank: str = Form(""), keep: str = Form(""), role: str = Form(""),
                       files: list[UploadFile] = File(default=[])):
        """The form of the workbench. ``keep`` names the attachments that stay; without it all do."""
        guard(request)
        change = {"id": question_id, "course": course, "revision": revision, "bank": bank, "chapter": chapter, "number": number,
                  "statement": statement, "solution": solution, "publish": publish}
        with tempfile.TemporaryDirectory(prefix="sonalore-questions-") as folder:
            uploads, names = await receive(files, Path(folder))
            async with lock:
                if ID.fullmatch(question_id):
                    home = directory(settings, course) / question_id
                    kept = read_question(home).get("attachments", []) if home.exists() else []
                    try:
                        change["attachments"] = [*(json.loads(keep) if keep else kept),
                                                 *({"sha256": sha, "name": name, "role": role} for sha, name in names)]
                    except (TypeError, ValueError):
                        raise HTTPException(422, "附件清单格式无效") from None
                saved, _ = await asyncio.to_thread(save, settings, [change], uploads)
        return saved[0]

    @router.post("/batch")
    async def save_batch(request: Request, message: UploadFile = File(...), files: list[UploadFile] = File(default=[])):
        """A chapter or a paper at once (scripts/questions.py). All of it is saved, or nothing."""
        guard(request)
        try:
            changes = json.loads(await message.read())["questions"]
            if not isinstance(changes, list) or not all(isinstance(change, dict) for change in changes):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise HTTPException(422, "题目清单格式无效") from None
        with tempfile.TemporaryDirectory(prefix="sonalore-questions-") as folder:
            uploads, _ = await receive(files, Path(folder))
            async with lock:
                saved, changed = await asyncio.to_thread(save, settings, changes, uploads)
        return {"changed": changed, "questions": saved}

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
