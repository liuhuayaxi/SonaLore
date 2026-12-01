import tests.isolation  # noqa: F401
import io
import logging.config
import os
import re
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


if __name__ == '__main__':
    unittest.main()
