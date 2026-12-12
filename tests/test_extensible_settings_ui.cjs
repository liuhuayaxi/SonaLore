const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..');

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add(...names) { names.forEach(n => set.add(n)); },
    remove(...names) { names.forEach(n => set.delete(n)); },
    toggle(name, force) {
      const shouldAdd = force === undefined ? !set.has(name) : Boolean(force);
      if (shouldAdd) set.add(name); else set.delete(name);
      return shouldAdd;
    },
    contains(name) { return set.has(name); },
  };
}

function makeElement(tag = 'div', props = {}) {
  const listeners = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: props.id || '',
    type: props.type || '',
    value: props.value ?? '',
    checked: Boolean(props.checked),
    disabled: Boolean(props.disabled),
    hidden: Boolean(props.hidden),
    open: Boolean(props.open),
    placeholder: props.placeholder || '',
    textContent: props.textContent || '',
    dataset: {...(props.dataset || {})},
    files: props.files || [],
    children: [],
    attributes: {},
    classList: makeClassList(props.classes || []),
    addEventListener(event, fn) {
      (listeners[event] ||= []).push(fn);
    },
    async dispatch(event) {
      for (const fn of listeners[event] || []) {
        await fn({target: el, currentTarget: el});
      }
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    removeAttribute(k) { delete this.attributes[k]; },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = [...nodes]; },
    getClientRects() { return this.hidden ? [] : [{width: 100, height: 40}]; },
  };
  return el;
}

test('static/index.html contains all extensible settings DOM IDs', () => {
  const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8');
  const requiredIds = [
    // Multi-backend backup
    'driveBackupSettings',
    'driveBackendSelect',
    'driveBackupAccount',
    'driveOption-pdf',
    'driveOption-transcripts',
    'driveOption-notes',
    'driveOption-yuketang',
    'driveOption-automatic',
    'driveBackupInterval',
    'driveBackupStart',
    'driveBackupFolder',
    'driveBackupSave',
    'driveBackupStop',
    'driveBackupAutoOff',
    'driveBackupProgress',
    'driveBackupStatus',
    'driveBackupLastSuccess',
    'driveBackupDetails',
    'driveBackupPreview',
    'driveBackupSetup',
    'driveBackupConnect',
    'driveBackupAuthLink',
    'driveBackupCancelAuth',
    'driveBackupCredentials',
    'driveWebdavUrl',
    'driveWebdavUsername',
    'driveWebdavPassword',
    'driveWebdavRoot',
    'driveS3Endpoint',
    'driveS3Region',
    'driveS3Bucket',
    'driveS3AccessKey',
    'driveS3SecretKey',
    'driveS3Prefix',
    'driveS3PathStyle',
    'driveLocalTargetDir',
    'driveBackupTestConn',
    // Pluggable ASR settings
    'asrProviderSettings',
    'asrProviderType',
    'asrLocalModelPath',
    'asrOpenaiPreset',
    'asrOpenaiBaseUrl',
    'asrOpenaiModel',
    'asrOpenaiApiKey',
    'asrCustomEndpoint',
    'asrCustomModel',
    'asrCustomAuthHeader',
    'asrCustomApiKey',
    'asrFallbackToLocal',
    'saveAsrSettings',
    'testAsrSettings',
    'asrSettingsStatus',
    // Course & video source plugins
    'coursePluginsSettings',
    'coursePluginsList',
    'saveCoursePlugins',
    'reloadCoursePlugins',
    'addCustomProviderPanel',
    'customProviderName',
    'customProviderId',
    'customProviderMode',
    'customProviderResolver',
    'customProviderTarget',
    'customProviderHeaders',
    'customProviderCookie',
    'addCustomProviderBtn',
    'coursePluginsStatus',
  ];
  for (const id of requiredIds) {
    assert.match(html, new RegExp(`id="${id}"`), `Missing #${id} in static/index.html`);
  }
});

