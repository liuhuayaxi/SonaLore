import { loadingIndicator } from "./loading.js?v=qa-1";
import { renderAIUsage } from "./ai-usage-view.js";

const $ = id => document.getElementById(id);
const monthSelect = $('report-month');
const content = $('report-content');
const status = $('report-status');
const retry = $('report-retry');
const entries = $('mcp-entries');
const logStatus = $('mcp-log-status');
const more = $('mcp-more');
const numbers = new Intl.NumberFormat('zh-CN');
const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Taipei', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const clockSeconds = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Taipei', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const dayLabel = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Taipei', month: 'long', day: 'numeric' });
const weekday = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Taipei', weekday: 'short' });
const dayKey = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit' });
const TOOL_LABELS = {
  list_courses: '浏览课程', list_notes: '浏览目录', search_notes: '搜索笔记', search: '搜索笔记',
  read_note: '读取正文', fetch: '读取正文', get_source: '核对课堂原文', read_image: '查看配图',
  list_materials: '查看课件列表', read_material_page: '阅读课件页',
};
const FIRST_ROWS = 6;
let activeRequest, report, cursor, snapshot, logLoaded = false, logBusy = false, hiddenRows = [];

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function duration(ms) {
  if (ms === 0) return '0 分钟';
  if (ms < 60000) return '不到 1 分钟';
  const minutes = Math.floor(ms / 60000);
  const hours = Math.floor(minutes / 60);
  return [hours && `${hours} 小时`, (minutes % 60) && `${minutes % 60} 分钟`].filter(Boolean).join(' ');
}

function fillMonthSelect({ month, currentMonth, firstMonth }) {
  const options = [];
  const [year, index] = currentMonth.split('-').map(Number);
  const date = new Date(Date.UTC(year, index - 1, 1));
  while (date.toISOString().slice(0, 7) >= firstMonth) {
    const key = date.toISOString().slice(0, 7);
    const label = `${date.getUTCFullYear()} 年 ${date.getUTCMonth() + 1} 月`;
    options.push(new Option(label, key, false, key === month));
    date.setUTCMonth(date.getUTCMonth() - 1);
  }
  monthSelect.replaceChildren(...options);
  monthSelect.hidden = false;
}

function showRanking(list, rows) {
  if (!rows.length) {
    list.replaceChildren(element('li', '本月暂无阅读记录', 'report-muted report-empty'));
    return;
  }
  list.replaceChildren(...rows.map(row => {
    const item = element('li');
    const line = element('div', null, 'report-rank-row');
    const label = element('div');
    if (row.available && /^[a-f0-9]{20}$/.test(row.id)) {
      const link = element('a', row.title);
      link.href = '/sharingnotes/?note=' + encodeURIComponent(row.id);
      label.append(link);
    } else label.append(element('span', row.title));
    if (row.course) label.append(element('small', row.course));
    const count = row.opens ? `${numbers.format(row.opens)} 次` : duration(row.focusMs);
    line.append(label, element('span', count, 'report-count'));
    item.append(line);
    return item;
  }));
}

