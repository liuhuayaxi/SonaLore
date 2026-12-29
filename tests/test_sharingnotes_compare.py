import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sonalore_app import homework
from sonalore_app.sharingnotes_compare import compare
from sonalore_app.sharingnotes_export import export_note
from sonalore_app.sharingnotes_mock_api import MockPublishAPI
from sonalore_app.sharingnotes_publish import PublishError, Publisher, PublishState
from sonalore_app.sharingnotes_questions import publish_questions
from tests.test_sharingnotes_publish import COURSE, session


class Site(MockPublishAPI):
    """The mock, and what the site serves under /data."""

    def __init__(self, data):
        super().__init__()
        self.data = data

    def _handle(self, method, path, body, content_type):
        if path.startswith('/data/'):
            return (200, copy.deepcopy(self.data[path[6:]])) if path[6:] in self.data else (404, {})
        return super()._handle(method, path, body, content_type)


class CompareTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = SimpleNamespace(storage_root=Path(folder.name) / 'library', categories=[COURSE])
        self.sessions = [session(id=ident, title=title, ai_note_summary={'summary': '## 一\n正文', 'abstract': '摘要', 'source_map': {}})
                         for ident, title in (('rec-1', '第一课'), ('rec-2', '第二课'))]
        notes = [export_note(value) for value in self.sessions]
        self.deck = {'id': 'm1', 'course': COURSE, 'title': '课件一', 'sha256': 'a' * 64}
        self.spare = {'id': 'm2', 'course': COURSE, 'title': '课件二', 'sha256': 'b' * 64}
        self.sections = [{'heading': '一', 'targets': [{'pdf': 'm1'}]}]
        self.api = Site({
            'catalog.json': {'notes': [note['catalogEntry'] for note in notes]},
            'publish-manifest.json': {'images': []},
            'page-links.json': {'notes': {note['note']['id']: {'sections': self.sections} for note in notes}},
            'resources.json': {'pdfs': [self.deck, self.spare]},
            **{note['catalogEntry']['file']: note['note'] for note in notes}})
        self.note = notes[0]
        homework.save(self.settings, [{'id': 'c' * 32, 'course': COURSE, 'chapter': '第1章', 'number': '1.1', 'statement': '题', 'solution': '解', 'publish': True}], {})
        publish_questions(Publisher(self.api, ['*'], PublishState(Path(folder.name) / 'state.json')), self.settings)

    def run_compare(self, **more):
        class Courseware:
            def __call__(inner, exported, value):
                return {'materials': [self.deck], 'page_links': {'sections': self.sections}}

            def materials(inner, course):
                return [(self.spare, None)]
        found = compare(self.api, self.settings, more.get('sessions', self.sessions), {'*'}, Courseware(), more.get('deleted', ()), {COURSE})
        return {name: part['differences'] for name, part in found.items() if part['differences']}

    def test_nothing_to_say_about_two_equal_copies(self):
        self.assertEqual(self.run_compare(), {})

    def test_every_kind_of_difference_is_named(self):
        ident, file = self.note['note']['id'], self.note['catalogEntry']['file']
        self.api.data[file]['markdown'] += '\n别处改过'
        self.api.data['publish-manifest.json']['images'] = [{'sha256': 'e' * 64}]
        self.api.data['resources.json']['pdfs'] = [{**self.deck, 'sha256': 'f' * 64}]
        del self.api.data['page-links.json']['notes'][ident]
        self.api.banks['homework-bank']['text'] = self.api.banks['homework-bank']['text'].replace('解'.encode(), '错'.encode())
        found = self.run_compare()
        self.assertEqual(found['笔记'], [f'内容不同：{COURSE} · 第一课', '只在线上：配图 ' + 'e' * 12, f'只在本地：{COURSE} · 第一课 的课件页对应'])
        self.assertEqual(found['课件'], [f'只在本地：{COURSE} · 课件二（m2）', f'内容不同：{COURSE} · 课件一（m1）'])
        self.assertEqual(found['课后作业'], [f'内容不同：{COURSE} · 第1章 · 1.1'])

    def test_a_note_taken_offline_is_no_difference_but_a_lost_one_is(self):
        ident = self.note['note']['id']
        self.api.data['catalog.json']['notes'].pop(0)
        del self.api.data['page-links.json']['notes'][ident]
        self.assertEqual(self.run_compare(deleted={ident}), {})
        self.assertIn(f'只在本地：{COURSE} · 第一课', self.run_compare()['笔记'])
        self.assertIn(f'只在线上：{COURSE} · 第二课', self.run_compare(sessions=self.sessions[:1])['笔记'])

    def test_a_site_that_cannot_be_read_is_an_error(self):
        del self.api.data['resources.json']
        with self.assertRaises(PublishError):
            self.run_compare()


if __name__ == '__main__':
    unittest.main()
