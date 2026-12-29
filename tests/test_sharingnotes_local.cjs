const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { test } = require('node:test');

const origin = 'http://localhost';
const userId = 'local-reader';
const meta = { id: '0123456789abcdef0123', title: '平凹腔', course: '激光原理',
  date: '2026-12-02', version: '123456abcdef', chapters: ['谐振腔'], abstract: '', sourceCount: 0,
  file: 'notes/0123456789abcdef0123-123456abcdef.json' };
const note = { ...meta, markdown: '# 谐振腔\n\n平凹腔的束腰位于平面镜。', sources: [] };
const question = { id: 'a'.repeat(32), course: meta.course, chapter: '谐振腔', number: '1-2',
  statement: '求平面镜处的束腰。', solution: '束腰位于平面镜。', attachments: [
    { path: 'figures/' + 'b'.repeat(64) + '.png', name: '图', type: 'image/png', role: 'statement' },
    { path: 'figures/' + 'c'.repeat(64) + '.png', name: '解答图', type: 'image/png', role: 'solution' },
  ] };
const exam = { ...question, id: 'e'.repeat(32), chapter: '期末 A 卷', number: '一.1', position: 1, source: {
  file: 'f'.repeat(32) + '.pdf', page: 3, printedPage: 1, name: '卷.pdf', sha256: 'd'.repeat(64), scan: 'scans/' + 'f'.repeat(32) + '-3.jpg' } };
const picture = () => new Response(new Uint8Array([137, 80, 78, 71]));
const assets = path => path === '/data/catalog.json' ? Response.json({ courses: [meta.course], notes: [meta] })
  : path === '/data/' + meta.file ? Response.json(note)
  : path === '/homework-bank/catalog.json' ? Response.json({ schemaVersion: 1, questions: [question] })
  : path === '/past-papers/catalog.json' ? Response.json({ schemaVersion: 1, questions: [exam] })
  : path === '/homework-bank/' + question.attachments[0].path || path === '/past-papers/' + exam.source.scan ? picture()
  : new Response(null, { status: 404 });

async function fixture(t, upstream) {
  const [{ sqlite }, { readerAPI }] = await Promise.all([
    import('../sharingnotes_local/hosting/sqlite.js'), import('../sharingnotes_local/hosting/server.js'),
  ]);
  const db = sqlite(':memory:');
  t.after(() => db.close());
  const handle = await readerAPI(db, 'test-credential-key-with-at-least-thirty-two-characters', upstream);
  const run = (path, method = 'GET', body, headers = {}) => handle(new Request(origin + path, {
    method, headers: { Origin: origin, 'Content-Type': 'application/json',
      Accept: 'application/x-ndjson', 'X-Reader-Id': userId, ...headers },
    body: body ? JSON.stringify(path === '/mcp' ? body : { userId, ...body }) : undefined,
  }), assets, { waitUntil() {} });
  return { db, run };
}

test('local Sharing Notes discovers the note through the original indexed search', async t => {
  const { run } = await fixture(t);
  const response = await run('/api/search?q=' + encodeURIComponent('平面镜'));
  assert.equal(response.status, 200);
  const { results } = await response.json();
  assert.equal(results[0].id, meta.id);
  assert.match(results[0].url, /^\/sharingnotes\/\?note=/);
  const report = await run('/api/study-report');
  assert.equal(report.status, 200);
  assert.equal((await report.json()).totals.calls, 0);
});

