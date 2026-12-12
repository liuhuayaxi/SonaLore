const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const previous = {
  storage_root: '/Desktop/资料', local_library_root: '/SonaLore/library',
  library_layout: 'shared-courses-v1', isolated_library: false,
};

function fixture() {
  const nodes = {}, requests = [], prompts = [], notices = [];
  for (const id of ['storageRoot', 'storageRootHint', 'localStorageRoot', 'chooseStorageRoot', 'saveStorageRoot']) {
    nodes[id] = {value: '', addEventListener(event, handler) { this[event] = handler; }};
  }
  const context = vm.createContext({
    document: {getElementById: id => nodes[id]},
    window: {confirm(text) { prompts.push(text); return context.accept; }},
    async fetch(url, options) {
      requests.push({url, options});
      return {ok: !context.result.detail, json: async () => context.result};
    },
  });
  vm.runInContext(fs.readFileSync('static/js/library-location.js', 'utf8').replace('export function', 'function'), context);
  const panel = context.createLibraryLocation({toast: text => notices.push(text), loadLibrary: async () => {}});
  panel.update(previous);
  return {nodes, requests, prompts, notices, panel, context};
}

test('choosing the program directory requires a separate migration and confirmation', async () => {
  const {nodes, requests, prompts, panel, context} = fixture();
  assert.equal(nodes.storageRoot.value, previous.storage_root);
  assert.equal(nodes.saveStorageRoot.disabled, true);
  nodes.localStorageRoot.click();
  panel.update(previous);
  assert.equal(nodes.storageRoot.value, previous.local_library_root);
  assert.equal(requests.length, 0);
  await nodes.saveStorageRoot.click();
  assert.match(prompts[0], /手动放入/);
  assert.match(prompts[0], /删除程序目录/);
  assert.equal(requests.length, 0);
  context.accept = true;
  context.result = {...previous, storage_root: previous.local_library_root};
  await nodes.saveStorageRoot.click();
  assert.equal(requests[0].url, '/api/library/settings');
  assert.deepEqual(JSON.parse(requests[0].options.body), {storage_root: previous.local_library_root, migrate: true});
  assert.equal(nodes.saveStorageRoot.disabled, true);
  assert.match(nodes.storageRootHint.textContent, /备份/);
});

test('a rejected migration keeps the draft and the original root for retry', async () => {
  const {nodes, context, notices, panel} = fixture();
  nodes.localStorageRoot.click();
  context.accept = true;
  context.result = {detail: '目标文件夹已有同名课程'};
  await nodes.saveStorageRoot.click();
  panel.update(previous);
  assert.equal(nodes.storageRoot.value, previous.local_library_root);
  assert.equal(nodes.storageRoot.disabled, false);
  assert.equal(nodes.saveStorageRoot.disabled, false);
  assert.match(notices[0], /同名课程/);
});

test('isolated and read-only installs do not offer the live checkout', () => {
  const {nodes, panel} = fixture();
  panel.update({...previous, isolated_library: true, local_library_root: '/data/library'});
  assert.equal(nodes.localStorageRoot.textContent, '使用数据目录');
  nodes.localStorageRoot.click();
  assert.equal(nodes.storageRoot.value, '/data/library');
  panel.update({...previous, local_library_root: ''});
  assert.equal(nodes.localStorageRoot.hidden, true);
});
