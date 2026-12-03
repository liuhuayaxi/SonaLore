import { dateKey, STUDY_DETAIL_DAYS } from '../../analytics/src/statistics.js';
import { authResponse } from './auth.js';
import { fetchData } from './published-data.js';
import { aiUsage, firstAIUsageDay } from './ai-usage.js';

const HOUR = 3600000;
const DAY = 24 * HOUR;
const DETAIL_MS = STUDY_DETAIL_DAYS * DAY;
const PAGE_SIZE = 20;

async function detailCoverage(env, userId, period, cutoff) {
  if (period.start >= cutoff) return 'full';
  if (period.end <= cutoff) return 'expired';
  const retainedFrom = Math.max(period.start, cutoff);
  const [reading, calls] = await Promise.all([
    env.DB.prepare(`SELECT 1 AS present FROM visitor_events v
      JOIN reader_users u ON u.stats_visitor=v.visitor
      WHERE u.id=? AND v.at>=? AND v.at<? LIMIT 1`).bind(userId, retainedFrom, period.end).first(),
    env.DB.prepare('SELECT 1 AS present FROM mcp_call_log WHERE user_id=? AND called_at>=? AND called_at<? LIMIT 1').bind(userId, retainedFrom, period.end).first(),
  ]);
  return reading || calls ? 'partial' : 'expired';
}

function monthWindow(month, now) {
  const currentMonth = dateKey(now).slice(0, 7);
  if (!month) month = currentMonth;
  if (!/^2\d{3}-(0[1-9]|1[0-2])$/.test(month) || month > currentMonth) return null;
  const [year, index] = month.split('-').map(Number);
  const start = Date.parse(`${month}-01T00:00:00+08:00`);
  const nextMonth = index === 12 ? `${year + 1}-01` : `${month.slice(0, 4)}-${String(index + 1).padStart(2, '0')}`;
  const end = Date.parse(`${nextMonth}-01T00:00:00+08:00`);
  return { month, currentMonth, start, end };
}

const byReads = (a, b) => b.opens - a.opens || b.focusMs - a.focusMs;

function currentWeek(now) {
  const day = new Date(dateKey(now));
  const monday = day.getTime() - ((day.getUTCDay() + 6) % 7) * DAY;
  return { from: dateKey(monday), through: dateKey(monday + 6 * DAY), end: dateKey(monday + 7 * DAY) };
}

