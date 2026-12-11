"""Native desktop actions (dialogs, clipboard, Explorer/Finder, Chrome).

Provides a single concurrency-guarded boundary for native OS dialogs and
parameterized script execution on both Windows and macOS.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

from .request_security import validate_local_input_path

_DIALOG_LOCK = threading.Lock()
_APPROVED_LOCK = threading.Lock()
_APPROVED_PATHS: set[str] = set()


class DialogBusyError(RuntimeError):
    """Raised when another native file/folder picker dialog is already open."""


@contextlib.contextmanager
def dialog_slot():
    """Ensure at most one native OS file/folder dialog is open at any moment."""
    if not _DIALOG_LOCK.acquire(blocking=False):
        raise DialogBusyError("已有系统文件选择窗口正在打开，请先完成或取消当前选择")
    try:
        yield
    finally:
        _DIALOG_LOCK.release()


def record_approved_paths(paths: list[str] | tuple[str, ...]) -> None:
    with _APPROVED_LOCK:
        for item in paths:
            if item:
                try:
                    _APPROVED_PATHS.add(str(Path(item).expanduser().resolve()))
                except OSError:
                    _APPROVED_PATHS.add(str(item))


def is_approved_picker_path(path: str | os.PathLike) -> bool:
    with _APPROVED_LOCK:
        try:
            key = str(Path(path).expanduser().resolve())
        except OSError:
            key = str(path)
        return key in _APPROVED_PATHS


_PRELUDE = ('$ErrorActionPreference = "Stop"; '
            '[Console]::InputEncoding = [Text.Encoding]::UTF8; '
            '[Console]::OutputEncoding = [Text.Encoding]::UTF8; '
            'Add-Type -AssemblyName System.Windows.Forms; ')
# Windows keeps the browser in front of a dialog opened by the background
# service. PowerShell callbacks do not run inside the dialog's modal loop, so a
# native thread watches this thread's windows and makes the dialog topmost.
_RAISE_DIALOG = (
    "Add-Type -TypeDefinition '"
    'using System; using System.Runtime.InteropServices; using System.Text; using System.Threading; '
    'public static class SonaLoreDialog { '
    'delegate bool Visit(IntPtr window, IntPtr data); '
    '[DllImport(\"user32.dll\")] static extern bool EnumThreadWindows(uint thread, Visit visit, IntPtr data); '
    '[DllImport(\"kernel32.dll\")] static extern uint GetCurrentThreadId(); '
    '[DllImport(\"user32.dll\", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr window, StringBuilder name, int size); '
    '[DllImport(\"user32.dll\")] static extern bool IsWindowVisible(IntPtr window); '
    '[DllImport(\"user32.dll\")] static extern IntPtr GetWindow(IntPtr window, uint cmd); '
    '[DllImport(\"user32.dll\")] static extern int GetWindowLong(IntPtr window, int index); '
    '[DllImport(\"user32.dll\")] static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int cx, int cy, uint flags); '
    '[DllImport(\"user32.dll\")] static extern bool SetForegroundWindow(IntPtr window); '
    'static bool IsTopMost(IntPtr window) { return (GetWindowLong(window, -20) & 0x8) != 0; } '
    'static bool Raise(uint thread) { bool confirmed = false; '
    'EnumThreadWindows(thread, (window, data) => { '
    'var name = new StringBuilder(16); GetClassName(window, name, name.Capacity); '
    'if (name.ToString() != \"#32770\" || !IsWindowVisible(window)) return true; '
    'if (!IsTopMost(window)) { '
    'IntPtr owner = GetWindow(window, 4); '
    'if (owner != IntPtr.Zero) SetWindowPos(owner, new IntPtr(-1), 0, 0, 0, 0, 0x13); '
    'SetWindowPos(window, new IntPtr(-1), 0, 0, 0, 0, 0x53); SetForegroundWindow(window); } '
    'confirmed = IsTopMost(window); return false; }, IntPtr.Zero); return confirmed; } '
    'public static void Watch() { uint thread = GetCurrentThreadId(); '
    'var watcher = new Thread(() => { int stable = 0; for (int i = 0; i < 600 && stable < 5; i++) { '
    'stable = Raise(thread) ? stable + 1 : 0; Thread.Sleep(100); } }); '
    'watcher.IsBackground = true; watcher.Start(); } }'
    "'; "
    '[SonaLoreDialog]::Watch(); ')


def _powershell(script, *, stdin=None, env=None, timeout=None):
    return subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-STA', '-Command', _PRELUDE + script],
        input=stdin, capture_output=True, text=True, encoding='utf-8', check=False, timeout=timeout,
        env={**os.environ, **(env or {})}, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def choose_folder(prompt, default):
    """Return the selected folder, or None when the dialog is cancelled."""
    with dialog_slot():
        if sys.platform == "darwin":
            return choose_folder_macos(prompt, default)
        result = _powershell(_RAISE_DIALOG + (
            '$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; '
            '$dialog.Description = $env:SONALORE_DIALOG_PROMPT; '
            '$dialog.SelectedPath = $env:SONALORE_DIALOG_DEFAULT; '
            '$dialog.ShowNewFolderButton = $true; '
            'if ($dialog.ShowDialog() -ne "OK") { exit 1 }; '
            '[Console]::Out.Write($dialog.SelectedPath)'),
            env={'SONALORE_DIALOG_PROMPT': str(prompt), 'SONALORE_DIALOG_DEFAULT': str(default)})
        selected = result.stdout.strip()
        if result.returncode == 0 and selected:
            record_approved_paths([selected])
            return selected
        return None


def choose_folder_macos(prompt: str, default: str | os.PathLike) -> str | None:
    """Open the macOS Finder folder chooser passing parameters via argv (no string interpolation)."""
    script = (
        "on run argv\n"
        "set dialogPrompt to item 1 of argv\n"
        "set defaultDir to POSIX file (item 2 of argv)\n"
        "return POSIX path of (choose folder with prompt dialogPrompt default location defaultDir)\n"
        "end run"
    )
    result = subprocess.run(
        ["osascript", "-e", script, str(prompt), str(default)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    selected = result.stdout.strip()
    if selected:
        record_approved_paths([selected])
        return selected
    return None


def choose_pdf_files(prompt):
    with dialog_slot():
        if sys.platform == "darwin":
            return choose_pdf_files_macos(prompt)
        result = _powershell(_RAISE_DIALOG + (
            '$dialog = New-Object System.Windows.Forms.OpenFileDialog; '
            '$dialog.Title = $env:SONALORE_DIALOG_PROMPT; '
            '$dialog.Filter = "PDF (*.pdf)|*.pdf"; '
            '$dialog.Multiselect = $true; '
            'if ($dialog.ShowDialog() -ne "OK") { exit 1 }; '
            '[Console]::Out.Write(($dialog.FileNames -join "`n"))'),
            env={'SONALORE_DIALOG_PROMPT': str(prompt)})
        if result.returncode != 0:
            return []
        paths = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        record_approved_paths(paths)
        return paths


def choose_pdf_files_macos(prompt: str) -> list[str]:
    """Open the macOS Finder PDF file chooser passing prompt via argv."""
    script = (
        "on run argv\n"
        "set dialogPrompt to item 1 of argv\n"
        'set chosenFiles to choose file with prompt dialogPrompt of type {"com.adobe.pdf"} with multiple selections allowed\n'
        'set outputText to ""\n'
        "repeat with chosenFile in chosenFiles\n"
        "    set outputText to outputText & POSIX path of chosenFile & linefeed\n"
        "end repeat\n"
        "return outputText\n"
        "end run"
    )
    result = subprocess.run(
        ["osascript", "-e", script, str(prompt)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    paths = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    record_approved_paths(paths)
    return paths


def copy_text(value):
    result = _powershell('[System.Windows.Forms.Clipboard]::SetText([Console]::In.ReadToEnd())',
                         stdin=value, timeout=10)
    if result.returncode:
        raise OSError(result.stderr[-300:] or 'clipboard write failed')


def copy_file(path):
    validated = validate_local_input_path(path, label="复制文件路径")
    result = _powershell(
        '$files = New-Object System.Collections.Specialized.StringCollection; '
        '[void]$files.Add($env:SONALORE_CLIPBOARD_FILE); '
        '[System.Windows.Forms.Clipboard]::SetFileDropList($files)',
        env={'SONALORE_CLIPBOARD_FILE': str(validated)}, timeout=20)
    if result.returncode:
        raise ValueError('未能复制文件：' + result.stderr[-300:])


def reveal(folder):
    validated = validate_local_input_path(folder, label="打开目录路径")
    os.startfile(str(validated))  # noqa: S606 - a validated local folder opened in Explorer


def chrome_executable():
    candidates = [shutil.which('chrome')]
    for variable in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        if os.getenv(variable):
            candidates.append(str(Path(os.environ[variable]) / 'Google/Chrome/Application/chrome.exe'))
    return next((Path(c) for c in candidates if c and Path(c).is_file()), None)
