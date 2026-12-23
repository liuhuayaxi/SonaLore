"""Check built packages before release: python tests/package_smoke.py [output/packages]

Runs on Linux. The Linux package is installed, started, used and stopped for
real. The macOS and Windows packages are checked as far as another system can:
contents, syntax, launcher targets and whether their pinned dependencies exist.
"""
import compileall
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile

UV_PLATFORMS = {'macos-arm64': 'aarch64-apple-darwin', 'windows-x64': 'x86_64-pc-windows-msvc',
                'linux-x64': 'x86_64-unknown-linux-gnu'}
LOCKS = {'macos-arm64': 'requirements.lock', 'windows-x64': 'requirements-windows.lock',
         'linux-x64': 'requirements-core.lock'}
# Published only as source, but plain Python: needs no compiler on the user's machine.
SOURCE_ONLY = {'windows-x64': ['sox']}
LAUNCHERS = {'macos-arm64': ['Start SonaLore.command', 'Stop SonaLore.command', 'Prepare SonaLore.command'],
             'windows-x64': ['Start SonaLore.cmd', 'Stop SonaLore.cmd', 'Prepare SonaLore.cmd'],
             'linux-x64': ['Start SonaLore.sh', 'Stop SonaLore.sh']}
WINDOWS_ONLY = {'.bat', '.ps1', '.cmd'}


def extract(archive, target):
    with zipfile.ZipFile(archive) as package:
        assert package.testzip() is None, archive
        for item in package.infolist():
            path = Path(package.extract(item, target))
            if mode := item.external_attr >> 16 & 0o777:
                path.chmod(mode)
    return target / 'SonaLore'


def check_contents(platform, app):
    names = {path.name for path in app.iterdir()}
    for launcher in LAUNCHERS[platform]:
        assert launcher in names, (platform, launcher)
        body = (app / launcher).read_bytes()
        if platform != 'windows-x64':
            assert os.access(app / launcher, os.X_OK), launcher
            assert b'\r' not in body, launcher
    # Exactly this platform's launchers and dependency lock, nothing of the others.
    assert {name for name in names if name.endswith('SonaLore.sh') or ' SonaLore.' in name} == set(LAUNCHERS[platform])
    locks = {name for name in names if name.startswith('requirements') and name.endswith('.lock')}
    assert locks == {'requirements-core.lock', 'requirements-knowledge.lock', LOCKS[platform]}, (platform, locks)
    foreign = [str(path.relative_to(app)) for path in app.rglob('*') if path.suffix in WINDOWS_ONLY]
    assert bool(foreign) == (platform == 'windows-x64'), (platform, foreign)
    assert re.fullmatch(r'[0-9a-f]{40}\n', (app / 'REVISION').read_text())


def check_syntax(platform, app):
    assert compileall.compile_dir(app, quiet=1, workers=0, legacy=False), platform
    for script in [app / 'packaging/sonalore', *app.glob('*.command'), *app.glob('*.sh')]:
        if script.is_file():
            subprocess.run(['bash', '-n', str(script)], check=True)
    if platform == 'windows-x64':
        scripts = sorted(app.glob('*.ps1'))
        assert scripts and all(b'\r\n' in path.read_bytes() for path in scripts)
        if shutil.which('pwsh'):
            for path in scripts:
                command = ('$errors = $null; [void][System.Management.Automation.Language.Parser]::ParseFile('
                           '$env:SCRIPT, [ref]$null, [ref]$errors); $errors; exit [int]($errors.Count -gt 0)')
                subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command', command], check=True,
                               env={**os.environ, 'SCRIPT': str(path)})
        else:
            print('  pwsh is missing: PowerShell syntax was not checked')


def check_dependencies(platform, app):
    """Every pinned version must have a prebuilt wheel for that platform and Python 3.14."""
    command = ['uv', 'pip', 'compile', str(app / LOCKS[platform]), '--no-deps', '--quiet', '--no-header',
               '--only-binary', ':all:', '--python-platform', UV_PLATFORMS[platform], '--python-version', '3.14',
               '--index-strategy', 'unsafe-best-match', '--output-file', os.devnull]
    for name in SOURCE_ONLY.get(platform, ()):
        command += ['--no-binary', name]
    # MLX and PyAV need macOS 14; uv assumes an older system by default.
    subprocess.run(command, check=True, env={**os.environ, 'MACOSX_DEPLOYMENT_TARGET': '14.0'})


