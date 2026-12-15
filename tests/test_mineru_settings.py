from tests import isolation

import os
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from sonalore_app.mineru_settings import DEFAULT_MINERU_SETTINGS, MinerUSettings, normalize_mineru_settings, runtime_info
from sonalore_app.pdf_jobs import PDFJobs
from sonalore_app.pdf_ai import _mineru_progress
from sonalore_app.course_file_routes import CourseFileAPI, backup_previous_conversion, needs_mineru_upgrade
from sonalore_app.course_file_conversion import ENGINE
from sonalore_app.course_file_conversion import _copy_file_retry
from sonalore_app.course_files import digest_file
from sonalore_app.shared_files import legacy_output_key


class SettingsTests(unittest.TestCase):
    def test_legacy_output_key_handles_renamed_course_sources(self):
        self.assertEqual(legacy_output_key('光电子学-第一章半导体中光子-电子的互作用(AI).pdf'),
                         legacy_output_key('光电子学-第一章半导体中光子-电子的互作用(2026lpl).pdf'))
        self.assertEqual(legacy_output_key('通信原理 C-第一章(AI).pdf'), legacy_output_key('通信原理-第一章.pdf'))
        self.assertNotEqual(legacy_output_key('AIGC-讲义(AI).pdf'), legacy_output_key('讲义.pdf'))

    def test_external_legacy_result_is_upgradeable_and_backup_is_recoverable(self):
        self.assertTrue(needs_mineru_upgrade({'status': 'completed', 'external': True}))
        self.assertTrue(needs_mineru_upgrade({'status': 'completed', 'engine': 'mineru-hybrid-ocr-v1'}))
        self.assertTrue(needs_mineru_upgrade({'status': 'stale', 'engine': 'mineru-hybrid-ocr-v1'}))
        self.assertFalse(needs_mineru_upgrade({'status': 'completed', 'engine': ENGINE}))
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / '旧版(AI).pdf'; source.write_bytes(b'old-result')
            with patch('sonalore_app.course_file_routes.PRIVATE_ROOT', root / 'private'):
                backup = backup_previous_conversion(source, '测试课程', {'id': 'abc', 'name': '课件.pdf',
                    'conversion': {'engine': 'mineru-hybrid-ocr-v1'}})
            self.assertEqual(backup.read_bytes(), b'old-result')
            self.assertTrue((backup.parent / 'metadata.json').is_file())

    def test_pdf_copy_retries_file_provider_deadlock(self):
        with tempfile.TemporaryDirectory() as raw:
            source, destination = Path(raw) / 'source.pdf', Path(raw) / 'copy.pdf'
            source.write_bytes(b'pdf')
            calls = {'count': 0}
            def copy(src, dst):
                calls['count'] += 1
                if calls['count'] == 1:
                    raise OSError(11, 'Resource deadlock avoided')
                Path(dst).write_bytes(Path(src).read_bytes())
            with patch('sonalore_app.course_file_conversion.shutil.copyfile', side_effect=copy):
                _copy_file_retry(source, destination)
            self.assertEqual(destination.read_bytes(), b'pdf')
            self.assertEqual(calls['count'], 2)

    def test_progress_reports_current_window_without_fabricating_total(self):
        first = 'Hybrid processing window 1/2: pages 1-1/2\nOCR-rec Predict: 100%'
        self.assertIsNone(_mineru_progress(first)[1])
        second = first + '\nHybrid processing window 2/2: pages 2-2/2\n'
        self.assertNotIn('100%', _mineru_progress(second)[0])
        finished = _mineru_progress(second + 'OCR-rec Predict: 100%')
        self.assertIsNone(finished[1])
        self.assertIn('第 2–2 页', finished[0])

    def test_progress_keeps_actual_phase_counts_and_resets_between_stages(self):
        text = ('Hybrid processing window 1/2: pages 1-8/10\n'
                '\x1b[32m[worker] OCR-det Predict: 50%|xx| 12/24 [00:03<00:03, 4it/s]\x1b[0m')
        label, total = _mineru_progress(text)
        self.assertIsNone(total)
        for part in ('文字区域检测', '50%', '12/24', '第 1–8 页/10', '已用 00:03'):
            self.assertIn(part, label)
        self.assertNotIn('约处理到', label)
        label, _ = _mineru_progress(text + '\nQWENASR_STAGE pdf.text_fill\n')
        self.assertIn('回填原文', label)
        self.assertNotIn('50%', label)


    def test_all_tiers_round_trip_and_invalid_values_preserve_saved_file(self):
        with tempfile.TemporaryDirectory() as raw:
            store = MinerUSettings(Path(raw) / 'settings.json')
            self.assertEqual(store.read(), DEFAULT_MINERU_SETTINGS)
            for tier in ('auto', 'flash', 'basic', 'standard', 'advanced'):
                settings = store.save({'tier': tier, 'ocr_mode': 'ocr', 'processing_window_size': 8})
                self.assertEqual(MinerUSettings(store.path).read(), settings)
            before = store.path.read_bytes()
            for invalid in ({'tier': 'ultra'}, {'vlm_concurrency': 0}, {'vlm_concurrency': True},
                            {'image_analysis': 'false'}, {'processing_window_size': 1.5}, {'remote': True}):
                with self.assertRaises(ValueError): store.save(invalid)
                self.assertEqual(store.path.read_bytes(), before)
            if os.name == 'posix':  # Windows has no POSIX permission bits
                self.assertEqual(store.path.stat().st_mode & 0o777, 0o600)

    def test_corrupt_configuration_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'settings.json'
            path.write_text('{broken')
            with self.assertRaises(ValueError): MinerUSettings(path).read()
            self.assertEqual(path.read_text(), '{broken')

    def test_runtime_version_is_read_without_loading_models(self):
        with tempfile.TemporaryDirectory() as raw:
            environment = Path(raw)
            binary = environment / 'bin/mineru-kit'
            binary.parent.mkdir(); binary.touch()
            (environment / 'lib/python3.12/site-packages/mineru-4.0.10.dist-info').mkdir(parents=True)
            self.assertEqual(runtime_info(binary)['version'], '4.0.10')
            self.assertTrue(runtime_info(binary)['compatible'])
            self.assertFalse(runtime_info(None)['compatible'])

    def test_windows_trampoline_exe_and_uv_tool_venv_version_and_python_discovery(self):
        from sonalore_app.mineru_settings import find_mineru_python
        from sonalore_app import course_file_conversion
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            trampoline = root / '.local/bin/mineru-kit.exe'
            trampoline.parent.mkdir(parents=True)
            # PE-like non-UTF8 bytes must never raise UnicodeDecodeError
            trampoline.write_bytes(b'MZ\x90\x00\xff\xfe\x00\x00')
            uv_tool_dir = root / 'uv_tools'
            venv_python = uv_tool_dir / 'mineru/Scripts/python.exe'
            venv_python.parent.mkdir(parents=True)
            venv_python.write_bytes(b'MZ\x90\x00')
            (uv_tool_dir / 'mineru/Lib/site-packages/mineru-4.0.10.dist-info').mkdir(parents=True)
            with patch.dict('os.environ', {'UV_TOOL_DIR': str(uv_tool_dir)}):
                self.assertEqual(find_mineru_python(trampoline), venv_python)
                info = runtime_info(trampoline)
                self.assertEqual(info['version'], '4.0.10')
                self.assertTrue(info['compatible'])
            # CLI --version fallback when dist-info is absent
            fake_proc = type('Proc', (), {'returncode': 0, 'stdout': 'MinerU version: 4.0.10\n', 'stderr': ''})()
            with patch.dict('os.environ', {'UV_TOOL_DIR': str(root / 'empty')}), \
                 patch('sonalore_app.mineru_settings._uv_tool_mineru_roots', return_value=[]), \
                 patch('sonalore_app.mineru_settings.subprocess.run', return_value=fake_proc):
                info2 = runtime_info(trampoline)
                self.assertEqual(info2['version'], '4.0.10')
                self.assertTrue(info2['compatible'])
                fake_proc.returncode = 1
                fake_proc.stderr = "requires version 4.0.10"
                self.assertFalse(runtime_info(trampoline)['compatible'])
            # Windows LibreOffice discovery checks ProgramFiles\LibreOffice\program\soffice.exe
            pf = root / 'ProgramFiles'
            soffice = pf / 'LibreOffice/program/soffice.exe'
            soffice.parent.mkdir(parents=True)
            soffice.write_bytes(b'MZ')
            soffice.chmod(0o755)
            with patch.object(course_file_conversion, 'WINDOWS', True), \
                 patch.dict('os.environ', {'ProgramFiles': str(pf), 'SONALORE_SOFFICE': ''}), \
                 patch.object(course_file_conversion.shutil, 'which', return_value=None):
                self.assertEqual(course_file_conversion.office_binary(), str(soffice))


    @unittest.skipUnless(os.name == 'posix', 'POSIX virtualenv symlinks')
    def test_version_uses_virtualenv_not_symlink_target(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            binary = root / 'bin/mineru-kit'
            binary.parent.mkdir()
            python = root / 'venv/bin/python'
            python.parent.mkdir(parents=True)
            python.symlink_to(os.sys.executable)
            binary.write_text(f'#!{python}\n')
            (root / 'venv/lib/python3.12/site-packages/mineru-4.0.10.dist-info').mkdir(parents=True)
            with patch('sonalore_app.mineru_settings.subprocess.run') as cli:
                self.assertEqual(runtime_info(binary)['version'], '4.0.10')
                cli.assert_not_called()


class JobSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_queued_job_and_retry_keep_frozen_profile(self):
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / 'sample.pdf'; source.write_bytes(b'%PDF-test')
            jobs = PDFJobs(asyncio.Lock())
            old = normalize_mineru_settings({'tier': 'basic'})
            new = normalize_mineru_settings({'tier': 'advanced'})
            with patch.object(jobs, 'save'), patch.object(jobs, 'schedule'), \
                 patch('sonalore_app.pdf_jobs.find_mineru_binary', return_value=Path('/fake/mineru-kit')), \
                 patch('sonalore_app.pdf_jobs.mineru_settings.read', return_value=old):
                result = jobs.start([str(source)])
                self.assertEqual(result['mineru_settings'], old)
            job = jobs.jobs[result['id']]
            output = Path(raw) / 'sample(AI).pdf'
            output.write_bytes(b'%PDF-generated')
            with patch.object(jobs, 'save'), \
                 patch('sonalore_app.pdf_jobs.conversion_worker', new_callable=AsyncMock, return_value=output) as worker, \
                 patch('sonalore_app.pdf_jobs.mineru_settings.read', return_value=new):
                await jobs.run(job, __import__('threading').Event())
                self.assertEqual(worker.call_args.kwargs['settings'], old)
            output.unlink()
            job['files'][0]['status'] = 'error'
            job['status'] = 'failed'
            with patch.object(jobs, 'save'), patch.object(jobs, 'schedule'), \
                 patch('sonalore_app.pdf_jobs.mineru_settings.read', return_value=new):
                updated = jobs.action(job['id'], 'retry')
            self.assertEqual(updated['mineru_settings'], old)

    async def test_course_result_reuses_same_parameters_but_reparses_changed_profile(self):
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / 'source.pdf'; source.write_bytes(b'%PDF-source')
            output = Path(raw) / 'output.pdf'; output.write_bytes(b'%PDF-output')
            old = normalize_mineru_settings({'tier': 'basic'})
            new = normalize_mineru_settings({'tier': 'advanced'})
            item = {'id': 'file', 'conversion': {'status': 'completed', 'engine': ENGINE,
                    'sha256': digest_file(output), 'output_sha256': digest_file(output), 'source_sha256': digest_file(source),
                    'runtime_fingerprint': 'verified-local-fixture', 'mineru_settings': old}}
            api = CourseFileAPI.__new__(CourseFileAPI)
            api.lock = asyncio.Lock(); api.tasks = {}; api.controls = {}; api.store = Mock()
            api.store.file.side_effect = lambda category, ident, *variant: (item, output if variant else source)
            api.store.get.return_value = (item, Path(raw))
            api.run_conversion = AsyncMock()
            with patch('sonalore_app.course_file_routes.mineru_settings.read', return_value=old), patch('sonalore_app.inference_providers.runtime_fingerprint', return_value='verified-local-fixture'):
                reused = await api.start_conversion('course', 'file')
            self.assertTrue(reused['reused']); api.run_conversion.assert_not_awaited()
            with patch('sonalore_app.course_file_routes.mineru_settings.read', return_value=new):
                created = await api.start_conversion('course', 'file')
                await api.tasks[('course', 'file')]
            self.assertNotIn('reused', created)
            self.assertEqual(item['conversion']['mineru_settings'], new)
            api.run_conversion.assert_awaited_once()

    def test_office_conversion_uses_short_temp_profile_and_backup_excludes_convert_dirs(self):
        from sonalore_app import course_file_conversion as cfc
        from sonalore_app.library_backup import BackupSource, inventory
        from sonalore_app.media_retention import disposable_name

        self.assertFalse(disposable_name('.convert-g4z68_9r'))
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            stale = root / 'PDF' / '.convert-leftover' / 'office-profile' / 'lu.tmp'
            stale.parent.mkdir(parents=True)
            stale.write_bytes(b'tmp')
            keep = root / 'PDF' / 'slides(AI).pdf'
            keep.write_bytes(b'%PDF-1.4')
            (root / '.convert-notes.txt').touch()
            (root / '.convert-archive').mkdir()
            (root / '.convert-archive/notes.txt').touch()
            (root / '.convert-work').mkdir()
            (root / '.convert-work/.sonalore-conversion').touch()
            names = [name for _, name, _ in inventory([BackupSource(root, '资料库')])]
            self.assertIn('资料库/PDF/slides(AI).pdf', names)
            self.assertIn('资料库/.convert-notes.txt', names)
            self.assertIn('资料库/.convert-archive/notes.txt', names)
            self.assertFalse(any('.convert-leftover' in name or '.convert-work' in name for name in names))

            source = root / 'deck.pptx'
            source.write_bytes(b'pptx')
            dest = root / 'PDF' / 'deck(AI).pdf'
            seen_cmds = []

            def fake_run(cmd, _log, **_kwargs):
                seen_cmds.append(cmd)
                outdir = Path(cmd[cmd.index('--outdir') + 1])
                (outdir / 'deck.pdf').write_bytes(b'%PDF-1.4')

            def fake_ai(base, **_kwargs):
                out = base.with_name('deck(AI).pdf')
                out.write_bytes(b'%PDF-ai')
                return out

            with patch.object(cfc, 'find_mineru_binary', return_value=Path('/bin/mineru')), \
                 patch.object(cfc, 'office_binary', return_value='/bin/soffice'), \
                 patch.object(cfc, '_run_checked', side_effect=fake_run), \
                 patch.object(cfc, 'convert_pdf_to_ai', side_effect=fake_ai), \
                 patch.object(cfc, 'pdf_operation', side_effect=lambda op, **kw: 1 if op == 'validate' else {'pages': 1, 'text_chars': 10, 'uncertain_pages': []}):
                result = cfc.convert(source, dest)
            self.assertEqual(result['pages'], 1)
            self.assertTrue(dest.is_file())
            self.assertEqual(len(seen_cmds), 1)
            profile_arg = next(a for a in seen_cmds[0] if a.startswith('-env:UserInstallation='))
            self.assertNotIn(str(dest.parent), profile_arg)
            self.assertIn('sl-lo-', profile_arg)


if __name__ == '__main__': unittest.main()