const clockHour = hour => `${String(hour).padStart(2, '0')}:00`;
function showHours(chart, hours, field, empty) {
  const peak = Math.max(...hours.map(row => row[field]));
  if (!peak) {
    chart.replaceChildren(element('p', empty, 'report-muted'));
    return;
  }
  const byFocus = field === 'focusMs';
  const unit = byFocus ? '专注时长' : field === 'opens' ? '打开笔记' : '工具调用';
  const format = value => byFocus ? duration(value) : `${numbers.format(value)} 次`;
  const peaks = hours.filter(row => row[field] === peak);
  const start = peaks[0].hour;
  const headline = element('p');
  headline.append('最活跃时段 ', element('strong', `${clockHour(start)}–${clockHour(start + 1)}`),
    peaks.length > 1 ? `（${peaks.length} 个时段并列）` : '');
  const plot = element('div', null, 'report-plot');
  const axis = element('div', null, 'report-axis');
  plot.setAttribute('aria-hidden', 'true');
  axis.setAttribute('aria-hidden', 'true');
  const details = element('details', null, 'report-hour-details');
  const counts = element('ul');
  for (const row of hours) {
    const value = row[field];
    const label = `${clockHour(row.hour)} · ${format(value)}`;
    const cell = element('div', null, 'report-hour');
    const bar = element('span', null, `report-bar${value === peak ? ' peak' : value ? '' : ' empty'}`);
    bar.style.height = `${100 * value / peak}%`;
    cell.title = label;
    cell.append(bar);
    plot.append(cell);
    counts.append(element('li', label));
  }
  for (const hour of [0, 6, 12, 18, 24]) axis.append(element('span', clockHour(hour)));
  details.append(element('summary', `各时段${unit}（北京时间）`), counts);
  chart.replaceChildren(headline, plot, axis, details);
}

function showReport(data) {
  fillMonthSelect(data);
  const { totals } = data;
  const [year, month] = data.month.split('-').map(Number);
  $('report-period').textContent = `${year} 年 ${month} 月${data.currentMonth === data.month ? ' · 更新中' : ''}`;
  const study = data.study || totals;
  $('report-time').textContent = duration(study.focusMs);
  $('report-ai-time').textContent = duration(study.aiMs ?? 0);
  const week = data.week;
  $('report-week').hidden = !week;
  if (week) {
    $('report-week-period').textContent = `${week.from} – ${week.through}`;
    $('report-week-time').textContent = duration(week.focusMs);
    $('report-week-ai-time').textContent = duration(week.aiMs);
  }
  for (const [id, value] of Object.entries({
    'report-days': study.activeDays, 'report-notes': totals.notes, 'report-courses': totals.courses,
    'report-opens': totals.opens, 'mcp-calls': totals.calls, 'mcp-success': totals.calls - totals.failures,
    'mcp-failures': totals.failures, 'report-retention': data.detailDays,
  })) $(id).textContent = numbers.format(value);
  showRanking($('course-ranking'), data.courses);
  showRanking($('note-ranking'), data.notes);
  showHours($('reading-hours'), data.hours, totals.focusMs ? 'focusMs' : 'opens', '本月暂无阅读记录');
  renderAIUsage($('report-ai'), data.aiUsage);
  showHours($('mcp-hours'), data.hours, 'calls', '本月暂无 MCP 调用');
  // Only a partially retained month needs a note; the full case stays quiet.
  $('mcp-coverage').textContent = data.detailCoverage === 'partial' ? `仅显示最近 ${data.detailDays} 天内仍保留的调用。` : '';
  $('mcp-coverage').hidden = data.detailCoverage !== 'partial';
  $('mcp-log').hidden = !totals.calls;
  content.hidden = false;
}

async function get(path, params, signal) {
  const query = new URLSearchParams(params);
  const response = await fetch(`${path}?${query}`, {
    cache: 'no-store', signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
  });
  if (!response.ok) throw Error('暂时无法读取学习记录');
  return response.json();
}

const toolLabel = tool => TOOL_LABELS[tool] || tool || '未知工具';

