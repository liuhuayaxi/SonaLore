const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

async function loadModule() {
  const target = path.join(__dirname, '../static/js/regenerate-materials.js');
  return import(pathToFileURL(target).href);
}

test('initialRegenerateMaterialState distinguishes auto VGA pin from manual choice', async () => {
  const { initialRegenerateMaterialState } = await loadModule();
  const autoVga = initialRegenerateMaterialState({
    selected: ['vga-id'],
    selection_source: '',
    has_transcript: true,
    materials: [{ id: 'vga-id', name: 'VGA.pdf' }, { id: 'ch5-id', name: '物理光学-第三章.pdf' }],
  });
  assert.equal(autoVga.mode, 'auto');
  assert.deepEqual(autoVga.checkedIds, []);
  assert.deepEqual(autoVga.priorIds, ['vga-id']);

  const manual = initialRegenerateMaterialState({
    selected: ['ch5-id'],
    selection_source: 'manual',
    has_transcript: true,
    materials: [{ id: 'vga-id', name: 'VGA.pdf' }, { id: 'ch5-id', name: '物理光学-第三章.pdf' }],
  });
  assert.equal(manual.mode, 'manual');
  assert.deepEqual(manual.checkedIds, ['ch5-id']);

  const slideOnly = initialRegenerateMaterialState({
    selected: null,
    selection_source: '',
    has_transcript: false,
    materials: [{ id: 'ch5-id', name: '物理光学-第三章.pdf' }],
  });
  assert.equal(slideOnly.mode, 'manual');
  assert.deepEqual(slideOnly.checkedIds, []);
});

test('sortPickerMaterials puts checked items and newest uploads first', async () => {
  const { sortPickerMaterials, formatConversionLabel } = await loadModule();
  const sorted = sortPickerMaterials([
    { id: 'old', name: '旧课件.pdf', created_at: '2026-10-13T10:00:00+08:00' },
    { id: 'new', name: '物理光学-第三章.pdf', created_at: '2026-11-29T12:42:46+08:00' },
    { id: 'checked-old', name: '已勾旧课件.pdf', created_at: '2026-10-01T10:00:00+08:00' },
  ], ['checked-old']);
  assert.deepEqual(sorted.map((item) => item.id), ['checked-old', 'new', 'old']);
  assert.equal(formatConversionLabel('completed'), 'AI 友好版已就绪');
  assert.equal(formatConversionLabel('running'), 'AI 友好版转换中');
  assert.equal(formatConversionLabel('none'), '原件');
});

test('buildMaterialHintText reflects prior manual, auto pin, and no-transcript states', async () => {
  const { buildMaterialHintText, initialRegenerateMaterialState } = await loadModule();
  const autoHint = buildMaterialHintText(initialRegenerateMaterialState({
    selected: ['vga'],
    selection_source: '',
    has_transcript: true,
    materials: [{ id: 'vga', name: 'VGA课件.pdf' }],
  }));
  assert.match(autoHint, /VGA课件\.pdf/);
  assert.match(autoHint, /自动重新匹配/);

  const manualHint = buildMaterialHintText(initialRegenerateMaterialState({
    selected: ['ch5'],
    selection_source: 'manual',
    has_transcript: true,
    materials: [{ id: 'ch5', name: '物理光学-第三章.pdf' }],
  }));
  assert.match(manualHint, /上次已手动指定：物理光学-第三章\.pdf/);
});

test('resolveRegenerateMaterialRequest enforces manual selection safely and clears only in auto mode', async () => {
  const { resolveRegenerateMaterialRequest } = await loadModule();

  const missingManual = resolveRegenerateMaterialRequest({
    mode: 'manual',
    checkedIds: [],
    completeMaterials: false,
    hasTranscript: true,
    materialsLoaded: true,
  });
  assert.equal(missingManual.ok, false);
  assert.match(missingManual.error, /至少勾选 1 份/);

  const stillLoading = resolveRegenerateMaterialRequest({
    mode: 'manual',
    checkedIds: ['ch5'],
    completeMaterials: false,
    hasTranscript: true,
    materialsLoaded: false,
  });
  assert.equal(stillLoading.ok, false);

  const manualValid = resolveRegenerateMaterialRequest({
    mode: 'manual',
    checkedIds: ['ch5', 'ch4', 'ch5'],
    completeMaterials: false,
    hasTranscript: true,
    materialsLoaded: true,
  });
  assert.deepEqual(manualValid, {
    ok: true,
    saveManualIds: ['ch5', 'ch4'],
    summaryOptions: {
      completeMaterials: false,
      regenerate: true,
      preservePendingMaterials: true,
    },
  });

  const completeForcesManual = resolveRegenerateMaterialRequest({
    mode: 'auto',
    checkedIds: ['ch5'],
    completeMaterials: true,
    hasTranscript: true,
    materialsLoaded: true,
  });
  assert.deepEqual(completeForcesManual, {
    ok: true,
    saveManualIds: ['ch5'],
    summaryOptions: {
      completeMaterials: true,
      regenerate: true,
      preservePendingMaterials: true,
    },
  });

  const autoValid = resolveRegenerateMaterialRequest({
    mode: 'auto',
    checkedIds: ['ch5'],
    completeMaterials: false,
    hasTranscript: true,
    materialsLoaded: true,
  });
  assert.deepEqual(autoValid, {
    ok: true,
    saveManualIds: null,
    summaryOptions: {
      completeMaterials: false,
      regenerate: true,
      preservePendingMaterials: false,
    },
  });

  const noTranscriptAuto = resolveRegenerateMaterialRequest({
    mode: 'auto',
    checkedIds: [],
    completeMaterials: false,
    hasTranscript: false,
    materialsLoaded: true,
  });
  assert.equal(noTranscriptAuto.ok, false);
});

test('outside regenerateSummaryDialog DOM and script tags are wired with fresh cache bust', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
  const appJs = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
  for (const id of [
    'id="regenerateSummaryDialog"',
    'id="regenerateMaterialHint"',
    'id="regenerateModeAuto"',
    'id="regenerateModeManual"',
    'id="regenerateMaterialsList"',
    'id="summaryCompleteMaterials"',
    'id="confirmRegenerateSummary"',
  ]) {
    assert.ok(html.includes(id), `missing ${id} in index.html`);
  }
  const appPreload = html.match(/rel="modulepreload" href="(\/static\/app\.js\?v=[^"]+)"/);
  const appScript = html.match(/<script src="(\/static\/app\.js\?v=[^"]+)"/);
  assert.ok(appPreload && appScript, 'the versioned app script is preloaded and executed');
  assert.equal(appPreload[1], appScript[1]);
  assert.match(html, /\/static\/styles\.css\?v=20261202-studio/);
  assert.match(appJs, /regenerate-materials\.js\?v=20261202-studio/);
  assert.match(appJs, /promptOverrides\.onAccepted\?\./);
});
