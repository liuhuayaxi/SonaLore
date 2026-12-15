"""Validated, durable settings for the workbench's local MinerU 4 runtime."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .durable import atomic_json
from .paths import PRIVATE_ROOT

MINERU_VERSION = "4.0.10"
DEFAULT_MINERU_SETTINGS = {
    "tier": "standard", "ocr_mode": "auto", "image_analysis": True,
    "small_backend": "auto", "vlm_engine": "llama-cpp", "model_source": "modelscope",
    "processing_window_size": 0, "vlm_concurrency": 4,
    "virtual_vram_gb": 0,
}
CHOICES = {
    "tier": ("auto", "flash", "basic", "standard", "advanced"),
    "ocr_mode": ("auto", "txt", "ocr"),
    "small_backend": ("auto", "onnx", "torch"),
    "vlm_engine": ("auto", "llama-cpp", "vllm", "lmdeploy"),
    "model_source": ("auto", "modelscope", "huggingface", "local"),
}
LIMITS = {
    "processing_window_size": (0, 128), "vlm_concurrency": (1, 32),
    "virtual_vram_gb": (0, 128),
}


def normalize_mineru_settings(raw):
    if not isinstance(raw, dict):
        raise ValueError("MinerU 配置必须是对象")
    unknown = set(raw) - set(DEFAULT_MINERU_SETTINGS)
    if unknown:
        raise ValueError("不支持这些 MinerU 参数：" + ", ".join(sorted(unknown)))
    result = {**DEFAULT_MINERU_SETTINGS, **raw}
    for key, values in CHOICES.items():
        if result[key] not in values:
            raise ValueError(f"MinerU 参数 {key} 无效")
    if not isinstance(result["image_analysis"], bool):
        raise ValueError("图像内容分析必须是 true 或 false")
    for key, (low, high) in LIMITS.items():
        value = result[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"MinerU 参数 {key} 必须是 {low}–{high} 之间的整数")
    return result


class MinerUSettings:
    def __init__(self, path=None):
        self.path = path or PRIVATE_ROOT / "mineru-settings.json"

    def read(self):
        try:
            return normalize_mineru_settings(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return dict(DEFAULT_MINERU_SETTINGS)

    def save(self, raw):
        settings = normalize_mineru_settings(raw)
        atomic_json(self.path, settings)
        self.path.chmod(0o600)
        return settings


def _uv_tool_mineru_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path | None) -> None:
        if path and path not in seen:
            seen.add(path)
            roots.append(path)

    env_dir = os.getenv("UV_TOOL_DIR", "").strip()
    if env_dir:
        add(Path(env_dir).expanduser() / "mineru")
    for env_name in ("APPDATA", "LOCALAPPDATA"):
        base = os.getenv(env_name, "").strip()
        if base:
            add(Path(base) / "uv" / "tools" / "mineru")
    add(Path.home() / "AppData" / "Roaming" / "uv" / "tools" / "mineru")
    add(Path.home() / "AppData" / "Local" / "uv" / "tools" / "mineru")
    add(Path.home() / ".local" / "share" / "uv" / "tools" / "mineru")
    uv_bin = shutil.which("uv")
    if uv_bin:
        try:
            proc = subprocess.run(
                [uv_bin, "tool", "dir"],
                capture_output=True, text=True, errors="replace", timeout=5, check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                add(Path(proc.stdout.strip().splitlines()[0]) / "mineru")
        except (OSError, subprocess.SubprocessError):
            pass
    return roots


def find_mineru_python(binary: Path) -> Path | None:
    resolved = Path(binary).resolve()
    # 1. POSIX script shebang (read as bytes so Windows PE .exe never raises UnicodeDecodeError).
    if resolved.suffix.lower() not in {".exe", ".cmd", ".bat"}:
        try:
            with resolved.open("rb") as handle:
                first_line = handle.readline(512)
            if first_line.startswith(b"#!"):
                candidate = Path(first_line[2:].decode("utf-8", errors="ignore").strip())
                if candidate.is_file():
                    return candidate
        except OSError:
            pass
    # 2. Sibling interpreter inside the same venv (Scripts/python.exe or bin/python).
    for name in ("python.exe", "python3", "python"):
        sibling = resolved.parent / name
        if sibling.is_file():
            return sibling
    # 3. Windows / cross-platform uv tool venv (`uv tool install mineru==4.0.10`).
    for root in _uv_tool_mineru_roots():
        for rel in (Path("Scripts") / "python.exe", Path("bin") / "python3", Path("bin") / "python"):
            candidate = root / rel
            if candidate.is_file():
                return candidate
    return None


def _dist_info_versions(environment: Path) -> list[str]:
    found: list[str] = []
    for pattern in ("lib/python*/site-packages/mineru-*.dist-info", "Lib/site-packages/mineru-*.dist-info"):
        for entry in environment.glob(pattern):
            found.append(entry.name.removeprefix("mineru-").removesuffix(".dist-info"))
    return found


def runtime_info(binary: Path | None):
    if binary is None:
        return {"available": False, "version": "", "compatible": False, "path": ""}
    resolved = Path(binary).resolve()
    versions = _dist_info_versions(resolved.parent.parent)
    if not versions:
        python_bin = find_mineru_python(resolved)
        if python_bin is not None:
            # A virtualenv's interpreter can be a symlink to system Python.
            versions = _dist_info_versions(python_bin.parent.parent)
    version = versions[0] if len(set(versions)) == 1 else ""
    if not version:
        try:
            proc = subprocess.run(
                [str(resolved), "--version"],
                capture_output=True, text=True, errors="replace", timeout=10, check=False,
            )
            output = (proc.stdout or "") + "\n" + (proc.stderr or "")
            match = re.search(r"(?im)^\s*(?:mineru(?:-kit)?[, :]+)?(?:version[: ]+)?v?(\d+\.\d+(?:\.\d+)*)\b", output)
            if proc.returncode == 0 and match:
                version = match.group(1)
        except (OSError, subprocess.SubprocessError):
            version = ""
    return {"available": True, "version": version, "compatible": version.startswith("4."),
            "path": str(binary)}


mineru_settings = MinerUSettings()
