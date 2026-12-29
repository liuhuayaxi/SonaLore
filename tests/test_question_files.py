import hashlib
import tempfile
import unittest
from pathlib import Path

from sonalore_app import question_files as files
from tests.test_homework import pdf, png, sha

HOMEWORK = '''---
bank: homework
course: 物理光学
chapter: 第7章 光的偏振
---

## 7.1

一束自然光以 $30^\\circ$ 入射，选哪一项？

A. 甲
B. 乙

![教材图 7.1.png](figs/a.png)

### 解析

选 **B**。

```asm
## 这不是题号
MOV AX, 1
```

![解答图 · 光路](figs/b.png)

## 7.2

第二题

### 解析

略去推导，得 $n=1$。
'''
PAPER = '''---
bank: papers
course: 物理光学
chapter: 期末 A 卷
pdf: 卷.pdf
first_page: 2
---

## 二.1 · 光程差

<!-- page: 2 -->

题

### 解析

解

## 一.1

<!-- page: 3 / 9 -->

题

### 解析

解
'''


class QuestionFileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / 'figs').mkdir()
        for name in 'ab':
            (self.home / 'figs' / f'{name}.png').write_bytes(png(name))
        (self.home / '卷.pdf').write_bytes(pdf(3))

    def parse(self, text):
        path = self.home / 'q.md'
        path.write_text(text)
        return files.parse(path)

    def saved(self, plan):
        """The rows as the library lists them after saving."""
        kinds = {sha(png(name)): 'image/png' for name in 'ab'}
        return [{**{k: v for k, v in change.items() if v is not None}, 'revision': 1, 'attachments': [
            {**asset, 'file': asset['sha256'][:32] + '.png', 'type': kinds[asset['sha256']]} for asset in change['attachments']]} for change in plan.changes]

    def test_a_chapter_becomes_questions(self):
        batch = self.parse(HOMEWORK)
        self.assertEqual(files.check(batch), ([], []))
        plan = files.plan(batch, [])
        first, second = plan.changes
        self.assertEqual((plan.added, first['bank'], first['revision'], first['publish']), (['7.1', '7.2'], 'homework-bank', 0, True))
        self.assertIn('A. 甲  \nB. 乙', first['statement'], 'options stay on lines of their own')
        self.assertIn('## 这不是题号', first['solution'])
        self.assertNotIn('![', first['statement'] + first['solution'])
        self.assertEqual([(a['sha256'], a['name'], a['role']) for a in first['attachments']],
                         [(sha(png('a')), '教材图 7.1', 'statement'), (sha(png('b')), '解答图 · 光路', 'solution')])
        self.assertEqual(set(plan.files), {sha(png('a')), sha(png('b'))})
        self.assertEqual(first['id'], hashlib.md5('homework|物理光学|第7章 光的偏振|7.1'.encode()).hexdigest())
        self.assertEqual(second['attachments'], [])

    def test_only_what_the_file_changes_is_sent(self):
        rows = self.saved(files.plan(self.parse(HOMEWORK), []))
        plan = files.plan(self.parse(HOMEWORK), rows)
        self.assertEqual((plan.changes, plan.files, plan.unchanged), ([], {}, ['7.1', '7.2']))
        rows[1]['attachments'].append({'file': 'c' * 32 + '.pdf', 'name': '原题.pdf', 'type': 'application/pdf', 'sha256': 'c' * 64})
        plan = files.plan(self.parse(HOMEWORK.replace('第二题', '改过的题')), rows)
        self.assertEqual((plan.updated, plan.files), ([('7.2', ['题干'])], {}))
        self.assertEqual(plan.changes[0]['revision'], 1)
        self.assertEqual(plan.changes[0]['attachments'][0]['file'], 'c' * 32 + '.pdf', 'the sheet in the workbench is kept')
        only = HOMEWORK[:HOMEWORK.index('## 7.2')]
        self.assertEqual(files.plan(self.parse(only), rows).left, ['7.2'])
        plan = files.plan(self.parse(only), rows, replace=True)
        self.assertEqual((plan.removed, [change.get('delete') for change in plan.changes]), (['7.2'], [True]))
        draft = files.plan(self.parse(HOMEWORK), rows, publish=False)
        self.assertEqual(draft.updated, [('7.1', ['发布']), ('7.2', ['发布'])])

    def test_a_paper_has_an_order_and_pages(self):
        batch = self.parse(PAPER)
        self.assertEqual(files.check(batch), ([], []))
        plan = files.plan(batch, [])
        original = sha((self.home / '卷.pdf').read_bytes())
        self.assertEqual([(c['position'], c['source']['page'], c['source']['printedPage']) for c in plan.changes], [(1, 2, 1), (2, 3, 9)])
        self.assertEqual(set(plan.files), {original})
        self.assertEqual(plan.changes[0]['id'], hashlib.md5('past-paper|物理光学|期末 A 卷|二.1'.encode()).hexdigest())
        # The words after the dot may change, and the PDF is not needed a second time.
        rows = self.saved(plan)
        again = PAPER.replace('光程差', '光程').replace('pdf: 卷.pdf\nfirst_page: 2\n', '')
        plan = files.plan(self.parse(again), rows)
        self.assertEqual((plan.updated, plan.files), ([('二.1 · 光程', ['题号'])], {}))
        self.assertEqual(plan.changes[0]['id'], rows[0]['id'])

    def test_what_is_wrong_is_said_at_once(self):
        with self.assertRaises(files.Invalid) as caught:
            self.parse('---\nbank: x\ncourse: 物理光学\n---\n\n题\n')
        self.assertEqual(len(caught.exception.problems), 3)
        text = HOMEWORK.replace('figs/b.png', 'figs/none.png').replace('略去推导，得 $n=1$。', '').replace('第二题', '见 [题](/api/homework/1.pdf) TODO').replace('教材图 7.1.png', '解答图')
        problems, notes = files.check(self.parse(text))
        for words in ('找不到图片 figs/none.png', '没有解析', '链接指向本机或 PDF', '没写完的内容“TODO”'):
            self.assertTrue(any(words in problem for problem in problems), (words, problems))
        self.assertTrue(any('看题时就会看到答案' in note for note in notes) and any('没有题目用到的图片：b.png' in note for note in notes), notes)

    def test_a_chapter_can_be_taken_out_and_put_back(self):
        for text, bank in ((HOMEWORK, 'homework'), (PAPER, 'papers')):
            rows = self.saved(files.plan(self.parse(text), []))
            content = {sha(png(name)): png(name) for name in 'ab'}
            file = files.export(bank, rows, self.home / bank, lambda row, asset: content[asset['sha256']])
            batch = files.parse(file)
            self.assertEqual(files.check(batch), ([], []))
            plan = files.plan(batch, rows)
            self.assertEqual((plan.changes, plan.left), ([], []))


if __name__ == '__main__':
    unittest.main()
