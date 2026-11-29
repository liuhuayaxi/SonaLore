const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const code = fs.readFileSync(path.join(__dirname, '../static/js/task-center-view.js'), 'utf8');
const modulePromise = import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
const task = (id, status, actions = ['continue', 'retry'], extra = {}) => ({id, status, actions, ...extra});

test('全部继续 only targets interrupted or failed steps, never paused or cancelled', async () => {
  const {resumeAllTargets} = await modulePromise;
  const result = resumeAllTargets([task('a', 'interrupted'), task('b', 'failed'), task('c', 'paused'), task('d', 'cancelled'),
    task('e', 'running', ['pause']), task('f', 'failed', ['retry']), task('g', 'interrupted', ['continue'], {is_context: true})]);
  assert.deepEqual(result.map(item => item.id), ['a', 'b']);
});

test('Retry-After is clamped to a sane wait', async () => {
  const {retryAfterMs} = await modulePromise;
  assert.equal(retryAfterMs('3'), 3000);
  assert.equal(retryAfterMs('0'), 3000);
  assert.equal(retryAfterMs('999'), 15000);
  assert.equal(retryAfterMs(null), 3000);
});

test('task center page wires the resume-all button and 409 retry', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/tasks.html'), 'utf8');
  const source = fs.readFileSync(path.join(__dirname, '../static/js/tasks.js'), 'utf8');
  assert.match(html, /id="resumeAll"/);
  assert.match(source, /Retry-After/);
  assert.match(source, /已自动继续/);
});
