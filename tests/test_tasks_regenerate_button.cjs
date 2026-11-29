const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('failed summary groupCard surfaces regenerate button prominently on material deadlocks', () => {
  const source = fs.readFileSync(path.join(__dirname, '../static/js/tasks.js'), 'utf8');
  const snippet = source.slice(
    source.indexOf('function reviewIssueDetails('),
    source.indexOf('function groupSection('),
  );
  const context = {
    labels: { running: '进行中', failed: '失败', paused: '已暂停' },
    actionLabels: { continue: '继续', retry: '重试', regenerate: '重新生成', pause: '暂停', cancel: '取消' },
    state: { selected: new Set(), busy: false },
    active: new Set(['running', 'queued', 'waiting_retry', 'stopping']),
    esc: (text) => String(text ?? ''),
    dateLabel: () => '',
    friendlyError: (task) => String(task?.error || ''),
    operationLabel: () => '',
    taskProgressView: () => ({ index: 0, steps: ['核对资料', '梳理知识', '编写图文', '逐页审查', '保存'], label: '准备配图', percent: null, count: '步骤 1/5' }),
    aiActivityView: () => null,
    legacyMineruProgress: () => null,
    mineruEstimateLabel: () => '',
    resourceStatus: () => null,
    leadingTask: (group) => group.current_tasks[0] || group.history?.at(-1) || {},
  };
  vm.createContext(context);
  vm.runInContext(snippet, context);

  const deadlockTask = {
    id: 'summary:lesson1',
    type: 'summary',
    label: '课后复习笔记',
    status: 'failed',
    error: '本节需要教学配图，但尚未取得合适原图；成果保留待补选',
    actions: ['continue', 'retry', 'regenerate', 'cancel'],
  };
  const deadlockHtml = context.groupCard({
    id: 'recording:lesson1',
    category: '微机原理',
    title: '8086中断系统与8259A可编程中断控制器',
    status: 'failed',
    recording_id: 'lesson1',
    result_url: '/library?recording=lesson1',
    current_tasks: [deadlockTask],
    history: [],
    errors: [{ id: deadlockTask.id, error: deadlockTask.error }],
  });
  const focusBlock = deadlockHtml.slice(deadlockHtml.indexOf('class="focus-actions"'), deadlockHtml.indexOf('<details class="group-details"'));
  assert.match(focusBlock, /<button data-action="regenerate" class="ui-button primary"[^>]*>重新生成<\/button>/);
  assert.match(focusBlock, /<button data-action="continue" class="ui-button\s*"[^>]*>继续<\/button>/);

  const networkTask = {
    id: 'summary:lesson2',
    type: 'summary',
    label: '课后复习笔记',
    status: 'failed',
    error: '模型服务临时限流。',
    actions: ['continue', 'retry', 'regenerate', 'cancel'],
  };
  const networkHtml = context.groupCard({
    id: 'recording:lesson2',
    category: '微机原理',
    title: '普通失败',
    status: 'failed',
    recording_id: 'lesson2',
    result_url: '/library?recording=lesson2',
    current_tasks: [networkTask],
    history: [],
    errors: [{ id: networkTask.id, error: networkTask.error }],
  });
  const networkFocus = networkHtml.slice(networkHtml.indexOf('class="focus-actions"'), networkHtml.indexOf('<details class="group-details"'));
  assert.match(networkFocus, /<button data-action="continue" class="ui-button primary"[^>]*>继续<\/button>/);
  assert.match(networkFocus, /<button data-action="regenerate" class="ui-button"[^>]*>重新生成<\/button>/);

  const noFiguresDone = {
    id: 'summary:lesson3',
    type: 'summary',
    label: '课后复习笔记',
    status: 'completed',
    stage: '已完成（暂缺配图）',
    figures_pending: true,
    figures_pending_reason: '暂缺配图：当前课件中未找到合适教学图，已先按无图生成；待补传课件后重新生成',
    actions: [],
  };
  const noFiguresHtml = context.groupCard({
    id: 'recording:lesson3',
    category: '物理光学',
    title: '第五章衍射',
    status: 'completed',
    recording_id: 'lesson3',
    result_url: '/library?recording=lesson3',
    current_tasks: [],
    history: [noFiguresDone],
    errors: [],
  });
  assert.match(noFiguresHtml, /已按无图整理上线 · 暂缺配图/);
  assert.match(noFiguresHtml, /<p class="group-notice">暂缺配图：当前课件中未找到合适教学图/);
  assert.match(noFiguresHtml, /已完成 · 暂缺配图/);
});