test('asr-settings.js loads, switches sections, applies presets, saves, and tests', async () => {
  const byIdMap = {
    asrProviderType: makeElement('select', {id: 'asrProviderType', value: 'local'}),
    asrLocalModelPath: makeElement('input', {id: 'asrLocalModelPath', value: ''}),
    asrOpenaiPreset: makeElement('select', {id: 'asrOpenaiPreset', value: ''}),
    asrOpenaiBaseUrl: makeElement('input', {id: 'asrOpenaiBaseUrl', value: 'https://api.openai.com/v1'}),
    asrOpenaiModel: makeElement('input', {id: 'asrOpenaiModel', value: 'gpt-4o-mini-transcribe'}),
    asrOpenaiApiKey: makeElement('input', {id: 'asrOpenaiApiKey', type: 'password', value: ''}),
    asrOpenaiKeyHint: makeElement('small', {id: 'asrOpenaiKeyHint'}),
    asrCustomEndpoint: makeElement('input', {id: 'asrCustomEndpoint', value: ''}),
    asrCustomModel: makeElement('input', {id: 'asrCustomModel', value: ''}),
    asrCustomAuthHeader: makeElement('input', {id: 'asrCustomAuthHeader', value: 'Authorization'}),
    asrCustomApiKey: makeElement('input', {id: 'asrCustomApiKey', type: 'password', value: ''}),
    asrCustomKeyHint: makeElement('small', {id: 'asrCustomKeyHint'}),
    asrFallbackToLocal: makeElement('input', {id: 'asrFallbackToLocal', type: 'checkbox', checked: false}),
    saveAsrSettings: makeElement('button', {id: 'saveAsrSettings'}),
    testAsrSettings: makeElement('button', {id: 'testAsrSettings'}),
    asrSettingsStatus: makeElement('p', {id: 'asrSettingsStatus'}),
  };
  const sections = {
    local: makeElement('div', {dataset: {asrSection: 'local'}}),
    openai_api: makeElement('div', {dataset: {asrSection: 'openai_api'}, classes: ['hidden'], hidden: true}),
    custom_api: makeElement('div', {dataset: {asrSection: 'custom_api'}, classes: ['hidden'], hidden: true}),
  };
  const panel = makeElement('section', {id: 'asrProviderSettings', hidden: true});
  panel.querySelectorAll = sel => {
    if (sel === '[data-asr-section]') return Object.values(sections);
    return [];
  };

  const calls = [];
  const serverState = {
    provider: 'local',
    local_model_path: '',
    default_local_model_path: '/models/Qwen3-ASR-1.7B',
    fallback_to_local: false,
    openai_api: {
      base_url: 'https://api.openai.com/v1',
      model: 'gpt-4o-mini-transcribe',
      has_api_key: false,
      key_hint: '',
    },
    custom_api: {
      endpoint: '',
      model: '',
      auth_header: 'Authorization',
      has_api_key: false,
      key_hint: '',
    },
    runtime: {active_model: 'Qwen3-ASR-1.7B'},
  };

  const mockFetch = async (url, opts = {}) => {
    calls.push({url, opts});
    const method = opts.method || 'GET';
    if (url === '/api/asr/settings' && method === 'GET') {
      return {ok: true, json: async () => ({...serverState, settings: {...serverState}})};
    }
    if (url === '/api/asr/settings' && method === 'PUT') {
      const body = JSON.parse(opts.body);
      serverState.provider = body.provider;
      serverState.local_model_path = body.local_model_path;
      serverState.fallback_to_local = body.fallback_to_local;
      Object.assign(serverState.openai_api, body.openai_api);
      if (body.openai_api?.api_key) {
        serverState.openai_api.has_api_key = true;
        serverState.openai_api.key_hint = 'sk-...1234';
      }
      Object.assign(serverState.custom_api, body.custom_api);
      serverState.runtime.active_model = body.provider === 'openai_api' ? body.openai_api.model : 'custom-asr';
      return {ok: true, json: async () => ({...serverState, settings: {...serverState}})};
    }
    if (url === '/api/asr/settings/test' && method === 'POST') {
      const body = JSON.parse(opts.body);
      return {
        ok: true,
        json: async () => ({
          ok: true,
          provider: body.provider,
          model: body.openai_api?.model || 'custom-asr',
          detail: `接口连接成功（${body.openai_api?.model || body.custom_api?.endpoint}）`,
        }),
      };
    }
    throw new Error(`Unexpected request: ${method} ${url}`);
  };

  const code = fs
    .readFileSync(path.join(ROOT, 'static/js/asr-settings.js'), 'utf8')
    .replace(/export function/g, 'function');
  const ctx = vm.createContext({
    document: {
      getElementById: id => byIdMap[id] || null,
      addEventListener() {},
    },
    fetch: mockFetch,
  });
  vm.runInContext(code, ctx);
  const ctrl = ctx.createAsrSettings(panel, mockFetch);

  await ctrl.load();
  assert.equal(calls.length, 1);
  assert.equal(sections.local.hidden, false);
  assert.equal(sections.openai_api.hidden, true);
  assert.match(byIdMap.asrLocalModelPath.placeholder, /Qwen3-ASR-1\.7B/);

  // Switch to openai_api and apply siliconflow preset
  byIdMap.asrProviderType.value = 'openai_api';
  await byIdMap.asrProviderType.dispatch('change');
  assert.equal(sections.local.hidden, true);
  assert.equal(sections.openai_api.hidden, false);

  byIdMap.asrOpenaiPreset.value = 'siliconflow_sensevoice';
  await byIdMap.asrOpenaiPreset.dispatch('change');
  assert.equal(byIdMap.asrOpenaiBaseUrl.value, 'https://api.siliconflow.cn/v1');
  assert.equal(byIdMap.asrOpenaiModel.value, 'FunAudioLLM/SenseVoiceSmall');

  byIdMap.asrOpenaiApiKey.value = 'sk-test-secret-1234';
  byIdMap.asrFallbackToLocal.checked = true;
  await byIdMap.saveAsrSettings.dispatch('click');
  const putCall = calls.find(c => c.opts.method === 'PUT');
  assert.ok(putCall);
  const savedBody = JSON.parse(putCall.opts.body);
  assert.equal(savedBody.provider, 'openai_api');
  assert.equal(savedBody.fallback_to_local, true);
  assert.equal(savedBody.openai_api.base_url, 'https://api.siliconflow.cn/v1');
  assert.equal(savedBody.openai_api.model, 'FunAudioLLM/SenseVoiceSmall');
  assert.equal(savedBody.openai_api.api_key, 'sk-test-secret-1234');
  assert.equal(byIdMap.asrOpenaiApiKey.value, '');
  assert.match(byIdMap.asrOpenaiKeyHint.textContent, /sk-\.\.\.1234/);
  assert.match(byIdMap.asrSettingsStatus.textContent, /已保存/);

  // Switch to custom_api and test connection
  byIdMap.asrProviderType.value = 'custom_api';
  await byIdMap.asrProviderType.dispatch('change');
  assert.equal(sections.custom_api.hidden, false);
  byIdMap.asrCustomEndpoint.value = 'http://127.0.0.1:9000/asr';
  await byIdMap.testAsrSettings.dispatch('click');
  const testCall = calls.find(c => c.url === '/api/asr/settings/test');
  assert.ok(testCall);
  assert.match(byIdMap.asrSettingsStatus.textContent, /接口连接成功/);
});

