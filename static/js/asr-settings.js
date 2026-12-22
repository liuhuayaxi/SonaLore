const ENDPOINT = '/api/asr/settings';

const DEFAULT_PRESETS = [
  {
    id: 'openai_gpt4o_mini_transcribe',
    label: 'OpenAI GPT-4o Mini Transcribe',
    provider: 'openai_api',
    base_url: 'https://api.openai.com/v1',
    model: 'gpt-4o-mini-transcribe',
  },
  {
    id: 'openai_gpt4o_transcribe',
    label: 'OpenAI GPT-4o Transcribe',
    provider: 'openai_api',
    base_url: 'https://api.openai.com/v1',
    model: 'gpt-4o-transcribe',
  },
  {
    id: 'openai_whisper_1',
    label: 'OpenAI Whisper-1',
    provider: 'openai_api',
    base_url: 'https://api.openai.com/v1',
    model: 'whisper-1',
  },
  {
    id: 'siliconflow_sensevoice',
    label: 'SiliconFlow SenseVoiceSmall',
    provider: 'openai_api',
    base_url: 'https://api.siliconflow.cn/v1',
    model: 'FunAudioLLM/SenseVoiceSmall',
  },
  {
    id: 'dashscope_paraformer',
    label: 'DashScope / 百炼语音转写',
    provider: 'openai_api',
    base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model: 'paraformer-v2',
  },
  {
    id: 'groq_whisper',
    label: 'Groq Whisper Large v3 Turbo',
    provider: 'openai_api',
    base_url: 'https://api.groq.com/openai/v1',
    model: 'whisper-large-v3-turbo',
  },
];

