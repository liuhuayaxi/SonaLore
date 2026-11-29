const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/js/ideashell-push-status.js'), 'utf8').replace(/^export /gm, '');
const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const ctx = {};
vm.createContext(ctx);
vm.runInContext(source + '\nthis.api = {autoPushLabel, ideashellConnected, createEditAutoPushToggle, quietText};', ctx);
const {autoPushLabel, ideashellConnected, createEditAutoPushToggle} = ctx.api;
const test = require('node:test');

test('pending quiet push shows the quiet period and its local due time', () => {
  const now = new Date(2026, 10, 29, 9, 0).getTime();
  const due = new Date(2026, 10, 29, 9, 30).getTime() / 1000;
  const record = {ideashell_auto_push: {kind: 'edit', status: 'queued', due_at: due, quiet_seconds: 1800}};
  assert.equal(autoPushLabel(record, now), '停手 30 分钟后自动推送（约 09:30）');
  assert.equal(autoPushLabel(record, due * 1000 + 1), '即将自动推送修改到闪念贝壳');
  assert.equal(autoPushLabel({ideashell_auto_push: {kind: 'edit', status: 'cancelled'}}), '');
  assert.equal(autoPushLabel({ideashell_auto_push: {kind: 'edit', status: 'failed', error: '没有转写'}}), '修改的自动推送未完成，可使用推送按钮处理：没有转写');
  assert.equal(autoPushLabel({ideashell_auto_push: {status: 'completed'}}), '已自动推送笔记到闪念贝壳');
  assert.equal(autoPushLabel({}), '');
});

test('manual push and pull skip connect only when the server is already connected', async () => {
  const reply = (body, ok = true) => async () => ({ok, json: async () => body});
  assert.equal(await ideashellConnected('https://mcp.ideashell.cn/mcp', reply({status: 'connected', connected: true})), true);
  assert.equal(await ideashellConnected('x', reply({status: 'saved', connected: false})), false);
  assert.equal(await ideashellConnected('x', reply({detail: 'bad'}, false)), false);
  assert.equal(await ideashellConnected('x', async () => { throw new Error('offline'); }), false);
  for (const name of ['confirmPush', 'pullNoteSummaryFromIdeashell']) {
    const body = app.slice(app.indexOf(`async function ${name}(`), app.indexOf('\n}\n', app.indexOf(`async function ${name}(`)));
    assert.match(body, /if \(!await ideashellConnected\(serverUrl\)\) await ensureIdeashellConnected\(serverUrl\);/);
  }
});

test('edit auto-push toggle saves the preference and reverts on failure', async () => {
  const listeners = {};
  const input = {checked: true, disabled: false, addEventListener: (name, fn) => { listeners[name] = fn; }};
  const caption = {textContent: ''};
  const calls = [];
  let fail = false;
  const fetcher = async (url, options = {}) => {
    calls.push([url, options.method || 'GET', options.body]);
    if (options.method === 'PUT' && fail) return {ok: false, json: async () => ({detail: '保存失败'})};
    const enabled = options.body ? JSON.parse(options.body).enabled : true;
    return {ok: true, json: async () => ({enabled, quiet_seconds: 1800})};
  };
  const notes = [];
  createEditAutoPushToggle(input, caption, {fetcher, notify: message => notes.push(message)});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(caption.textContent, '编辑后自动推送到闪念贝壳（停手 30 分钟）');
  input.checked = false;
  await listeners.change();
  assert.deepEqual(calls.at(-1), ['/api/ideashell/edit-auto-push', 'PUT', '{"enabled":false}']);
  assert.equal(input.checked, false);
  fail = true;
  input.checked = true;
  await listeners.change();
  assert.equal(input.checked, false);
  assert.equal(notes.at(-1), '保存失败');
});