test('provider-plugins.js loads plugins, toggles/reorders, adds custom video source, and deletes it', async () => {
  const byIdMap = {
    coursePluginsList: makeElement('div', {id: 'coursePluginsList'}),
    saveCoursePlugins: makeElement('button', {id: 'saveCoursePlugins'}),
    reloadCoursePlugins: makeElement('button', {id: 'reloadCoursePlugins'}),
    addCustomProviderBtn: makeElement('button', {id: 'addCustomProviderBtn'}),
    coursePluginsStatus: makeElement('p', {id: 'coursePluginsStatus'}),
    coursePluginsDirHint: makeElement('small', {id: 'coursePluginsDirHint'}),
    customProviderName: makeElement('input', {id: 'customProviderName', value: ''}),
    customProviderId: makeElement('input', {id: 'customProviderId', value: ''}),
    customProviderMode: makeElement('select', {id: 'customProviderMode', value: 'video_direct_no_asr'}),
    customProviderResolver: makeElement('select', {id: 'customProviderResolver', value: 'command'}),
    customProviderTarget: makeElement('input', {id: 'customProviderTarget', value: ''}),
    customProviderHeaders: makeElement('input', {id: 'customProviderHeaders', value: ''}),
    customProviderCookie: makeElement('input', {id: 'customProviderCookie', value: ''}),
  };
  const panel = makeElement('section', {id: 'coursePluginsSettings', hidden: true});

  let serverProviders = [
    {
      id: 'njupt_smartclass',
      name: '南邮智能课堂',
      short_label: '南邮智能课堂',
      builtin: true,
      custom: false,
      enabled: true,
      default_import_mode: 'audio_asr_plus_vga',
      capabilities: {import_modes: ['audio_asr_plus_vga', 'video_direct_no_asr', 'slides_only']},
    },
    {
      id: 'bilibili',
      name: 'Bilibili 视频/网课',
      short_label: 'B站视频',
      builtin: true,
      custom: false,
      enabled: true,
      default_import_mode: 'audio_asr_plus_vga',
      capabilities: {import_modes: ['audio_asr_plus_vga', 'video_direct_no_asr', 'slides_only']},
    },
  ];
  const calls = [];
  const mockFetch = async (url, opts = {}) => {
    calls.push({url, opts});
    assert.equal(opts.headers['X-SonaLore-Client'], 'smartclass');
    const method = opts.method || 'GET';
    if (url === '/course/api/providers/settings' && method === 'GET') {
      return {
        ok: true,
        json: async () => ({
          providers: serverProviders,
          settings: {enabled: {}, order: [], default_modes: {}},
          plugins_dir: '/private/local-data/providers/plugins',
        }),
      };
    }
    if (url === '/course/api/providers/settings' && method === 'PUT') {
      const body = JSON.parse(opts.body);
      serverProviders = body.order.map(id => {
        const found = serverProviders.find(p => p.id === id);
        return {
          ...found,
          enabled: body.enabled[id],
          default_import_mode: body.default_modes[id] || found.default_import_mode,
        };
      });
      return {ok: true, json: async () => ({saved: true, providers: serverProviders})};
    }
    if (url === '/course/api/providers/custom' && method === 'POST') {
      const body = JSON.parse(opts.body);
      const created = {
        id: body.id || 'custom_mooc',
        name: body.name,
        short_label: body.short_label,
        builtin: false,
        custom: true,
        enabled: true,
        default_import_mode: body.default_import_mode,
        capabilities: {import_modes: ['audio_asr_plus_vga', 'video_direct_no_asr', 'slides_only']},
      };
      serverProviders.push(created);
      return {ok: true, json: async () => ({saved: true, provider: created, providers: serverProviders})};
    }
    if (url.startsWith('/course/api/providers/custom/') && method === 'DELETE') {
      const pid = decodeURIComponent(url.split('/').pop());
      serverProviders = serverProviders.filter(p => p.id !== pid);
      return {ok: true, json: async () => ({deleted: true, provider_id: pid, providers: serverProviders})};
    }
    throw new Error(`Unexpected request: ${method} ${url}`);
  };

  const code = fs
    .readFileSync(path.join(ROOT, 'static/js/provider-plugins.js'), 'utf8')
    .replace(/export function/g, 'function');
  const ctx = vm.createContext({
    document: {
      getElementById: id => byIdMap[id] || null,
      createElement: tag => makeElement(tag),
      addEventListener() {},
    },
    fetch: mockFetch,
  });
  vm.runInContext(code, ctx);
  const ctrl = ctx.createProviderPlugins(panel, mockFetch);

  await ctrl.load();
  assert.equal(ctrl.getProviders().length, 2);
  assert.match(byIdMap.coursePluginsDirHint.textContent, /providers\/plugins/);

  // Reorder and toggle Bilibili import mode, then save
  ctrl.moveProvider(1, -1);
  assert.equal(ctrl.getProviders()[0].id, 'bilibili');
  await byIdMap.saveCoursePlugins.dispatch('click');
  const putCall = calls.find(c => c.opts.method === 'PUT');
  assert.ok(putCall);
  assert.deepEqual(JSON.parse(putCall.opts.body).order, ['bilibili', 'njupt_smartclass']);

  // Add a custom provider with command resolver
  byIdMap.customProviderName.value = '校园慕课录播';
  byIdMap.customProviderId.value = 'campus_mooc';
  byIdMap.customProviderMode.value = 'video_direct_no_asr';
  byIdMap.customProviderResolver.value = 'command';
  byIdMap.customProviderTarget.value = 'yt-dlp -g {url}';
  byIdMap.customProviderHeaders.value = '{"Referer": "https://mooc.example.edu.cn"}';
  await byIdMap.addCustomProviderBtn.dispatch('click');

  const postCustom = calls.find(c => c.url === '/course/api/providers/custom');
  assert.ok(postCustom);
  const customPayload = JSON.parse(postCustom.opts.body);
  assert.equal(customPayload.id, 'campus_mooc');
  assert.equal(customPayload.resolver_type, 'command');
  assert.equal(customPayload.command_template, 'yt-dlp -g {url}');
  assert.equal(customPayload.default_import_mode, 'video_direct_no_asr');
  assert.equal(ctrl.getProviders().length, 3);

  // Delete the custom provider
  await ctrl.removeCustomProvider('campus_mooc');
  assert.equal(ctrl.getProviders().length, 2);
  assert.match(byIdMap.coursePluginsStatus.textContent, /已删除自定义来源 campus_mooc/);

  // Add a custom provider with direct_media resolver
  byIdMap.customProviderName.value = '直链MP4课程';
  byIdMap.customProviderId.value = 'direct_mp4';
  byIdMap.customProviderMode.value = 'video_direct_no_asr';
  byIdMap.customProviderResolver.value = 'direct_media';
  byIdMap.customProviderTarget.value = '';
  await byIdMap.addCustomProviderBtn.dispatch('click');
  assert.equal(ctrl.getProviders().length, 3);
  assert.equal(ctrl.getProviders()[2].id, 'direct_mp4');
});

