const BASE_URL = '/course/api/providers';

const MODE_LABELS = {
  audio_asr_plus_vga: '音视频转写 + 画面提取 + 笔记',
  video_direct_no_asr: '视频直提课件与板书（无语音 / 免转写）',
  slides_only: '仅提取画面 PDF',
};

export function createProviderPlugins(panel = document.getElementById('coursePluginsSettings'), request = fetch) {
  if (!panel) return null;
  const byId = id => document.getElementById(id);
  const listEl = byId('coursePluginsList');
  const saveBtn = byId('saveCoursePlugins');
  const reloadBtn = byId('reloadCoursePlugins');
  const addCustomBtn = byId('addCustomProviderBtn');
  const statusEl = byId('coursePluginsStatus');
  const dirHintEl = byId('coursePluginsDirHint');

  let busy = false;
  let providers = [];

  function setBusy(nextBusy) {
    busy = nextBusy;
    panel.setAttribute('aria-busy', String(busy));
    if (saveBtn) saveBtn.disabled = busy;
    if (reloadBtn) reloadBtn.disabled = busy;
    if (addCustomBtn) addCustomBtn.disabled = busy;
  }

  async function api(path, method = 'GET', payload = null) {
    const response = await request(BASE_URL + path, {
      method,
      cache: 'no-store',
      headers: {
        'Content-Type': 'application/json',
        'X-SonaLore-Client': 'smartclass',
      },
      ...(payload !== null ? {body: JSON.stringify(payload)} : {}),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(typeof data.detail === 'string' ? data.detail : '插件操作未完成');
    }
    return data;
  }

  function renderList() {
    if (!listEl) return;
    listEl.replaceChildren();
    providers.forEach((p, idx) => {
      const row = document.createElement('div');
      row.className = 'inline-setting wide provider-plugin-row';
      row.dataset.providerId = p.id;

      const toggleLabel = document.createElement('label');
      toggleLabel.className = 'settings-checkbox';
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.checked = p.enabled !== false;
      checkbox.dataset.pluginEnabled = p.id;
      checkbox.addEventListener('change', () => {
        p.enabled = checkbox.checked;
      });
      const titleSpan = document.createElement('span');
      const badgeText = p.custom ? '自定义来源' : p.builtin ? '内置插件' : '外部插件';
      titleSpan.textContent = `${p.name || p.short_label || p.id} (${p.id} · ${badgeText})`;
      toggleLabel.append(checkbox, titleSpan);

      const modeSelect = document.createElement('select');
      modeSelect.className = 'field-select';
      modeSelect.dataset.pluginMode = p.id;
      const supportedModes = Array.isArray(p.capabilities?.import_modes) && p.capabilities.import_modes.length
        ? p.capabilities.import_modes
        : Object.keys(MODE_LABELS);
      const currentMode = p.default_import_mode || p.capabilities?.default_import_mode || 'audio_asr_plus_vga';
      supportedModes.forEach(mode => {
        const opt = document.createElement('option');
        opt.value = mode;
        opt.textContent = MODE_LABELS[mode] || mode;
        if (mode === currentMode) opt.selected = true;
        modeSelect.append(opt);
      });
      modeSelect.addEventListener('change', () => {
        p.default_import_mode = modeSelect.value;
      });

      const upBtn = document.createElement('button');
      upBtn.type = 'button';
      upBtn.className = 'mini-button';
      upBtn.textContent = '上移';
      upBtn.disabled = idx === 0;
      upBtn.dataset.pluginMove = 'up';
      upBtn.addEventListener('click', () => moveProvider(idx, -1));

      const downBtn = document.createElement('button');
      downBtn.type = 'button';
      downBtn.className = 'mini-button';
      downBtn.textContent = '下移';
      downBtn.disabled = idx === providers.length - 1;
      downBtn.dataset.pluginMove = 'down';
      downBtn.addEventListener('click', () => moveProvider(idx, 1));

      row.append(toggleLabel, modeSelect, upBtn, downBtn);

      if (p.custom) {
        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'mini-button';
        delBtn.textContent = '删除';
        delBtn.dataset.pluginDelete = p.id;
        delBtn.addEventListener('click', () => removeCustomProvider(p.id));
        row.append(delBtn);
      }

      listEl.append(row);
    });
  }

  function moveProvider(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= providers.length) return;
    const copy = [...providers];
    const [item] = copy.splice(index, 1);
    copy.splice(target, 0, item);
    providers = copy;
    renderList();
  }

  function applyResponse(data) {
    if (Array.isArray(data?.providers)) {
      providers = data.providers.map(p => ({
        ...p,
        enabled: p.enabled !== false,
        default_import_mode: p.default_import_mode || p.capabilities?.default_import_mode || 'audio_asr_plus_vga',
      }));
      renderList();
    }
    if (dirHintEl && data?.plugins_dir) {
      dirHintEl.textContent = `外部插件目录：${data.plugins_dir}（放入含 manifest.json 和 provider.py 的子文件夹后点击“重新扫描插件目录”即可生效）`;
    }
  }

  async function load() {
    if (busy) return;
    setBusy(true);
    try {
      const data = await api('/settings', 'GET');
      applyResponse(data);
      if (statusEl && !statusEl.textContent) {
        statusEl.textContent = `已加载 ${providers.length} 个课程与视频来源插件`;
      }
    } catch (error) {
      if (statusEl) statusEl.textContent = `读取插件列表失败：${error.message}`;
    } finally {
      setBusy(false);
    }
  }

  function collectSettingsPayload() {
    const enabled = {};
    const order = [];
    const default_modes = {};
    for (const p of providers) {
      enabled[p.id] = Boolean(p.enabled);
      order.push(p.id);
      if (p.default_import_mode) {
        default_modes[p.id] = p.default_import_mode;
      }
    }
    return {enabled, order, default_modes};
  }

  async function saveSettings() {
    if (busy) return;
    setBusy(true);
    if (statusEl) statusEl.textContent = '正在保存插件开关与顺序…';
    try {
      const payload = collectSettingsPayload();
      const data = await api('/settings', 'PUT', payload);
      applyResponse(data);
      if (statusEl) statusEl.textContent = '插件开关、顺序与默认导入模式已保存';
    } catch (error) {
      if (statusEl) statusEl.textContent = `保存失败：${error.message}`;
    } finally {
      setBusy(false);
    }
  }

  async function reloadPlugins() {
    if (busy) return;
    setBusy(true);
    if (statusEl) statusEl.textContent = '正在扫描插件目录…';
    try {
      const data = await api('/reload', 'POST', {});
      applyResponse(data);
      if (statusEl) statusEl.textContent = `插件目录已重新扫描，当前共 ${providers.length} 个来源`;
    } catch (error) {
      if (statusEl) statusEl.textContent = `扫描失败：${error.message}`;
    } finally {
      setBusy(false);
    }
  }

  async function addCustomProvider() {
    if (busy) return;
    const name = byId('customProviderName')?.value.trim() || '';
    const id = byId('customProviderId')?.value.trim() || '';
    const mode = byId('customProviderMode')?.value || 'video_direct_no_asr';
    const resolver = byId('customProviderResolver')?.value || 'direct_media';
    const target = byId('customProviderTarget')?.value.trim() || '';
    const rawHeaders = byId('customProviderHeaders')?.value.trim() || '';
    const cookie = byId('customProviderCookie')?.value.trim() || '';

    if (!name) {
      if (statusEl) statusEl.textContent = '请填写自定义来源名称';
      return;
    }
    let headers = {};
    if (rawHeaders) {
      try {
        const parsed = JSON.parse(rawHeaders);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('Headers 必须是 JSON 键值对象');
        }
        headers = parsed;
      } catch (err) {
        if (statusEl) statusEl.textContent = `自定义请求头 JSON 格式有误：${err.message}`;
        return;
      }
    }

    setBusy(true);
    if (statusEl) statusEl.textContent = '正在保存自定义来源…';
    try {
      const payload = {
        name,
        ...(id ? {id} : {}),
        short_label: name.slice(0, 16),
        resolver_type: resolver,
        default_import_mode: mode,
        command: resolver === 'command' ? target : '',
        command_template: resolver === 'command' ? target : '',
        webhook_url: resolver === 'webhook' ? target : '',
        headers,
        ...(cookie ? {cookie} : {}),
      };
      const data = await api('/custom', 'POST', payload);
      applyResponse(data);
      if (byId('customProviderName')) byId('customProviderName').value = '';
      if (byId('customProviderId')) byId('customProviderId').value = '';
      if (byId('customProviderTarget')) byId('customProviderTarget').value = '';
      if (byId('customProviderHeaders')) byId('customProviderHeaders').value = '';
      if (byId('customProviderCookie')) byId('customProviderCookie').value = '';
      if (statusEl) statusEl.textContent = `自定义来源“${data.provider?.name || name}”已添加`;
    } catch (error) {
      if (statusEl) statusEl.textContent = `添加失败：${error.message}`;
    } finally {
      setBusy(false);
    }
  }

  async function removeCustomProvider(providerId) {
    if (busy || !providerId) return;
    setBusy(true);
    if (statusEl) statusEl.textContent = `正在删除自定义来源 ${providerId}…`;
    try {
      const data = await api(`/custom/${encodeURIComponent(providerId)}`, 'DELETE');
      applyResponse(data);
      if (statusEl) statusEl.textContent = `已删除自定义来源 ${providerId}`;
    } catch (error) {
      if (statusEl) statusEl.textContent = `删除失败：${error.message}`;
    } finally {
      setBusy(false);
    }
  }

  if (saveBtn) saveBtn.addEventListener('click', () => saveSettings());
  if (reloadBtn) reloadBtn.addEventListener('click', () => reloadPlugins());
  if (addCustomBtn) addCustomBtn.addEventListener('click', () => addCustomProvider());

  return {
    load,
    saveSettings,
    reloadPlugins,
    addCustomProvider,
    removeCustomProvider,
    moveProvider,
    getProviders: () => providers,
  };
}

const pluginsPanel = typeof document !== 'undefined' ? document.getElementById('coursePluginsSettings') : null;
if (pluginsPanel) {
  const controller = createProviderPlugins(pluginsPanel);
  let visible = false;
  function onViewChange() {
    const shown = pluginsPanel.getClientRects().length > 0 && pluginsPanel.closest?.('dialog')?.open !== false;
    if (shown && !visible) controller.load();
    visible = shown;
  }
  document.addEventListener('sonalore:viewchange', onViewChange);
  onViewChange();
}