async function summary(env, userId, period, now, origin) {
  const { month, currentMonth, start, end } = period;
  const filter = "WHERE user_id=? AND user_id NOT GLOB 'test:*' AND hour_at>=? AND hour_at<?";
  const range = [userId, start / HOUR, end / HOUR];
  const monthDays = [dateKey(start), dateKey(end)];
  const week = currentWeek(now);
  const [{ results: notes }, { results: reading }, { results: mcp }, first, usage, firstAI, study] = await Promise.all([
    env.DB.prepare(`SELECT note AS id, SUM(opens) AS opens, SUM(focus_ms) AS focusMs
      FROM reader_study_hours ${filter} GROUP BY note ORDER BY opens DESC, focusMs DESC, note`).bind(...range).all(),
    env.DB.prepare(`SELECT hour_at AS hour, SUM(opens) AS opens, SUM(focus_ms) AS focusMs FROM reader_study_hours ${filter}
      GROUP BY hour_at`).bind(...range).all(),
    env.DB.prepare(`SELECT hour_at AS hour, calls, failures FROM mcp_call_hours ${filter}`).bind(...range).all(),
    env.DB.prepare(`SELECT MIN(hour) AS hour FROM (
      SELECT MIN(hour_at) AS hour FROM reader_study_hours WHERE user_id=? AND user_id NOT GLOB 'test:*'
      UNION ALL SELECT MIN(hour_at) AS hour FROM mcp_call_hours WHERE user_id=? AND user_id NOT GLOB 'test:*')`).bind(userId, userId).first(),
    aiUsage(env, userId, ...monthDays).catch(() => null),
    firstAIUsageDay(env, userId).catch(() => null),
    env.DB.prepare(`SELECT MIN(day) AS firstDay,
      COALESCE(SUM(CASE WHEN day>=? AND day<? THEN milliseconds END),0) AS focusMs,
      COUNT(DISTINCT CASE WHEN day>=? AND day<? AND milliseconds>0 THEN day END) AS activeDays,
      COALESCE(SUM(CASE WHEN day>=? AND day<? AND source='ai' THEN milliseconds END),0) AS aiMs,
      COALESCE(SUM(CASE WHEN day>=? AND day<? THEN milliseconds END),0) AS weekFocusMs,
      COALESCE(SUM(CASE WHEN day>=? AND day<? AND source='ai' THEN milliseconds END),0) AS weekAIMs
      FROM reader_study_events WHERE user_id=? AND user_id NOT GLOB 'test:*'`)
      .bind(...monthDays, ...monthDays, ...monthDays, week.from, week.end, week.from, week.end, userId).first(),
  ]);
  let catalog = [];
  if (notes.length) {
    const response = await fetchData(env, origin, "/data/catalog.json");
    if (!response.ok) return authResponse({ error: 'catalog_unavailable' }, 503);
    catalog = (await response.json()).notes;
  }
  const metadata = new Map(catalog.map(note => [note.id, note]));
  const courses = new Map();
  let opens = 0, focusMs = 0;
  for (const note of notes) {
    opens += note.opens;
    focusMs += note.focusMs;
    const meta = metadata.get(note.id);
    if (!meta) continue;
    const entry = courses.get(meta.course) || { title: meta.course, opens: 0, focusMs: 0 };
    entry.opens += note.opens;
    entry.focusMs += note.focusMs;
    courses.set(meta.course, entry);
  }
  const days = new Set();
  const hours = Array.from({ length: 24 }, (_, hour) => ({ hour, opens: 0, focusMs: 0, calls: 0 }));
  for (const row of reading) {
    days.add(dateKey(row.hour * HOUR));
    const bucket = hours[(row.hour + 8) % 24];
    bucket.opens += row.opens;
    bucket.focusMs += row.focusMs;
  }
  let calls = 0, failures = 0;
  for (const row of mcp) {
    calls += row.calls;
    failures += row.failures;
    hours[(row.hour + 8) % 24].calls += row.calls;
  }
  const previousMonth = dateKey(monthWindow(currentMonth, now).start - 1).slice(0, 7);
  const firstMonth = first?.hour == null ? previousMonth : dateKey(first.hour * HOUR).slice(0, 7);
  const cutoff = now - DETAIL_MS;
  const coverage = await detailCoverage(env, userId, period, cutoff);
  return authResponse({
    month, currentMonth, firstMonth: [firstMonth, firstAI?.slice(0, 7), study.firstDay?.slice(0, 7), previousMonth, month].filter(Boolean).sort()[0], timezone: 'Asia/Taipei',
    aiUsage: usage,
    totals: { opens, focusMs, activeDays: days.size, notes: notes.length, courses: courses.size, calls, failures },
    study: { focusMs: study.focusMs, activeDays: study.activeDays, aiMs: study.aiMs },
    week: { from: week.from, through: week.through, focusMs: study.weekFocusMs, aiMs: study.weekAIMs },
    courses: [...courses.values()].sort(byReads).slice(0, 5),
    notes: notes.slice(0, 5).map(note => {
      const meta = metadata.get(note.id);
      return { ...note, available: Boolean(meta), title: meta?.title || '已下架的笔记', course: meta?.course || '' };
    }),
    hours, detailDays: STUDY_DETAIL_DAYS, detailCoverage: coverage,
  });
}