for (const type of ['chat-completions', 'responses']) {
  test('local Sharing Notes streams and stores a ' + type + ' conversation', async t => {
    const frame = data => 'data: ' + (typeof data === 'string' ? data : JSON.stringify(data)) + '\n\n';
    const upload = 'data:image/png;base64,iVBORw0KGgo=';
    let upstreamCalls = 0;
    const { db, run } = await fixture(t, async (url, options) => {
      upstreamCalls++;
      assert.match(url, type === 'responses' ? /\/responses$/ : /\/chat\/completions$/);
      assert.equal(options.headers.Authorization, 'Bearer fixture-key');
      const payload = JSON.parse(options.body);
      assert.equal(payload.model, 'fixture-model');
      assert.equal(payload.stream, true);
      assert.match(JSON.stringify(payload), /平面镜/);
      assert.ok(JSON.stringify(payload).includes(upload));
      const content = type === 'responses'
        ? frame({ type: 'response.output_text.delta', delta: '束腰在平面镜。' }) +
          frame({ type: 'response.completed', response: { usage: { total_tokens: 42 } } })
        : frame({ choices: [{ delta: { content: '束腰在平面镜。' }, finish_reason: 'stop' }] }) +
          frame({ choices: [], usage: { total_tokens: 42 } }) + frame('[DONE]');
      return new Response(content, { headers: { 'Content-Type': 'text/event-stream' } });
    });
    const credential = await run('/api/credentials', 'PUT', {
      revision: 0, ai: { type, baseUrl: 'https://provider.example.com/v1',
        model: 'fixture-model', apiKey: 'fixture-key', vision: true },
    });
    assert.equal(credential.status, 200);
    assert.doesNotMatch(await credential.text(), /fixture-key/);
    const threadId = randomUUID();
    const response = await run('/api/ai', 'POST', {
      threadId, turnId: randomUUID(), question: '束腰位置？', images: [upload],
      context: { noteId: meta.id, title: meta.title, text: note.markdown },
    });
    const frames = (await response.text()).trim().split('\n').map(line => JSON.parse(line));
    assert.equal(upstreamCalls, 1, JSON.stringify(frames));
    assert.equal(frames.find(event => event.type === 'delta')?.text, '束腰在平面镜。', JSON.stringify(frames));
    assert.equal(frames.at(-1).type, 'done', JSON.stringify(frames));
    const saved = await run('/api/ai/history?thread=' + threadId);
    assert.equal(saved.status, 200);
    assert.equal((await saved.json()).turns[0].answer, '束腰在平面镜。');
    const usage = await run('/api/ai/usage');
    assert.equal((await usage.json()).personal.tokens, 42);
    const share = await run('/api/ai/share', 'POST', { threadId });
    assert.match((await share.json()).link, /^\/sharingnotes\/ai-share\//);
    const row = await db.prepare('SELECT answer_ciphertext FROM reader_ai_turns').first();
    assert.doesNotMatch(row.answer_ciphertext, /束腰/);
  });
}

test('local MCP credentials enforce scopes and can be revoked', async t => {
  const { run } = await fixture(t);
  const create = await run('/api/connections', 'POST', { name: 'Reader fixture', scopes: [] });
  assert.equal(create.status, 201);
  const { token, id } = await create.json();
  assert.doesNotMatch(JSON.stringify(await (await run('/api/connections')).json()), new RegExp(token));

  const listTools = { jsonrpc: '2.0', id: 1, method: 'tools/list' };
  const headers = { Accept: 'application/json, text/event-stream' };
  assert.equal((await run('/mcp', 'POST', listTools, headers)).status, 401);
  const authorized = { ...headers, Authorization: 'Bearer ' + token };
  const response = await run('/mcp', 'POST', listTools, authorized);
  assert.equal(response.status, 200);
  const names = (await response.json()).result.tools.map(tool => tool.name);
  assert.ok(names.includes('read_note'));
  assert.ok(names.includes('check_mcp_version'));
  assert.ok(names.includes('list_homework') && names.includes('read_homework_image'));
  assert.ok(names.includes('list_past_papers') && names.includes('read_past_paper_source'));
  assert.ok(!names.includes('get_site_statistics'));
  assert.ok(!names.includes('create_annotation') && !names.includes('list_ai_conversations'));
  const versionCall = await run('/mcp', 'POST', { jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: 'check_mcp_version', arguments: {} } }, authorized);
  assert.equal(versionCall.status, 200);
  const versionPayload = JSON.parse((await versionCall.json()).result.content[0].text);
  assert.equal(versionPayload.status, 'current');
  assert.equal(versionPayload.server_version, '1.8.0');
  assert.equal((await run('/api/connections', 'POST', { id })).status, 200);
  assert.equal((await run('/mcp', 'POST', listTools, authorized)).status, 401);
});

