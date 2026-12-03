const test = require('node:test');
const assert = require('node:assert/strict');

test('a note comparison preserves Markdown lines and names the section of the first edit', async () => {
  const {compareNoteDiff} = await import('../static/js/note-versions.js');
  const summary = [
    '## 推导',
    '~~~text',
    '# 代码中的假标题',
    '~~~',
    '$x=2$',
    '## 下一节',
  ].join('\n');
  const diff = [
    '--- 历史版本', '+++ 当前版本', '@@ -4,3 +4,3 @@',
    ' ~~~', '-$x=1$', '+$x=2$', ' ## 下一节',
  ].join('\n');
  const [group] = compareNoteDiff(diff, summary);
  assert.equal(group.section, '推导');
  assert.equal(group.changeLine, 5);
  assert.deepEqual(group.before, ['~~~', '$x=1$', '## 下一节']);
  assert.deepEqual(group.after, ['~~~', '$x=2$', '## 下一节']);
  assert.deepEqual([group.removed, group.added], [1, 1]);
});

test('whole-section additions and removals keep Markdown bullets and rules', async () => {
  const {compareNoteDiff} = await import('../static/js/note-versions.js');
  const [add, remove] = compareNoteDiff([
    '--- 历史版本', '+++ 当前版本', '@@ -0,0 +1,2 @@',
    '+- 第一项', '+---', '@@ -15 +14,0 @@', '----',
  ].join('\n'), '# 课堂笔记');
  assert.deepEqual(add.changedAfter, ['- 第一项', '---']);
  assert.deepEqual(add.before, []);
  assert.deepEqual(remove.changedBefore, ['---']);
  assert.deepEqual(remove.after, []);
});