export function createAsrSettings(panel = document.getElementById('asrProviderSettings'), request = fetch) {
  if (!panel) return null;
  const byId = id => document.getElementById(id);
  const providerType = byId('asrProviderType');
  const localModelPath = byId('asrLocalModelPath');
  const openaiPreset = byId('asrOpenaiPreset');
  const openaiBaseUrl = byId('asrOpenaiBaseUrl');
  const openaiModel = byId('asrOpenaiModel');
  const openaiApiKey = byId('asrOpenaiApiKey');
  const openaiKeyHint = byId('asrOpenaiKeyHint');
  const customEndpoint = byId('asrCustomEndpoint');
  const customModel = byId('asrCustomModel');
  const customAuthHeader = byId('asrCustomAuthHeader');
  const customApiKey = byId('asrCustomApiKey');
  const customKeyHint = byId('asrCustomKeyHint');
  const fallbackToLocal = byId('asrFallbackToLocal');
  const saveBtn = byId('saveAsrSettings');
  const testBtn = byId('testAsrSettings');
  const statusEl = byId('asrSettingsStatus');

  let busy = false;
  let presets = [...DEFAULT_PRESETS];

  function syncSections() {
    const selected = providerType?.value || 'local';
    panel.querySelectorAll('[data-asr-section]').forEach(sec => {
      const match = sec.dataset.asrSection === selected;
      sec.classList.toggle('hidden', !match);
      sec.hidden = !match;
    });
  }

  function setBusy(nextBusy) {
    busy = nextBusy;
    panel.setAttribute('aria-busy', String(busy));
    if (saveBtn) saveBtn.disabled = busy;
    if (testBtn) testBtn.disabled = busy;
  }

  function collectPayload() {
    const provider = providerType?.value || 'local';
    const payload = {
      provider,
      local_model_path: localModelPath?.value.trim() || '',
      fallback_to_local: Boolean(fallbackToLocal?.checked),
      openai_api: {
        base_url: openaiBaseUrl?.value.trim() || 'https://api.openai.com/v1',
        model: openaiModel?.value.trim() || 'gpt-4o-mini-transcribe',
      },
      custom_api: {
        endpoint: customEndpoint?.value.trim() || '',
        model: customModel?.value.trim() || '',
        auth_header: customAuthHeader?.value.trim() || 'Authorization',
      },
    };
    const oKey = openaiApiKey?.value.trim() || '';
    if (oKey) payload.openai_api.api_key = oKey;
    const cKey = customApiKey?.value.trim() || '';
    if (cKey) payload.custom_api.api_key = cKey;
    return payload;
  }

  function render(data) {
    if (!data || typeof data !== 'object') return;
    if (Array.isArray(data.presets) && data.presets.length) {
      presets = data.presets;
    }
    const cfg = data.settings && typeof data.settings === 'object' ? data.settings : data;
    if (providerType && cfg.provider) {
      providerType.value = cfg.provider;
    }
    if (localModelPath) {
      localModelPath.value = cfg.local_model_path || '';
      if (data.default_local_model_path) {
        localModelPath.placeholder = `默认：${data.default_local_model_path}`;
      }
    }
    if (fallbackToLocal) {
      fallbackToLocal.checked = Boolean(cfg.fallback_to_local);
    }
    const ocfg = cfg.openai_api || data.openai_api || {};
    if (openaiBaseUrl && ocfg.base_url) openaiBaseUrl.value = ocfg.base_url;
    if (openaiModel && ocfg.model) openaiModel.value = ocfg.model;
    if (openaiApiKey) {
      openaiApiKey.value = '';
      openaiApiKey.placeholder = ocfg.has_api_key ? `已保存（${ocfg.key_hint || '***'}）` : '输入 API Key';
    }
    if (openaiKeyHint) {
      openaiKeyHint.textContent = ocfg.has_api_key ? `已保存 ${ocfg.key_hint || ''}` : '';
    }
    const ccfg = cfg.custom_api || data.custom_api || {};
    if (customEndpoint && ccfg.endpoint !== undefined) customEndpoint.value = ccfg.endpoint || '';
    if (customModel && ccfg.model !== undefined) customModel.value = ccfg.model || '';
    if (customAuthHeader && ccfg.auth_header) customAuthHeader.value = ccfg.auth_header;
    if (customApiKey) {
      customApiKey.value = '';
      customApiKey.placeholder = ccfg.has_api_key ? `已保存（${ccfg.key_hint || '***'}）` : '可选鉴权密钥';
    }
    if (customKeyHint) {
      customKeyHint.textContent = ccfg.has_api_key ? `已保存 ${ccfg.key_hint || ''}` : '';
    }
    syncSections();
  }

  function applyPreset(presetId) {
    if (!presetId) return;
    const found = presets.find(p => p.id === presetId) || DEFAULT_PRESETS.find(p => p.id === presetId);
    if (!found) return;
    if (found.provider && providerType) {
      providerType.value = found.provider;
    }
    if (found.base_url && openaiBaseUrl) {
      openaiBaseUrl.value = found.base_url;
    }
    if (found.model && openaiModel) {
      openaiModel.value = found.model;
    }
    if (found.endpoint && customEndpoint) {
      customEndpoint.value = found.endpoint;
    }
    syncSections();
  }

  async function load() {
    if (busy) return;
    setBusy(true);
    try {
      const response = await request(ENDPOINT, {cache: 'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '读取语音转写设置失败');
      render(data);
      if (statusEl && !statusEl.textContent) {
        const activeLabel = data.runtime?.active_model || data.openai_api?.model || 'Qwen3-ASR';
        statusEl.textContent = `当前转写引擎已就绪（${activeLabel}）`;
      }
    } catch (error) {
      if (statusEl) statusEl.textContent = error.message || '读取语音转写设置失败';
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (busy) return;
    setBusy(true);
    if (statusEl) statusEl.textContent = '正在保存语音转写设置…';
    try {
      const payload = collectPayload();
      const response = await request(ENDPOINT, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '保存语音转写设置失败');
      render(data);
      if (statusEl) {
        statusEl.textContent = `语音转写设置已保存（${data.runtime?.active_model || payload.provider}）`;
      }
    } catch (error) {
      if (statusEl) statusEl.textContent = `保存失败：${error.message}`;
    } finally {
      setBusy(false);
    }
  }

  async function testConnection() {
    if (busy) return;
    setBusy(true);
    if (statusEl) statusEl.textContent = '正在测试语音转写接口…';
    try {
      const payload = collectPayload();
      const response = await request(ENDPOINT + '/test', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '测试语音转写接口失败');
      if (statusEl) {
        statusEl.textContent = data.detail || `测试通过（${data.model || payload.provider}）`;
      }
    } catch (error) {
      if (statusEl) statusEl.textContent = `测试未通过：${error.message}`;
    } finally {
      setBusy(false);
    }
  }

  if (providerType) {
    providerType.addEventListener('change', () => syncSections());
  }
  if (openaiPreset) {
    openaiPreset.addEventListener('change', () => applyPreset(openaiPreset.value));
  }
  if (saveBtn) {
    saveBtn.addEventListener('click', () => save());
  }
  if (testBtn) {
    testBtn.addEventListener('click', () => testConnection());
  }

  syncSections();
  return {load, save, testConnection, applyPreset, collectPayload, syncSections};
}

const asrPanel = typeof document !== 'undefined' ? document.getElementById('asrProviderSettings') : null;
if (asrPanel) {
  const controller = createAsrSettings(asrPanel);
  let visible = false;
  function onViewChange() {
    const shown = asrPanel.getClientRects().length > 0 && asrPanel.closest?.('dialog')?.open !== false;
    if (shown && !visible) controller.load();
    visible = shown;
  }
  document.addEventListener('sonalore:viewchange', onViewChange);
  onViewChange();
}
