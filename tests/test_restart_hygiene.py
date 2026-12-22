import tests.isolation  # noqa: F401
import io
import logging.config
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sonalore_app import service_control, log_setup


class ServiceHygieneTests(unittest.TestCase):
    def test_grace_covers_uvicorn_graceful_timeout(self):
        import inspect
        default = inspect.signature(service_control.terminate_processes).parameters['grace_seconds'].default
        self.assertGreaterEqual(default, service_control.GRACEFUL_SHUTDOWN_SECONDS + 2)

    def test_log_rotation_keeps_two_generations(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'server.log'
            log.write_text('a' * 20)
            self.assertFalse(service_control.rotate_log(log, limit=100))
            for text in ('b' * 200, 'c' * 200, 'd' * 200):
                log.write_text(text)
                self.assertTrue(service_control.rotate_log(log, limit=100))
            self.assertFalse(log.exists())
            self.assertEqual(Path(str(log) + '.1').read_text()[0], 'd')
            self.assertEqual(Path(str(log) + '.2').read_text()[0], 'c')
            self.assertFalse(Path(str(log) + '.3').exists())

    def test_prints_and_uvicorn_lines_are_timestamped(self):
        sink = io.StringIO()
        stream = log_setup.TimestampedStream(sink)
        stream.write('hello\nworld')
        stream.write(' more\n')
        lines = sink.getvalue().splitlines()
        self.assertTrue(all(re.match(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ', line) for line in lines))
        self.assertEqual(len(lines), 2)
        config = log_setup.log_config()
        self.assertTrue(all(f['fmt'].startswith('%(asctime)s ') for f in config['formatters'].values()))
        self.assertTrue(
            all(h['class'] == 'sonalore_app.log_setup.RotatingStreamHandler' for h in config['handlers'].values())
        )

    def test_runtime_rotation_caps_size_and_keeps_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'server.log'
            script = (
                "import logging, logging.config, sys\n"
                "from pathlib import Path\n"
                "from sonalore_app import log_setup\n"
                f"rotator = log_setup.configure_runtime_rotation(Path({str(log)!r}), limit=400, backups=2)\n"
                "rotator.check_every_bytes = 1\n"
                "logging.config.dictConfig(log_setup.log_config())\n"
                "log_setup.install_print_timestamps()\n"
                "logger = logging.getLogger('uvicorn.error')\n"
                "for i in range(40):\n"
                "    print(f'print-line-{i:02d}-' + 'x' * 40, flush=True)\n"
                "    logger.info('uvicorn-line-%02d-%s', i, 'y' * 40)\n"
            )
            with log.open('ab') as sink:
                result = subprocess.run(
                    [sys.executable, '-c', script],
                    stdout=sink,
                    stderr=subprocess.STDOUT,
                    check=True,
                )
            self.assertEqual(result.returncode, 0)
            self.assertTrue(log.exists())
            self.assertTrue(Path(str(log) + '.1').exists())
            self.assertTrue(Path(str(log) + '.2').exists())
            self.assertFalse(Path(str(log) + '.3').exists())
            # Each file stays bounded near the 400-byte limit.
            for candidate in (log, Path(str(log) + '.1'), Path(str(log) + '.2')):
                self.assertLess(candidate.stat().st_size, 1200)
                lines = candidate.read_text(encoding='utf-8').splitlines()
                # The active log is empty when the very last line triggered a rotation.
                if candidate != log:
                    self.assertTrue(lines)
                self.assertNotIn(b'\0', candidate.read_bytes())
                self.assertTrue(all(re.match(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ', line) for line in lines))

    def test_copytruncate_rewinds_handles_without_append_mode(self):
        # Windows children inherit the log handle without O_APPEND.
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'server.log'
            fd = os.open(log, os.O_WRONLY | os.O_CREAT | getattr(os, 'O_BINARY', 0))
            try:
                os.write(fd, b'old\n' * 100)
                self.assertTrue(log_setup._rotate_copytruncate(log, 2, (fd,)))
                os.write(fd, b'new\n')
            finally:
                os.close(fd)
            self.assertEqual(log.read_bytes(), b'new\n')
            self.assertEqual(Path(str(log) + '.1').read_bytes(), b'old\n' * 100)

    def test_rotation_is_reported_only_after_a_complete_line(self):
        sizes = []
        stream = log_setup.TimestampedStream(io.StringIO(), on_write=sizes.append)
        stream.write('hello')
        self.assertEqual(sizes, [])
        stream.write('\n')
        self.assertEqual(sizes, [len(stream.getvalue())])

    def test_copytruncate_fallback_preserves_generations(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'server.log'
            log.write_text('first-generation\n')
            self.assertTrue(log_setup._rotate_copytruncate(log, backups=2))
            self.assertEqual(log.stat().st_size, 0)
            self.assertEqual(Path(str(log) + '.1').read_text(), 'first-generation\n')
            log.write_text('second-generation\n')
            self.assertTrue(log_setup._rotate_copytruncate(log, backups=2))
            self.assertEqual(log.stat().st_size, 0)
            self.assertEqual(Path(str(log) + '.1').read_text(), 'second-generation\n')
            self.assertEqual(Path(str(log) + '.2').read_text(), 'first-generation\n')


if __name__ == '__main__':
    unittest.main()