test('local MCP searches, reads and links published homework and its attachments', async t => {
  const { run } = await fixture(t);
  const { token } = await (await run('/api/connections', 'POST', { name: 'Homework fixture', scopes: [] })).json();
  const headers = { Accept: 'application/json, text/event-stream', Authorization: 'Bearer ' + token };
  let id = 0;
  const call = async (name, args) => {
    const response = await run('/mcp', 'POST', { jsonrpc: '2.0', id: ++id, method: 'tools/call', params: { name, arguments: args } }, headers);
    assert.equal(response.status, 200);
    const { result } = await response.json();
    assert.ok(!result.isError, JSON.stringify(result));
    return { payload: JSON.parse(result.content[0].text), content: result.content };
  };
  const { payload: listed } = await call('list_homework', { course: meta.course, number: question.number });
  assert.equal(listed.questions[0].id, question.id);
  assert.match(listed.questions[0].url, /^http:\/\/localhost\/sharingnotes\/\?.*#question-[a-f0-9]{32}$/);
  const { payload: read } = await call('read_homework', { id: question.id, include_solution: false });
  assert.equal(read.statement, question.statement);
  assert.ok(!Object.hasOwn(read, 'solution'));
  assert.equal(read.attachments[0].url, origin + '/sharingnotes/homework-bank/' + question.attachments[0].path);
  const { content: image } = await call('read_homework_image', { id: question.id, index: 1 });
  assert.equal(image[1].type, 'image');
  assert.equal(read.attachments.length, 1, 'the figure of the solution is no part of the question');
  const { payload: papers } = await call('list_past_papers', {});
  assert.deepEqual(papers.papers.map(paper => [paper.paper, paper.count]), [['期末 A 卷', 1]]);
  const { payload: sheet, content: scan } = await call('read_past_paper_source', { id: exam.id });
  assert.equal(sheet.url, origin + '/sharingnotes/past-papers/originals/' + exam.source.sha256 + '.pdf#page=3');
  assert.equal(scan[1].type, 'image');
  const { payload: results } = await call('search', { query: '束腰', types: ['homework'] });
  assert.equal(results.results[0].id, 'homework:' + question.id);
  const { payload: fetched } = await call('fetch', { id: results.results[0].id });
  assert.match(fetched.text, /解析/);
  assert.equal(fetched.url, listed.questions[0].url);
});

test('local Sharing Notes lists models from personal AI provider via /api/credentials/models', async t => {
  const { run } = await fixture(t, async (url, options) => {
    assert.equal(url, 'https://provider.example.com/v1/models');
    assert.equal(options.headers.Authorization, 'Bearer fixture-key');
    return Response.json({ data: [{ id: 'gpt-4o-mini' }, { id: 'qwen-plus' }] });
  });
  const response = await run('/api/credentials/models', 'POST', {
    baseUrl: 'https://provider.example.com/v1',
    apiKey: 'fixture-key',
  });
  assert.equal(response.status, 200);
  assert.deepEqual((await response.json()).models, ['gpt-4o-mini', 'qwen-plus']);
});

test('account sync exposes Windows 503 limitation detail instead of generic retry', async () => {
  const { createAccountSync } = await import('../sharingnotes_local/docs/account-sync.js');
  const events = [];
  const sync = createAccountSync({
    fetcher: async () => new Response(JSON.stringify({ detail: '本地 Sharing Notes 阅读器暂不支持 Windows' }), {
      status: 503,
      headers: { 'Content-Type': 'application/json' },
    }),
    notify: detail => events.push(detail),
  });
  await sync.pull();
  assert.equal(sync.error, '本地 Sharing Notes 阅读器暂不支持 Windows');
  assert.equal(sync.state, '本地 Sharing Notes 阅读器暂不支持 Windows');
  assert.equal(events.at(-1)?.error, '本地 Sharing Notes 阅读器暂不支持 Windows');
});
