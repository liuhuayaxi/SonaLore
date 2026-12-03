import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { authResponse } from './src/auth.js';
import { withReaderOrigin } from './src/origin.js';
import { readJSON, sameOrigin } from './src/secure-data.js';

const optionalScopes = ['annotations:read', 'annotations:write', 'ai_history:read'];
const tokenHash = token => createHash('sha256').update(token).digest('hex');

export async function connections(request, env, user) {
  if (request.method === 'GET') {
    const { results } = await env.DB.prepare(`SELECT id,client_name,created_at,expires_at,revoked_at,scopes
      FROM mcp_connections WHERE user_id=? ORDER BY created_at DESC LIMIT 100`).bind(user.id).all();
    return authResponse({ connections: results });
  }
  if (request.method !== 'POST') return authResponse({ error: 'method' }, 405);
  if (!sameOrigin(request)) return authResponse({ error: 'origin' }, 403);
  try {
    const body = await readJSON(request, 8192);
    if (typeof body.id === 'string') {
      await env.DB.prepare('UPDATE mcp_connections SET revoked_at=? WHERE id=? AND user_id=? AND revoked_at IS NULL')
        .bind(Date.now(), body.id, user.id).run();
      return authResponse({ ok: true });
    }
    const name = typeof body.name === 'string' ? body.name.trim().slice(0, 80) : '';
    if (!name || !Array.isArray(body.scopes)) return authResponse({ error: '请填写客户端名称' }, 400);
    const selected = new Set(body.scopes.filter(scope => optionalScopes.includes(scope)));
    if (selected.has('annotations:write')) selected.add('annotations:read');
    const scopes = ['notes:read', ...selected].join(' ');
    const token = randomBytes(32).toString('base64url'), id = randomUUID();
    await env.DB.batch([
      env.DB.prepare(`INSERT INTO mcp_connections(id,user_id,client_id,client_name,created_at,expires_at,scopes)
        VALUES(?,?,?,?,?,0,?)`).bind(id, user.id, id, name, Date.now(), scopes),
      env.DB.prepare('INSERT INTO local_connection_tokens(connection_id,token_hash) VALUES(?,?)').bind(id, tokenHash(token)),
    ]);
    return authResponse({ token, id }, 201);
  } catch {
    return authResponse({ error: '无法保存本地连接' }, 400);
  }
}

export async function serveMCP(request, env, user, ctx) {
  const token = /^Bearer ([\w-]{43})$/.exec(request.headers.get('Authorization') || '')?.[1];
  const row = token && await env.DB.prepare(`SELECT c.id,c.scopes FROM mcp_connections c
    JOIN local_connection_tokens t ON t.connection_id=c.id
    WHERE t.token_hash=? AND c.user_id=? AND c.revoked_at IS NULL`).bind(tokenHash(token), user.id).first();
  if (!row) return authResponse({ error: 'authorization_required' }, 401, { 'WWW-Authenticate': 'Bearer' });
  let handler;
  try {
    handler = (await import('./src/mcp.js')).default;
  } catch (error) {
    if (error.code !== 'ERR_MODULE_NOT_FOUND') throw error;
    return authResponse({ error: '请先安装本地 Sharing Notes 的 MCP 依赖' }, 503);
  }
  return withReaderOrigin(new URL(request.url).origin, () => handler.fetch(request, env, {
    ...ctx, auth: { scope: row.scopes.split(' ') }, props: { readerId: user.id, connectionId: row.id },
  }));
}
