import { createServer } from 'node:http';
import { chmodSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { randomBytes } from 'node:crypto';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { pathToFileURL } from 'node:url';
import { connections, serveMCP } from './connections.js';
import { sqlite } from './sqlite.js';
import { authResponse } from './src/auth.js';
import { aiHistory } from './src/ai-history.js';
import { manageAIShare, publicAIShare } from './src/ai-shares.js';
import { readerAIUsage } from './src/ai-usage.js';
import { credentialModels, credentials, proxyAI, readerAIQuota } from './src/credentials.js';
import { annotationsApi } from './src/annotations.js';
import { collectForReader } from './src/collection.js';
import { collect } from '../analytics/src/collect.js';
import { readerSync } from './src/reader-sync.js';
import { searchApi } from './src/search-api.js';
import { studyReport } from './src/study-report.js';
import { fold } from './src/search-text.js';
import { sourceChunks } from './src/published-data.js';

const user = { id: 'local-reader', name: '本机用户' };
const routes = new Map([
  ['/api/connections', connections], ['/api/sync', readerSync], ['/api/credentials', credentials],
  ['/api/ai/history', aiHistory], ['/api/ai/share', manageAIShare],
  ['/api/ai/quota', readerAIQuota], ['/api/ai/usage', readerAIUsage],
  ['/api/annotations', annotationsApi], ['/api/annotations/related', annotationsApi],
  ['/api/study-report', studyReport], ['/api/study-report/mcp', studyReport],
  ['/api/study-report/notes', studyReport],
]);

export async function readerAPI(DB, secret, upstream = fetch) {
  await DB.prepare(`INSERT OR IGNORE INTO reader_users(id,username,name,created_at,last_login)
    VALUES(?,?,?,?,?)`).bind(user.id, user.id, user.name, Date.now(), Date.now()).run();
  const indexed = DB.prepare('SELECT id,version FROM mcp_notes');
  const remove = DB.prepare('DELETE FROM mcp_notes WHERE id=?');
  const add = DB.prepare('INSERT INTO mcp_notes(id,title,course,date,version,search_meta) VALUES(?,?,?,?,?,?)');
  const chunk = DB.prepare('INSERT INTO mcp_chunks(note_id,ordinal,text) VALUES(?,?,?)');
  let refresh = Promise.resolve(), sourceCache, indexKey;

  async function refreshIndex(assets) {
    const response = await assets('/data/catalog.json');
    if (!response.ok) throw Error('catalog');
    const catalog = await response.json();
    const key = JSON.stringify(catalog.notes.map(({id, version, course, title, date, abstract, chapters}) =>
      [id, version, course, title, date, abstract, chapters]));
    if (indexKey === key) return;
    const original = new Map((await indexed.all()).results.map(row => [row.id, row.version]));
    for (const meta of catalog.notes) {
      const old = original.get(meta.id);
      original.delete(meta.id);
      if (old === meta.version) continue;
      const body = await assets('/data/' + meta.file);
      if (!body.ok) throw Error('note');
      const note = await body.json();
      const searchText = fold([meta.title, meta.course, meta.abstract, (meta.chapters || []).join(' ')].join(' '));
      const statements = [remove.bind(meta.id), add.bind(meta.id, meta.title, meta.course, meta.date, meta.version, searchText)];
      const chars = [...fold(note.markdown).replaceAll('\0', '�')];
      for (let offset = 0; offset < Math.max(1, chars.length); offset += 3800)
        statements.push(chunk.bind(meta.id, offset / 3800, chars.slice(offset, offset + 4000).join('')));
      await DB.batch(statements);
    }
    await DB.batch([...original.keys()].map(id => remove.bind(id)));
    indexKey = key;
  }

  async function sourceIndex(assets) {
    const catalog = await (await assets('/data/catalog.json')).json();
    const key = JSON.stringify(catalog.notes.map(meta => meta.file));
    if (sourceCache?.key !== key) {
      const promise = (async () => {
        const entries = [];
        for (const meta of catalog.notes) {
          if (!meta.sourceCount) continue;
          entries.push(...await sourceChunks(await (await assets('/data/' + meta.file)).json()));
        }
        return entries;
      })();
      sourceCache = { key, promise };
      promise.catch(() => { if (sourceCache?.promise === promise) sourceCache = null; });
    }
    return Response.json(await sourceCache.promise);
  }

  return async (request, assets, ctx) => {
    const url = new URL(request.url), path = url.pathname, origin = url.origin;
    const env = {
      DB, LOCAL_READER: true, READER_CREDENTIAL_SECRET: secret,
      refreshSearch() {
        const pending = refresh.then(() => refreshIndex(assets));
        refresh = pending.catch(() => {});
        return pending;
      },
      SITE_ASSETS: { fetch: ({ url }) => {
        const path = new URL(url).pathname;
        return path === '/data/search-sources.json' ? sourceIndex(assets) : assets(path);
      }},
      ANALYTICS: { fetch: request => collect(request, { DB, ALLOWED_ORIGIN: origin }) },
    };
    if (path === '/mcp') return serveMCP(request, env, user, ctx);
    if (path === '/api/search') return searchApi(request, env, user, ctx);
    if (path === '/api/credentials/models') return credentialModels(request, env, user, upstream);
    if (path === '/api/ai') return proxyAI(request, env, user, upstream, ctx);
    if (path === '/api/collect') return collectForReader(request, env, user, origin);
    const share = /^\/(ai-share|api\/ai-shared)\/([a-f0-9-]{36})$/.exec(path);
    if (share) return publicAIShare(request, env, share[2], share[1] !== 'ai-share');
    const route = routes.get(path);
    return route ? route(request, env, user) : authResponse({ error: 'not_found' }, 404);
  };
}

async function start(folder, socket) {
  process.umask(0o077);
  const secretPath = join(folder, 'credential-key');
  try {
    writeFileSync(secretPath, randomBytes(32).toString('hex'), { flag: 'wx', mode: 0o600 });
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
  }
  const secret = readFileSync(secretPath, 'utf8');
  const dbPath = join(folder, 'reader.sqlite');
  const DB = sqlite(dbPath);
  chmodSync(dbPath, 0o600);
  const handle = await readerAPI(DB, secret);
  const server = createServer(async (incoming, outgoing) => {
    const controller = new AbortController();
    outgoing.once('close', () => { if (!outgoing.writableFinished) controller.abort(); });
    try {
      const origin = new URL(incoming.headers['x-reader-origin']);
      const port = Number(incoming.headers['x-reader-port']);
      if (!['127.0.0.1', 'localhost', '[::1]'].includes(origin.hostname) ||
          !Number.isInteger(port) || port <= 0 || port > 65535 || !incoming.url.startsWith('/')) {
        outgoing.writeHead(403).end();
        return;
      }
      const request = new Request(origin.origin + incoming.url, {
        method: incoming.method, headers: incoming.headers, signal: controller.signal,
        ...(/^(GET|HEAD)$/.test(incoming.method) ? {} : { body: Readable.toWeb(incoming), duplex: 'half' }),
      });
      const assets = path => {
        if (!/^\/(?:data|media|homework-bank|past-papers)\/[a-zA-Z0-9./_-]+$/.test(path) || path.includes('..'))
          return new Response('', { status: 404 });
        return fetch('http://127.0.0.1:' + port + '/sharingnotes' + path, { redirect: 'error', signal: AbortSignal.timeout(60000) });
      };
      const ctx = { waitUntil(task) { task.catch(error => console.error('Sharing Notes:', error.name)); } };
      const response = await handle(request, assets, ctx);
      outgoing.writeHead(response.status, Object.fromEntries(response.headers));
      if (response.body) await pipeline(Readable.fromWeb(response.body), outgoing);
      else outgoing.end();
    } catch (error) {
      if (controller.signal.aborted) return;
      console.error('Sharing Notes:', error.name, error.code ?? '', error.code === 'ERR_SQLITE_ERROR' ? error.message : '');
      if (outgoing.headersSent) outgoing.destroy();
      else outgoing.writeHead(503, { 'Content-Type': 'application/json; charset=utf-8' })
        .end(JSON.stringify({ error: '本地 Sharing Notes 服务暂不可用' }));
    }
  });
  process.stdin.on('end', () => server.close(() => { DB.close(); process.exit(0); }));
  process.stdin.resume();
  server.listen(socket, () => {
    chmodSync(socket, 0o600);
    process.stdout.write('ready\n');
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await start(process.argv[2], process.argv[3]);
}
