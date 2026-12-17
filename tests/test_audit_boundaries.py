"""Regression tests for portable backup paths and bounded attachment reads."""
from tests import isolation  # noqa: F401

import io
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

from sonalore_app.backup_targets import DriveError, LocalDirTarget, _validate_relative_item_path
from sonalore_app.ideashell_attachments import audio_file_metadata
from sonalore_app.ideashell_note_assets import _attachment


class BackupPathBoundaryTests(unittest.TestCase):
    def test_windows_paths_are_rejected_on_every_host(self):
        for value in (r'..\outside.txt', r'nested\..\outside.txt', r'C:\outside.txt',
                      'C:/outside.txt', r'\outside.txt', r'\\server\share\file',
                      'file.txt:stream', 'NUL', 'CON.txt', 'COM1.log', 'dir/aux.pdf',
                      'dir/../file', '/absolute', '.', 'dir/./file', 'dir//file',
                      'dir/file.', 'dir/file ', 'bad\x00name', 'bad\x1fname', ''):
            with self.subTest(value=value), self.assertRaises(DriveError):
                _validate_relative_item_path(value)

    def test_accepted_paths_remain_inside_a_windows_backup_root(self):
        base = PureWindowsPath('D:/Backups')
        for value in ('course/recording.flac', 'notes/week 1.md', '\u8d44\u6599/\u7b14\u8bb0.json'):
            parts = _validate_relative_item_path(value).parts
            self.assertTrue(base.joinpath(*parts).is_relative_to(base))

    def test_rejected_upload_cannot_create_a_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'backups'
            backend = LocalDirTarget({'target_dir': str(target)},
                                      storage_root=root / 'library', private_root=root / 'private')
            for value in (r'..\outside.txt', 'C:/outside.txt', 'file:stream'):
                with self.assertRaises(DriveError):
                    backend._dest_path(value)
            self.assertFalse(target.exists())


class AttachmentReadBoundaryTests(unittest.TestCase):
    def test_audio_reads_at_most_limit_plus_one(self):
        stream = io.BytesIO(b'x' * 20)
        class File:
            name = 'audio.mp3'
            def open(self, mode):
                self.mode = mode
                return stream
        path = File()
        original_read = stream.read
        with patch.object(stream, 'read', wraps=original_read) as read, \
             patch('sonalore_app.ideashell_attachments.Path', return_value=path), \
             patch('sonalore_app.ideashell_attachments.MAX_AUDIO_BYTES', 8):
            with self.assertRaises(ValueError):
                audio_file_metadata('unused')
            read.assert_called_once_with(9)

    def test_image_growth_after_stat_is_still_bounded(self):
        stream = io.BytesIO(b'x' * 20)
        class File:
            def stat(self):
                return type('Stat', (), {'st_size': 1})()
            def open(self, mode):
                return stream
        original_read = stream.read
        with patch.object(stream, 'read', wraps=original_read) as read:
            with self.assertRaises(ValueError):
                _attachment(File(), 'image.png', 8)
            read.assert_called_once_with(9)

    def test_valid_and_empty_audio_keep_existing_behavior(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'audio.mp3'
            path.write_bytes(b'valid audio')
            item = audio_file_metadata(path)
            self.assertEqual(item['bytes'], 11)
            self.assertEqual(item['data'], b'valid audio')
            path.write_bytes(b'')
            with self.assertRaises(ValueError):
                audio_file_metadata(path)


if __name__ == '__main__':
    unittest.main()