async function callLog(env, userId, period, cursor, now) {
  const before = cursor ? /^(\d{13})\.(\d{1,16})$/.exec(cursor) : null;
  if (cursor && (!before || !Number.isSafeInteger(Number(before[2])))) return authResponse({ error: 'invalid_cursor' }, 400);
  const args = [userId, Math.max(period.start, now - DETAIL_MS), period.end];
  if (before) args.push(Number(before[1]), Number(before[2]));
  const { results } = await env.DB.prepare(`SELECT l.id, l.called_at AS calledAt, l.tool, l.succeeded,
      l.duration_ms AS durationMs, c.client_name AS client
    FROM mcp_call_log l LEFT JOIN mcp_connections c ON c.id=l.connection_id AND c.user_id=l.user_id
    WHERE l.user_id=? AND l.user_id NOT GLOB 'test:*' AND l.called_at>=? AND l.called_at<?
      ${before ? 'AND (l.called_at, l.id) < (?, ?)' : ''}
    ORDER BY l.called_at DESC, l.id DESC LIMIT ${PAGE_SIZE + 1}`).bind(...args).all();
  const page = results.slice(0, PAGE_SIZE);
  const last = page.at(-1);
  return authResponse({
    entries: page.map(({ id, ...entry }) => entry),
    nextCursor: results.length > PAGE_SIZE ? `${last.calledAt}.${last.id}` : null,
  });
}

// Calls made by the same connection close together form one "调用活动":
// a call joins the open activity when it starts within GROUP_GAP of the latest
// known end of that activity, and an activity never spans more than GROUP_SPAN.
export const GROUP_GAP = 90000;
export const GROUP_SPAN = 15 * 60000;
const GROUP_PAGE = 20;
const GROUP_COLUMNS = `l.id, l.connection_id AS connection, l.called_at AS calledAt, l.tool, l.succeeded,
      l.duration_ms AS durationMs, c.client_name AS client
    FROM mcp_call_log l LEFT JOIN mcp_connections c ON c.id=l.connection_id AND c.user_id=l.user_id`;

export function groupCalls(rows) {
  const open = new Map();
  const groups = [];
  for (const row of rows) {
    let group = open.get(row.connection);
    if (!group || row.calledAt > group.end + GROUP_GAP || row.calledAt - group.start >= GROUP_SPAN) {
      group = { id: row.id, connection: row.connection, client: row.client, start: row.calledAt, end: row.calledAt,
        calls: 0, failures: 0, tools: new Map(), rows: [] };
      open.set(row.connection, group);
      groups.push(group);
    }
    group.end = Math.max(group.end, row.calledAt + row.durationMs);
    group.calls++;
    group.failures += row.succeeded ? 0 : 1;
    const tool = group.tools.get(row.tool) || { tool: row.tool, calls: 0, failures: 0 };
    tool.calls++;
    tool.failures += row.succeeded ? 0 : 1;
    group.tools.set(row.tool, tool);
    group.rows.push(row);
  }
  return groups;
}

const publicGroup = group => ({
  id: String(group.id), start: group.start, end: group.end, client: group.client, calls: group.calls,
  failures: group.failures, tools: [...group.tools.values()],
});
const publicCall = ({ calledAt, tool, succeeded, durationMs }) => ({ calledAt, tool, succeeded, durationMs });

// A snapshot (highest log id + the time it was taken) keeps every page of one
// listing computed from the same rows, so new calls cannot shift or split groups.
function parseSnapshot(value) {
  const match = /^(\d{1,16})\.(\d{13})$/.exec(value || '');
  if (!match || !Number.isSafeInteger(Number(match[1]))) return null;
  return { asOf: Number(match[1]), at: Number(match[2]) };
}

