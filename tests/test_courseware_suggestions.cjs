const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/courseware-suggestions.js'), 'utf8');
const modulePromise = import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);

test('title and freshness', async () => {
  const m = await modulePromise;
  assert.equal(m.suggestionTitle('第三章.pdf', 3), '新课件《第三章.pdf》可用于 3 节课');
  const now = Date.parse('2026-11-29T00:00:00Z');
  assert.equal(m.isFreshCompleted({conversion: {status: 'completed', updated_at: '2026-11-28T00:00:00Z'}}, now), true);
  assert.equal(m.isFreshCompleted({conversion: {status: 'completed', updated_at: '2026-10-01T00:00:00Z'}}, now), false);
  assert.equal(m.isFreshCompleted({conversion: {status: 'running', updated_at: '2026-11-28T00:00:00Z'}}, now), false);
});

test('applying a suggestion mirrors the regenerate modal: PUT pin then POST summary job', async () => {
  const m = await modulePromise;
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push([url, options.method, JSON.parse(options.body)]); return {ok: true, json: async () => ({})}; };
  const result = await m.applySuggestion([{id: 'r1', title: 't', proposed_material_ids: ['a', 'b']}], fetchImpl);
  assert.deepEqual(result.done, ['r1']);
  assert.equal(calls[0][0], '/api/recordings/r1/review-materials');
  assert.equal(calls[0][1], 'PUT');
  assert.deepEqual(calls[0][2], {material_ids: ['a', 'b']});
  assert.equal(calls[1][0], '/api/recordings/r1/summary-jobs');
  assert.equal(calls[1][1], 'POST');
  assert.equal(calls[1][2].preserve_pending_materials, true);
  assert.equal(calls[1][2].regenerate, true);
});

test('a failed pin save skips regeneration for that lesson only', async () => {
  const m = await modulePromise;
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push(url); return url.includes('/r1/') && options.method === 'PUT' ? {ok: false, json: async () => ({detail: '课件已移除'})} : {ok: true, json: async () => ({})}; };
  const result = await m.applySuggestion([{id: 'r1', title: 'A', proposed_material_ids: []}, {id: 'r2', title: 'B', proposed_material_ids: ['x']}], fetchImpl);
  assert.deepEqual(result.done, ['r2']);
  assert.equal(result.failed[0].error, '课件已移除');
  assert.equal(calls.filter(u => u.includes('summary-jobs')).length, 1);
});
