"""Prepare course files as PDFs, then use the workbench's MinerU pipeline."""
from __future__ import annotations

import errno
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .pdf_ai import convert_pdf_to_ai, find_mineru_binary, _run_checked
from .native_pdf import pdf_operation
from .conversion_control import check_stopped
from .mineru_settings import mineru_settings, normalize_mineru_settings

OFFICE = {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".odt", ".odp", ".ods", ".rtf"}
TEXT = {".txt", ".md", ".csv", ".tsv"}
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}
SUPPORTED = OFFICE | TEXT | IMAGES | {".pdf"}
ROOT = Path(__file__).resolve().parent.parent
ENGINE = "mineru-4-v1"
WINDOWS = os.name == "nt"
_RETRYABLE_FILE_ERRNOS = {11, getattr(errno, "EDEADLK", 35), getattr(errno, "EAGAIN", 11)}


def _copy_file_retry(source: Path, destination: Path) -> None:
    """Retry transient macOS File Provider ``Resource deadlock avoided`` reads."""
    for attempt in range(6):
        try:
            shutil.copyfile(source, destination)
            return
        except OSError as exc:
            if exc.errno not in _RETRYABLE_FILE_ERRNOS or attempt == 5:
                raise
            time.sleep(min(4.0, 0.35 * (2 ** attempt)))


def office_binary():
    app_binary = Path("Applications/LibreOffice.app/Contents/MacOS/soffice")
    candidates = [os.getenv("SONALORE_SOFFICE"), shutil.which("soffice"), shutil.which("soffice.exe"),
                  Path.home() / app_binary, Path("/") / app_binary]
    if WINDOWS:
        for root in (os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)"),
                     r"C:\Program Files", r"C:\Program Files (x86)"):
            if root:
                candidates.append(Path(root) / "LibreOffice" / "program" / "soffice.exe")
    return next((str(Path(p).expanduser()) for p in candidates if p and Path(p).expanduser().is_file() and os.access(Path(p).expanduser(), os.X_OK)), None)


def capabilities():
    office = bool(office_binary())
    return {"extensions": sorted(SUPPORTED), "office": office,
            "mineru": bool(find_mineru_binary()), "engine": ENGINE,
            "native_office": False, "office_rendering": office,
            "ocr_note": "PDF 原页保留；Office 原件由 LibreOffice 转成 PDF 后进行识别。"}


def _text_pdf(source, destination, title=None):
    pdf_operation('text_pdf', path=str(source), output=str(destination), title=title)


def _image_pdf(source, destination):
    pdf_operation('image_pdf', path=str(source), output=str(destination))


def _windows_long_path(path: Path) -> str:
    raw = str(path.resolve())
    if WINDOWS and not raw.startswith("\\\\?\\"):
        if raw.startswith("\\\\"):
            return "\\\\?\\UNC\\" + raw[2:]
        return "\\\\?\\" + raw
    return raw


def _rmtree_best_effort(path: Path) -> None:
    if not path.exists():
        return
    target = _windows_long_path(path) if WINDOWS else str(path)

    def _on_error(func, failed_path, _exc_info):
        try:
            os.chmod(failed_path, 0o700)
        except OSError:
            pass
        func(failed_path)

    for attempt in range(4):
        try:
            shutil.rmtree(target, onerror=_on_error)
            return
        except OSError:
            if attempt < 3:
                time.sleep(0.15 * (attempt + 1))
    shutil.rmtree(target, ignore_errors=True)


def convert(source, destination, progress=lambda stage, percent: None, stop=None, settings=None, inference_config=None, receipt_path=None, local_guard=None):
    check_stopped(stop)
    source, destination = Path(source), Path(destination)
    suffix = source.suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError("暂不支持这种格式转换；仍可保存、复制和上传原件")
    from .inference_providers import inference_settings
    provider = inference_settings.for_task('mineru', inference_config)
    settings = normalize_mineru_settings(settings) if settings is not None else mineru_settings.read()
    if not find_mineru_binary():
        raise ValueError("未找到 MinerU，请先配置工作台原有的 AI 友好 PDF 功能")
    destination.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".convert-", dir=destination.parent))
    office_profile_dir: Path | None = None
    try:
        (work / ".sonalore-conversion").touch()
        base = work / (source.stem + ".pdf")
        progress("正在准备 PDF 页面", None)
        if suffix == ".pdf":
            _copy_file_retry(source, base)
        elif suffix in TEXT:
            _text_pdf(source, base)
        elif suffix in IMAGES:
            _image_pdf(source, base)
        else:
            binary = office_binary()
            if not binary:
                raise ValueError("Office 转 PDF 需要 LibreOffice；安装后可重新转换")
            # Keep LibreOffice's deeply nested UserInstallation outside the
            # library tree so Windows MAX_PATH (260 chars) is never exceeded.
            office_profile_dir = Path(tempfile.mkdtemp(prefix="sl-lo-"))
            profile = office_profile_dir.as_uri()
            _run_checked([binary, f"-env:UserInstallation={profile}", "--headless",
                "--convert-to", "pdf", "--outdir", str(work), str(source)],
                work / "office.log", stop=stop, timeout=300)
            produced = work / (source.stem + ".pdf")
            if not produced.exists():
                raise ValueError("Office 转换失败，请检查文件能否正常打开")
            if produced != base:
                produced.replace(base)
        source_pages = pdf_operation('validate', path=str(base))
        inference = {}
        result = convert_pdf_to_ai(base, builder_script=ROOT / "scripts" / "build_ai_friendly_pdf.py",
            python_executable=Path(sys.executable), progress=progress, stop=stop, settings=settings,
            inference_metadata=inference, inference_config=provider, receipt_path=receipt_path, local_guard=local_guard)
        stats = pdf_operation('text_stats', path=str(result))
        pages, total_chars, uncertain_pages = stats['pages'], stats['text_chars'], stats['uncertain_pages']
        check_stopped(stop)
        result.replace(destination)
    finally:
        if office_profile_dir is not None:
            _rmtree_best_effort(office_profile_dir)
        _rmtree_best_effort(work)
    warnings = ["MinerU 已生成转写；科学符号、表格单元格及图表估计值未逐项核验。原图为核对依据，图表估计值不能作为事实数据。"]
    if uncertain_pages:
        warnings.append("生成 PDF 的这些页含无法还原的字符（�），请对照原页核对：" + "、".join(map(str, uncertain_pages)))
    return {"engine": ENGINE, "pages": pages, "source_pages": source_pages,
            "text_chars": total_chars, "warnings": warnings, "mineru_settings": settings, "inference": inference}
