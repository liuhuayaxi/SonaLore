const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function panel() {
  const elements = {};
  for (const [,name] of fs.readFileSync('static/index.html','utf8').matchAll(/data-recovery="(.*?)"/g)) {
    elements[name] = {
      value:'', files:[], addEventListener(event, fn) { this[event] = fn; },
      replaceChildren(...items) { this.value = items[0]?.value || ''; },
    };
  }
  const ui = {querySelector: s => elements[s.split('"')[1]], querySelectorAll: () => Object.values(elements),
    setAttribute() {}};
  const state = {root:'/data/library', active:'', profiles:[], snapshots:[]};
  const calls = [];
  const ctx = vm.createContext({document: {getElementById: () => null},
    Option: function (text, value) { Object.assign(this, {text, value}); },
    window: {confirm: () => ctx.confirm}});
  vm.runInContext(fs.readFileSync('static/js/recovery.js', 'utf8').replaceAll('export function', 'function'), ctx);
  const refresh = ctx.recoveryPanel(ui, async (url, options) => {
    calls.push({url, options});
    return {ok:!ctx.error, json:async () => ctx.error ? {detail:'校验失败'} : state};
  });
  return {elements, ctx, refresh, state, calls};
}

test('restore binds approval to the file verified by the server and defaults to no credentials', async () => {
  const {elements:e, ctx, refresh, state, calls} = panel();
  await refresh();
  assert.equal(e.restore.disabled, true);
  state.verified = {files:5, bytes:2048, token:'verified-id', created:'today'};
  const zip = {name:'backup.zip'};
  e.file.files = [zip];
  await e.file.change();
  assert.equal(calls.at(-1).options.body, zip);
  assert.equal(calls.at(-1).options.headers['X-SonaLore-Client'], 'library-backup');
  assert.match(e.preview.textContent, /2 KB/);
  await e.restore.click();
  assert.equal(calls.length, 2);
  ctx.confirm = true;
  state.pending = {action:'profile'};
  await e.restore.click();
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), {confirm:true, token:'verified-id', preferences:false});
  assert.equal(e.restore.disabled, true);
  assert.equal(e.pending.hidden, false);
  assert.match(e.pending.textContent, /停止脚本/);
  state.pending = null;
  await e.cancel.click();
  assert.equal(e.pending.hidden, true);
});

test('failed ZIP validation discards the previous token and a rollback needs confirmation', async () => {
  const {elements:e, ctx, refresh, state, calls} = panel();
  state.snapshots = [{name:'db-v2.sqlite',size:2048}];
  await refresh();
  await e.rollback.click();
  assert.equal(calls.length, 1);
  e.file.files = [{}]; ctx.error = true;
  await e.file.change();
  assert.equal(e.restore.disabled, true);
  assert.match(e.status.textContent, /校验失败/);
  ctx.error = false; ctx.confirm = true;
  await e.rollback.click();
  assert.equal(calls.at(-1).url, '/api/library/recovery/rollback');
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), {confirm:true, name:'db-v2.sqlite'});
});
