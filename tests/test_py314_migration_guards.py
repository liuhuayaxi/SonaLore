from tests import isolation  # noqa: F401

import glob
import re
import unittest
from pathlib import Path

from sonalore_app import fast_note

ROOT = Path(__file__).resolve().parent.parent


def pins(name):
    lines = (ROOT / name).read_text(encoding='utf-8').splitlines()
    return {line.split('==', 1)[0].strip(): line.split('==', 1)[1].split(';')[0].strip()
            for line in lines if '==' in line and not line.startswith('#')}


class DependencyLockTests(unittest.TestCase):
    def test_psutil_is_declared_and_pinned_everywhere(self):
        # The app imports psutil directly (service_control, asr_resources, platform_support).
        for source in ('requirements.in', 'requirements-windows.in'):
            self.assertRegex((ROOT / source).read_text(encoding='utf-8'), r'(?m)^psutil\b', source)
        for lock in ('requirements.lock', 'requirements-core.lock', 'requirements-windows.lock'):
            self.assertIn('psutil', pins(lock), lock)

    def test_windows_lock_is_resolved_for_the_python_the_launcher_creates(self):
        launcher = (ROOT / 'start_sonalore.ps1').read_text(encoding='utf-8-sig')
        venv = re.search(r'venv --python (\d+\.\d+)', launcher).group(1)
        lock = (ROOT / 'requirements-windows.lock').read_text(encoding='utf-8')
        self.assertEqual(re.search(r'--python-version (\d+\.\d+)', lock).group(1), venv)
        if tuple(map(int, venv.split('.'))) >= (3, 13):
            # pydub needs the audioop backport once the stdlib module is gone.
            self.assertIn('audioop-lts', pins('requirements-windows.lock'))


class PowerShellEncodingTests(unittest.TestCase):
    def test_powershell_scripts_keep_utf8_bom(self):
        # Windows PowerShell 5.1 reads BOM-less scripts as the ANSI code page,
        # which breaks the Chinese strings before the script even runs.
        scripts = sorted(ROOT.glob('*.ps1')) + sorted(ROOT.glob('scripts/**/*.ps1'))
        self.assertTrue(scripts)
        for script in scripts:
            data = script.read_bytes()
            if any(byte > 127 for byte in data):
                self.assertTrue(data.startswith(b'\xef\xbb\xbf'), script.name)


class RouteHostIndirectionTests(unittest.TestCase):
    def test_routes_call_patched_app_names_through_host(self):
        # Tests patch these names on the app module; a bare call inside a route
        # module would silently bypass the patch.
        patched = set()
        for name in glob.glob(str(ROOT / 'tests' / '*.py')):
            text = Path(name).read_text(encoding='utf-8')
            patched |= set(re.findall(r"patch\.object\(\s*app\s*,\s*['\"](\w+)['\"]", text))
        bare = []
        for name in sorted((ROOT / 'sonalore_app' / 'routes').glob('*.py')):
            for number, line in enumerate(name.read_text(encoding='utf-8').splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith(('def ', 'async def ', '#')):
                    continue
                for target in patched:
                    if re.search(r'(?<![\w.])' + re.escape(target) + r'\(', line):
                        bare.append(f'{name.name}:{number}: {target}')
        self.assertEqual(bare, [])


class FastNoteTextTests(unittest.TestCase):
    def test_writer_title_is_dropped_but_body_kept(self):
        self.assertEqual(fast_note.strip_leading_title('\n# 光探测器课堂\n\n## 本节要点\n- 内容'), '## 本节要点\n- 内容')
        self.assertEqual(fast_note.strip_leading_title('## 本节要点\n# 不是开头'), '## 本节要点\n# 不是开头')

    def test_abstract_skips_headings_and_strips_citations_and_markers(self):
        note = ('## 本节要点\n\n'
                '- ★ 老师讲了相干解调的完整推导过程 [课堂 S12 · 01:02–01:40](#source-12)。第二句。\n'
                '- 其他要点')
        self.assertEqual(fast_note.abstract_from(note), '老师讲了相干解调的完整推导过程。')
        self.assertEqual(fast_note.abstract_from('1. **相干解调**要求本地载波与发送端同频同相'), '相干解调要求本地载波与发送端同频同相')
        self.assertEqual(fast_note.abstract_from('## 一个足够长的知识点标题但不是正文\n短'), '')


if __name__ == '__main__':
    unittest.main()