def run_linux(app, home):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(('SONALORE_', 'VIRTUAL_ENV', 'PYTHONPATH'))}
    environment.update(HOME=str(home), XDG_DATA_HOME=str(home / 'data'), SONALORE_PORT=str(port), WTP_NO_OPEN='1',
                       UV_CACHE_DIR=os.environ.get('UV_CACHE_DIR') or str(Path.home() / '.cache/uv'),
                       UV_PYTHON_INSTALL_DIR=os.environ.get('UV_PYTHON_INSTALL_DIR') or str(Path.home() / '.local/share/uv/python'))
    data = home / 'data/SonaLore'

    def tool(*arguments, code=0):
        result = subprocess.run(['bash', str(app / 'packaging/sonalore'), *arguments], env=environment,
                                capture_output=True, text=True, timeout=300)
        assert result.returncode == code, (arguments, result.returncode, result.stdout[-2000:], result.stderr[-2000:])
        return result.stdout

    def request(path, method='GET', body=None):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
        headers = {'Origin': f'http://127.0.0.1:{port}', 'Content-Type': 'application/json'}
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        content = response.read()
        connection.close()
        return response.status, content

    assert Path(tool('data').strip()) == data
    try:
        started = subprocess.run([str(app / 'Start SonaLore.sh')], env=environment, capture_output=True, text=True, timeout=600)
        assert started.returncode == 0, (started.stdout[-3000:], started.stderr[-3000:])
        assert '运行中' in tool('status')
        for path in ('/', '/library', '/tasks', '/course-files', '/course/', '/workspace', '/static/app.js',
                     '/api/health', '/api/config', '/api/library', '/api/tasks', '/course/api/status', '/sharingnotes/'):
            status, content = request(path)
            assert status == 200 and content, (path, status, content[:200])
        health = json.loads(request('/api/health')[1])
        assert health['service'] == 'workbench'
        status, content = request('/api/library/categories', 'POST', {'name': '打包验收'})
        assert status < 300, (status, content[:300])
        assert '打包验收' in request('/api/library')[1].decode()
        assert '在线转写' in tool('prepare', code=1)
        assert (data / 'private').is_dir() and not (app / 'local-data').exists()
    finally:
        subprocess.run([str(app / 'Stop SonaLore.sh')], env=environment, stdin=subprocess.DEVNULL, timeout=60, check=True)
        log = app / 'server.log'
        if log.is_file() and 'Traceback' in (text := log.read_text(encoding='utf-8', errors='replace')):
            raise AssertionError(text[-4000:])
    assert '已停止' in tool('status')


def main():
    packages = Path(sys.argv[1] if len(sys.argv) > 1 else 'output/packages').resolve()
    listed = dict(reversed(line.split()) for line in (packages / 'SHA256SUMS.txt').read_text().splitlines())
    archives = sorted(packages.glob('*.zip'))
    assert {path.name for path in archives} == set(listed), 'SHA256SUMS.txt does not match the packages'
    found = {}
    with tempfile.TemporaryDirectory(prefix='sonalore 打包 ') as raw:
        for archive in archives:
            assert hashlib.sha256(archive.read_bytes()).hexdigest() == listed[archive.name], archive.name
            platform = next(name for name in LOCKS if f'-{name}-' in archive.name)
            folder = Path(raw) / platform
            found[platform] = app = extract(archive, folder)
            check_contents(platform, app)
            check_syntax(platform, app)
            check_dependencies(platform, app)
            print(f'{archive.name}: contents, syntax and dependencies OK', flush=True)
        assert set(found) == set(LOCKS), found
        assert len({(app / 'REVISION').read_text() for app in found.values()}) == 1
        (Path(raw) / 'home').mkdir()
        run_linux(found['linux-x64'], Path(raw) / 'home')
        print('linux-x64: installed, started, answered requests, stopped OK')


if __name__ == '__main__':
    main()