function span(ms) {
  if (ms < 1000) return '不到 1 秒';
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${seconds} 秒`;
  const minutes = Math.floor(seconds / 60);
  return seconds % 60 ? `${minutes} 分 ${seconds % 60} 秒` : `${minutes} 分钟`;
}
const elapsed = ms => ms < 1000 ? `${numbers.format(ms)} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} 秒`;

function chevron() {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  svg.setAttribute('class', 'ui-icon notion-icon activity-chevron');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', '/vendor/notion-icons/sprite.svg#chevron-right');
  svg.append(use);
  return svg;
}

// Several tools share one Chinese label (search/search_notes, fetch/read_note).
function actions(tools) {
  const merged = new Map();
  for (const { tool, calls, failures } of tools) {
    const label = toolLabel(tool);
    const entry = merged.get(label) || { label, calls: 0, failures: 0 };
    entry.calls += calls;
    entry.failures += failures;
    merged.set(label, entry);
  }
  return [...merged.values()];
}

function stepRow(call) {
  const item = element('li', null, `activity-step${call.succeeded ? '' : ' failed'}`);
  const time = element('time', clockSeconds.format(call.calledAt), 'activity-step-time');
  time.dateTime = new Date(call.calledAt).toISOString();
  const name = element('span', toolLabel(call.tool), 'activity-step-tool');
  if (call.tool) name.title = call.tool;
  const result = element('span', call.succeeded ? '成功' : '失败', 'activity-step-result');
  item.append(time, element('span', null, 'activity-dot'), name, result, element('span', elapsed(call.durationMs), 'activity-step-ms'));
  return item;
}

async function loadSteps(details, group, body) {
  if (details.dataset.loaded) return;
  details.dataset.loaded = 'loading';
  const pending = element('p', null, 'activity-note');
  pending.setAttribute('role', 'status');
  pending.append(loadingIndicator('加载调用详情'));
  body.replaceChildren(pending);
  const { signal } = activeRequest;
  try {
    const result = await get('/sharingnotes/api/study-report/mcp', { month: report.month, view: 'group', group: group.id, snapshot }, signal);
    if (signal.aborted) return;
    const list = element('ol', null, 'activity-steps');
    list.append(...result.calls.map(stepRow));
    body.replaceChildren(list);
    details.dataset.loaded = 'done';
  } catch (error) {
    if (signal.aborted) return;
    delete details.dataset.loaded;
    const again = element('button', '重新加载', 'quiet-button activity-retry');
    again.type = 'button';
    again.addEventListener('click', () => loadSteps(details, group, body));
    body.replaceChildren(element('p', error.name === 'TimeoutError' ? '加载超时' : error.message, 'activity-note'), again);
  }
}

function activityRow(group) {
  const details = element('details', null, `activity${group.failures ? ' has-failures' : ''}`);
  const summary = element('summary', null, 'activity-row');
  const when = element('div', null, 'activity-when');
  const start = element('time', clock.format(group.start));
  start.dateTime = new Date(group.start).toISOString();
  when.append(start);
  const end = clock.format(group.end);
  if (end !== start.textContent) when.append(element('span', `–${end}`, 'activity-until'));
  const main = element('div', null, 'activity-main');
  const list = actions(group.tools);
  const title = element('div', null, 'activity-title');
  list.forEach((action, index) => {
    if (index) title.append(element('span', '、', 'activity-sep'));
    const item = element('span', action.label, 'activity-action');
    if (action.calls > 1) item.append(element('span', ` ×${action.calls}`, 'activity-times'));
    title.append(item);
  });
  const meta = element('div', null, 'activity-meta');
  meta.append(element('span', group.client || '已移除的连接', 'activity-client'), element('span', span(group.end - group.start)));
  main.append(title, meta);
  const count = element('div', null, 'activity-count');
  count.append(element('span', `${numbers.format(group.calls)} 次`));
  if (group.failures) count.append(element('span', `${numbers.format(group.failures)} 次失败`, 'activity-failures'));
  summary.append(when, main, count, chevron());
  const body = element('div', null, 'activity-body');
  details.append(summary, body);
  details.addEventListener('toggle', () => { if (details.open) void loadSteps(details, group, body); });
  return details;
}

function appendGroups(groups) {
  for (const group of groups) {
    const key = dayKey.format(group.start);
    let day = entries.lastElementChild;
    if (day?.dataset.day !== key) {
      day = element('section', null, 'activity-day');
      day.dataset.day = key;
      day.append(element('h4', `${dayLabel.format(group.start)} ${weekday.format(group.start)}`), element('div', null, 'activity-list'));
      entries.append(day);
    }
    const row = activityRow(group);
    day.lastElementChild.append(row);
    if (entries.querySelectorAll('.activity').length > FIRST_ROWS && !logLoaded) { row.hidden = true; hiddenRows.push(row); }
  }
  for (const day of entries.children) day.hidden = [...day.querySelectorAll('.activity')].every(row => row.hidden);
}

function updateMore() {
  more.hidden = !hiddenRows.length && !cursor;
  more.textContent = '显示更多';
}

async function loadLog() {
  if (!report || logBusy) return;
  if (hiddenRows.length) {
    hiddenRows.splice(0).forEach(row => { row.hidden = false; });
    for (const day of entries.children) day.hidden = false;
    updateMore();
    return;
  }
  if (logLoaded && !cursor) return;
  const { signal } = activeRequest;
  if (report.detailCoverage === 'expired' || !report.totals.calls) {
    logLoaded = true;
    logStatus.hidden = false;
    logStatus.textContent = report.detailCoverage === 'expired' ? '这个月的调用明细已过期，只保留上方的汇总。' : '本月没有调用记录。';
    return;
  }
  logBusy = true;
  more.disabled = true;
  if (!entries.childElementCount) {
    logStatus.hidden = false;
    logStatus.replaceChildren(loadingIndicator('加载调用活动'));
  }
  try {
    const params = { month: report.month, view: 'groups', ...(snapshot ? { snapshot } : {}), ...(cursor ? { before: cursor } : {}) };
    const result = await get('/sharingnotes/api/study-report/mcp', params, signal);
    if (signal.aborted) return;
    snapshot = result.snapshot;
    appendGroups(result.groups);
    cursor = result.nextCursor;
    logLoaded = true;
    logStatus.textContent = entries.childElementCount ? '' : '没有仍在保留期内的调用明细。';
    logStatus.hidden = Boolean(entries.childElementCount);
    updateMore();
  } catch (error) {
    if (signal.aborted) return;
    logStatus.hidden = false;
    logStatus.textContent = error.name === 'TimeoutError' ? '调用活动加载超时' : error.message;
    more.textContent = '重新加载';
    more.hidden = false;
  } finally {
    if (!signal.aborted) {
      logBusy = false;
      more.disabled = false;
    }
  }
}

async function loadReport(month = '') {
  activeRequest?.abort();
  activeRequest = new AbortController();
  const { signal } = activeRequest;
  report = null;
  cursor = null;
  snapshot = null;
  hiddenRows = [];
  logLoaded = false;
  logBusy = false;
  entries.replaceChildren();
  logStatus.hidden = more.hidden = retry.hidden = content.hidden = true;
  status.hidden = false;
  status.replaceChildren(loadingIndicator('生成月报'));
  try {
    const data = await get('/sharingnotes/api/study-report', month ? { month } : {}, signal);
    if (signal.aborted) return;
    showReport(data);
    if (location.hash === '#report-ai') $('report-ai').scrollIntoView();
    report = data;
    status.hidden = true;
    void loadLog();
  } catch (error) {
    if (signal.aborted) return;
    status.textContent = error.name === 'TimeoutError' ? '学习月报加载超时' : error.message;
    retry.hidden = false;
  }
}

const fromLocation = () => loadReport(new URLSearchParams(location.search).get('month') || '');
monthSelect.addEventListener('change', () => {
  const url = new URL(location.href);
  url.searchParams.set('month', monthSelect.value);
  history.replaceState(null, '', url);
  void loadReport(monthSelect.value);
});
retry.addEventListener('click', fromLocation);
more.addEventListener('click', loadLog);
window.addEventListener('pagehide', () => {
  activeRequest?.abort();
  content.hidden = true;
});
window.addEventListener('pageshow', event => { if (event.persisted) void fromLocation(); });
void fromLocation();
