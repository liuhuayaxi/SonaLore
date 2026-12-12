"""Build macOS/Windows source distributions exclusively from Git objects."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
COMMON = ["app.py", "sonalore_app", "sharingnotes_local", "prompts", "static", "scripts",
          "LICENSE", "README.md", "requirements-core.lock", "requirements-knowledge.lock"]
PLATFORMS = {
    "macos-arm64": ["packaging/sonalore", "start_sonalore.command", "stop_sonalore.command", "requirements.lock"],
    "windows-x64": ["packaging/sonalore.cmd", "start_sonalore.bat", "start_sonalore.ps1",
                    "stop_sonalore.bat", "stop_sonalore.ps1", "requirements-windows.lock"],
}


def build(out, rev="HEAD"):
    out.mkdir(exist_ok=True, parents=True)
    sha = subprocess.check_output(["git", "rev-parse", "--verify", rev + "^{commit}"], cwd=ROOT, text=True).strip()
    checksums = []
    for platform, files in PLATFORMS.items():
        data = subprocess.check_output(["git", "archive", "--format=zip", sha, "--", *COMMON, *files],
                                       cwd=ROOT, env=dict(os.environ, TZ="UTC"))
        dest = out / f"SonaLore-{platform}-{sha[:12]}.zip"
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as package:
            for item in src.infolist():
                path = Path(item.filename)
                if item.is_dir():
                    continue
                if (path.name == ".env" or path.suffix in {".db", ".sqlite", ".pyc"} or
                        {"node_modules", "__pycache__", "local-data", "library", "restores"} & set(path.parts)):
                    raise ValueError(f"Unexpected application data in Git: {path}")
                payload = src.read(item)
                if path.suffix in (".bat", ".ps1", ".cmd"):
                    payload = payload.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                item.filename = "SonaLore/" + item.filename
                package.writestr(item, payload)
            for operation in ("start", "stop", "prepare"):
                if platform == "macos-arm64":
                    launcher = zipfile.ZipInfo("SonaLore/" + operation.title() + " SonaLore.command")
                    launcher.create_system = 3
                    launcher.external_attr = 0o100755 << 16
                    body = f'#!/bin/bash\nexec /bin/bash "$(dirname "$0")/packaging/sonalore" {operation}\n'
                else:
                    launcher = zipfile.ZipInfo("SonaLore/" + operation.title() + " SonaLore.cmd")
                    body = f'@echo off\r\ncall "%~dp0packaging\\sonalore.cmd" {operation}\r\n'
                package.writestr(launcher, body)
            package.writestr(zipfile.ZipInfo("SonaLore/REVISION"), sha + "\n")
        checksums.append(hashlib.sha256(dest.read_bytes()).hexdigest() + "  " + dest.name)
    (out / "SHA256SUMS.txt").write_text("\n".join(checksums) + "\n", encoding="ascii")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "output" / "packages")