async function callGroups(env, userId, period, params, now) {
  const before = params.get('before');
  let snapshot = parseSnapshot(params.get('snapshot')), cursor = null;
  if (params.has('snapshot') && !snapshot) return authResponse({ error: 'invalid_snapshot' }, 400);
  if (before) {
    const match = /^(\d{13})\.(\d{1,16})$/.exec(before);
    if (!match || !snapshot || !Number.isSafeInteger(Number(match[2]))) return authResponse({ error: 'invalid_cursor' }, 400);
    cursor = { start: Number(match[1]), id: Number(match[2]) };
  }
  if (!snapshot) {
    const top = await env.DB.prepare("SELECT MAX(id) AS id FROM mcp_call_log WHERE user_id=? AND user_id NOT GLOB 'test:*'").bind(userId).first();
    snapshot = { asOf: top?.id || 0, at: now };
  }
  const { results } = await env.DB.prepare(`SELECT ${GROUP_COLUMNS}
    WHERE l.user_id=? AND l.user_id NOT GLOB 'test:*' AND l.called_at>=? AND l.called_at<? AND l.id<=?
    ORDER BY l.called_at, l.id`).bind(userId, Math.max(period.start, snapshot.at - DETAIL_MS), period.end, snapshot.asOf).all();
  const groups = groupCalls(results).sort((a, b) => b.start - a.start || b.id - a.id)
    .filter(group => !cursor || group.start < cursor.start || (group.start === cursor.start && group.id < cursor.id));
  const page = groups.slice(0, GROUP_PAGE);
  const last = page.at(-1);
  return authResponse({
    groups: page.map(publicGroup),
    snapshot: `${snapshot.asOf}.${snapshot.at}`,
    nextCursor: groups.length > GROUP_PAGE ? `${last.start}.${last.id}` : null,
  });
}

async function callGroup(env, userId, period, params, now) {
  const snapshot = parseSnapshot(params.get('snapshot'));
  const id = Number(params.get('group'));
  if (!snapshot || !/^\d{1,16}$/.test(params.get('group') || '') || !Number.isSafeInteger(id)) return authResponse({ error: 'invalid_group' }, 400);
  const first = await env.DB.prepare(`SELECT ${GROUP_COLUMNS} WHERE l.id=? AND l.user_id=? AND l.user_id NOT GLOB 'test:*' AND l.id<=?
      AND l.called_at>=? AND l.called_at<?`)
    .bind(id, userId, snapshot.asOf, Math.max(period.start, snapshot.at - DETAIL_MS), period.end).first();
  if (!first) return authResponse({ error: 'group_not_found' }, 404);
  // Every member starts within GROUP_SPAN of the first call, on the same connection.
  const { results } = await env.DB.prepare(`SELECT ${GROUP_COLUMNS}
    WHERE l.user_id=? AND l.user_id NOT GLOB 'test:*' AND l.connection_id=? AND l.id<=? AND l.called_at<? AND l.called_at<?
      AND (l.called_at>? OR (l.called_at=? AND l.id>=?))
    ORDER BY l.called_at, l.id`).bind(userId, first.connection, snapshot.asOf, first.calledAt + GROUP_SPAN, period.end,
    first.calledAt, first.calledAt, first.id).all();
  const [group] = groupCalls(results);
  return authResponse({ group: publicGroup(group), calls: group.rows.map(publicCall) });
}

export async function studyReport(request, env, user, now = Date.now()) {
  if (request.method !== 'GET') return authResponse({ error: 'method' }, 405);
  const url = new URL(request.url);
  if (url.pathname === '/api/study-report/notes') {
    const { results } = await env.DB.prepare(
      `SELECT note AS id, SUM(focus_ms) AS focusMs FROM reader_study_hours
       WHERE user_id=? AND user_id NOT GLOB 'test:*' AND note<>'' GROUP BY note`,
    ).bind(user.id).all();
    return authResponse({ userId: user.id, notes: results });
  }
  const period = monthWindow(url.searchParams.get('month'), now);
  if (!period) return authResponse({ error: 'invalid_month' }, 400);
  if (url.pathname.endsWith('/mcp')) {
    const view = url.searchParams.get('view');
    if (view === 'groups') return callGroups(env, user.id, period, url.searchParams, now);
    if (view === 'group') return callGroup(env, user.id, period, url.searchParams, now);
    if (view) return authResponse({ error: 'invalid_view' }, 400);
    return callLog(env, user.id, period, url.searchParams.get('before'), now);
  }
  return summary(env, user.id, period, now, url.origin);
}
