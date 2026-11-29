const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const code = fs.readFileSync(path.join(__dirname, '../static/js/notifications.js'), 'utf8');
const mod = import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
function harness(createNotifier, enabled = true) {
  const shown = [], timers = []; let t = 1000000;
  const n = createNotifier({isEnabled: () => enabled, show: x => shown.push(x), now: () => t, setTimer: (fn, ms) => timers.push({fn, ms})});
  return {n, shown, timers, advance: ms => { t += ms; }};
}
test('first event shows immediately, later ones within 60s coalesce into one', async () => {
  const {createNotifier} = await mod; const h = harness(createNotifier);
  h.n.push('import_done'); assert.deepEqual(h.shown, ['智慧课堂课次导入完成']);
  h.advance(10000); h.n.push('note_pushed'); h.n.push('task_failed');
  assert.equal(h.shown.length, 1); assert.equal(h.timers.length, 1); assert.equal(h.timers[0].ms, 50000);
  h.advance(50000); h.timers[0].fn();
  assert.equal(h.shown.length, 2); assert.match(h.shown[1], /^2 项更新/);
  assert.doesNotMatch(h.shown.join(''), /undefined/);
});
test('disabled notifier and unknown kinds never show', async () => {
  const {createNotifier} = await mod; const off = harness(createNotifier, false);
  off.n.push('import_done'); assert.equal(off.shown.length, 0);
  const on = harness(createNotifier); on.n.push('bogus'); assert.equal(on.shown.length, 0);
});
test('observers seed on first look and fire only for new transitions', async () => {
  const {createNotifier} = await mod; const h = harness(createNotifier);
  const done = id => ({id, ideashell_auto_push: {status: 'completed'}});
  h.n.observeRecords([done('a'), {id: 'b'}]); assert.equal(h.shown.length, 0);
  h.n.observeRecords([done('a'), done('b'), done('c')]); assert.deepEqual(h.shown, ['笔记已生成并推送到 IdeaShell']);
  h.advance(61000);
  h.n.observeTasks([{id: 1, status: 'failed'}]); h.n.observeTasks([{id: 1, status: 'failed'}, {id: 2, status: 'failed'}]);
  assert.equal(h.shown.length, 2);
});
test('a quiet push of a user edit never raises the generated-note notification', async () => {
  const {createNotifier} = await mod; const h = harness(createNotifier);
  const edit = status => ({id: 'a', ideashell_auto_push: {kind: 'edit', status}});
  h.n.observeRecords([edit('queued')]); h.n.observeRecords([edit('running')]); h.n.observeRecords([edit('completed')]);
  assert.equal(h.shown.length, 0);
  h.n.observeRecords([{id: 'a', ideashell_auto_push: {status: 'queued'}}]);
  h.n.observeRecords([{id: 'a', ideashell_auto_push: {status: 'completed'}}]);
  assert.deepEqual(h.shown, ['笔记已生成并推送到 IdeaShell']);
});
test('yuketang login expiry notifies only on transition', async () => {
  const {createNotifier} = await mod; const h = harness(createNotifier);
  h.n.observeYuketang({auto_sync: {login_pending: []}, job: {}});
  h.n.observeYuketang({auto_sync: {login_pending: ['x']}, job: {}});
  h.n.observeYuketang({auto_sync: {login_pending: ['x']}, job: {}});
  assert.equal(h.shown.length, 1);
});