test('drive-backup.js preserves Google Drive status and supports webdav, s3, and local_dir', async () => {
  const byIdMap = {
    driveBackupSettings: makeElement('section', {id: 'driveBackupSettings'}),
    driveBackendSelect: makeElement('select', {id: 'driveBackendSelect', value: 'google_drive'}),
    driveBackupStatus: makeElement('p', {id: 'driveBackupStatus'}),
    driveBackupAccount: makeElement('p', {id: 'driveBackupAccount'}),
    driveBackupDetails: makeElement('ul', {id: 'driveBackupDetails'}),
    driveBackupProgress: makeElement('progress', {id: 'driveBackupProgress'}),
    driveBackupFolder: makeElement('a', {id: 'driveBackupFolder'}),
    driveBackupAuthLink: makeElement('a', {id: 'driveBackupAuthLink'}),
    driveBackupCredentials: makeElement('input', {id: 'driveBackupCredentials', type: 'file'}),
    driveBackupPreview: makeElement('details', {id: 'driveBackupPreview', open: false}),
    driveBackupPreviewSummary: makeElement('summary', {id: 'driveBackupPreviewSummary'}),
    driveBackupPreviewList: makeElement('ul', {id: 'driveBackupPreviewList'}),
    driveBackupSetup: makeElement('details', {id: 'driveBackupSetup', open: false}),
    driveBackupConnect: makeElement('button', {id: 'driveBackupConnect', dataset: {driveAction: 'connect'}}),
    driveBackupCancelAuth: makeElement('button', {id: 'driveBackupCancelAuth', dataset: {driveAction: 'cancel-auth'}}),
    driveBackupStart: makeElement('button', {id: 'driveBackupStart', dataset: {driveAction: 'start'}}),
    driveBackupSave: makeElement('button', {id: 'driveBackupSave', dataset: {driveAction: 'configure'}}),
    driveBackupStop: makeElement('button', {id: 'driveBackupStop', dataset: {driveAction: 'stop'}}),
    driveBackupAutoOff: makeElement('button', {id: 'driveBackupAutoOff', dataset: {driveAction: 'auto-off'}}),
    driveBackupTestConn: makeElement('button', {id: 'driveBackupTestConn', dataset: {driveAction: 'test-connection'}}),
    driveBackupLastSuccess: makeElement('small', {id: 'driveBackupLastSuccess'}),
    'driveOption-pdf': makeElement('input', {id: 'driveOption-pdf', type: 'checkbox', checked: true}),
    'driveOption-transcripts': makeElement('input', {id: 'driveOption-transcripts', type: 'checkbox', checked: true}),
    'driveOption-notes': makeElement('input', {id: 'driveOption-notes', type: 'checkbox', checked: false}),
    'driveOption-yuketang': makeElement('input', {id: 'driveOption-yuketang', type: 'checkbox', checked: true}),
    'driveOption-automatic': makeElement('input', {id: 'driveOption-automatic', type: 'checkbox', checked: false}),
    driveBackupInterval: makeElement('select', {id: 'driveBackupInterval', value: '10'}),
    driveWebdavUrl: makeElement('input', {id: 'driveWebdavUrl', value: ''}),
    driveWebdavUsername: makeElement('input', {id: 'driveWebdavUsername', value: ''}),
    driveWebdavPassword: makeElement('input', {id: 'driveWebdavPassword', type: 'password', value: ''}),
    driveWebdavRoot: makeElement('input', {id: 'driveWebdavRoot', value: 'SonaLore备份'}),
    driveS3Endpoint: makeElement('input', {id: 'driveS3Endpoint', value: ''}),
    driveS3Region: makeElement('input', {id: 'driveS3Region', value: 'auto'}),
    driveS3Bucket: makeElement('input', {id: 'driveS3Bucket', value: ''}),
    driveS3AccessKey: makeElement('input', {id: 'driveS3AccessKey', value: ''}),
    driveS3SecretKey: makeElement('input', {id: 'driveS3SecretKey', type: 'password', value: ''}),
    driveS3Prefix: makeElement('input', {id: 'driveS3Prefix', value: 'SonaLore备份'}),
    driveS3PathStyle: makeElement('input', {id: 'driveS3PathStyle', type: 'checkbox', checked: false}),
    driveLocalTargetDir: makeElement('input', {id: 'driveLocalTargetDir', value: ''}),
  };

  const backendSections = {
    google_drive: makeElement('div', {dataset: {driveBackendSection: 'google_drive'}}),
    webdav: makeElement('div', {dataset: {driveBackendSection: 'webdav'}, classes: ['hidden']}),
    s3: makeElement('div', {dataset: {driveBackendSection: 's3'}, classes: ['hidden']}),
    local_dir: makeElement('div', {dataset: {driveBackendSection: 'local_dir'}, classes: ['hidden']}),
  };

  const actionButtons = [
    byIdMap.driveBackupConnect,
    byIdMap.driveBackupCancelAuth,
    byIdMap.driveBackupStart,
    byIdMap.driveBackupSave,
    byIdMap.driveBackupStop,
    byIdMap.driveBackupAutoOff,
    byIdMap.driveBackupTestConn,
  ];
  const allInputs = Object.values(byIdMap).filter(el => ['INPUT', 'SELECT'].includes(el.tagName));

  byIdMap.driveBackupSettings.querySelectorAll = sel => {
    if (sel === '[data-drive-action]') return actionButtons;
    if (sel === 'input,select') return allInputs;
    if (sel === '[data-drive-backend-section]') return Object.values(backendSections);
    return [];
  };

  const state = {
    options: {pdf: true, transcripts: true, notes: false, yuketang: true, automatic: false, interval_minutes: 60},
    connected: false,
    configured: false,
    busy: false,
    authorizing: false,
    account: {},
    job: null,
  };
  const calls = [];
  const mockFetch = async (url, opts = {}) => {
    calls.push({url, opts});
    if (url === '/api/library/drive/configure') {
      const body = JSON.parse(opts.body);
      state.backend = body.backend;
      state.configured = true;
      state.connected = true;
      if (body.backend === 'webdav') {
        state.account = {name: 'WebDAV · dav.example.com', email: body.webdav.username};
        state.backends = {webdav: {config: {...body.webdav, has_password: true}}};
      } else if (body.backend === 's3') {
        state.account = {name: `S3 · ${body.s3.bucket}`, email: 's3.example.com'};
        state.backends = {s3: {config: {...body.s3, has_secret_key: true}}};
      } else if (body.backend === 'local_dir') {
        state.account = {name: '本地目录 · Backup', email: body.local_dir.target_dir};
        state.backends = {local_dir: {config: body.local_dir}};
      }
    }
    return {ok: true, json: async () => ({...state})};
  };

  const code = fs
    .readFileSync(path.join(ROOT, 'static/js/drive-backup.js'), 'utf8')
    .replace(/import\s+\{createVisiblePoll\}\s+from\s+'\.\/visible-poll\.js';/, '')
    .replace(/export function/g, 'function');
  const ctx = vm.createContext({
    document: {
      getElementById: id => byIdMap[id] || null,
      createElement: tag => makeElement(tag),
    },
    AbortSignal: {timeout: () => undefined},
    window: {open: () => null},
    URL,
    createVisiblePoll: ({run}) => ({wake: () => run(), schedule() {}}),
    fetch: mockFetch,
  });
  vm.runInContext(code, ctx);
  const ctrl = ctx.createDriveBackup(mockFetch);
  await ctrl.refresh();

  // Default Google Drive status text is preserved 100%
  assert.equal(byIdMap.driveBackupStatus.textContent, '连接 Google 账号后即可备份资料。');
  assert.equal(backendSections.google_drive.classList.contains('hidden'), false);
  assert.equal(backendSections.webdav.classList.contains('hidden'), true);

  // Switch to WebDAV and configure
  byIdMap.driveBackendSelect.value = 'webdav';
  await byIdMap.driveBackendSelect.dispatch('change');
  assert.equal(backendSections.google_drive.classList.contains('hidden'), true);
  assert.equal(backendSections.webdav.classList.contains('hidden'), false);
  assert.equal(byIdMap.driveBackupSave.classList.contains('hidden'), false);

  byIdMap.driveWebdavUrl.value = 'https://dav.example.com/dav/';
  byIdMap.driveWebdavUsername.value = 'alice';
  byIdMap.driveWebdavPassword.value = 'secret-pass';
  byIdMap.driveWebdavRoot.value = 'SonaLore备份';
  await byIdMap.driveBackupSave.dispatch('click');

  const cfgCall = calls.find(c => c.url === '/api/library/drive/configure');
  assert.ok(cfgCall);
  const cfgBody = JSON.parse(cfgCall.opts.body);
  assert.equal(cfgBody.backend, 'webdav');
  assert.equal(cfgBody.webdav.url, 'https://dav.example.com/dav/');
  assert.equal(cfgBody.webdav.username, 'alice');
  assert.equal(cfgBody.webdav.password, 'secret-pass');
  assert.equal(byIdMap.driveWebdavPassword.value, '');
  assert.match(byIdMap.driveBackupAccount.textContent, /WebDAV/);

  // Switch to S3 and test-connection (auto-saves dirty changes then tests)
  byIdMap.driveBackendSelect.value = 's3';
  await byIdMap.driveBackendSelect.dispatch('change');
  assert.equal(backendSections.s3.classList.contains('hidden'), false);
  byIdMap.driveS3Endpoint.value = 'https://s3.example.com';
  byIdMap.driveS3Bucket.value = 'notes-bucket';
  byIdMap.driveS3AccessKey.value = 'AKIA123';
  byIdMap.driveS3SecretKey.value = 'SECRET456';
  await byIdMap.driveBackupTestConn.dispatch('click');

  assert.ok(calls.some(c => c.url === '/api/library/drive/test-connection'));
  assert.match(byIdMap.driveBackupStatus.textContent, /连接测试成功/);

  // Switch to local_dir and configure
  byIdMap.driveBackendSelect.value = 'local_dir';
  await byIdMap.driveBackendSelect.dispatch('change');
  assert.equal(backendSections.local_dir.classList.contains('hidden'), false);
  byIdMap.driveLocalTargetDir.value = '/Volumes/Backup/SonaLore备份';
  await byIdMap.driveBackupSave.dispatch('click');
  const localCfgCall = calls.filter(c => c.url === '/api/library/drive/configure').at(-1);
  assert.equal(JSON.parse(localCfgCall.opts.body).backend, 'local_dir');
  assert.equal(JSON.parse(localCfgCall.opts.body).local_dir.target_dir, '/Volumes/Backup/SonaLore备份');
  assert.match(byIdMap.driveBackupAccount.textContent, /本地目录/);
});
