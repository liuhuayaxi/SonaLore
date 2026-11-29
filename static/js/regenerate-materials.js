/**
 * Courseware picker state, formatting, and submission logic for the
 * library card's "重新生成复习笔记" modal dialog.
 */

export function formatConversionLabel(status) {
  if (status === 'completed') return 'AI 友好版已就绪';
  if (status === 'running' || status === 'queued' || status === 'stopping') return 'AI 友好版转换中';
  if (status === 'stale') return 'AI 友好版待更新';
  if (status === 'failed') return '转换未完成（将读取原件）';
  return '原件';
}

export function initialRegenerateMaterialState(data = {}) {
  const hasTranscript = data.has_transcript !== false;
  const selectedIds = Array.isArray(data.selected) ? data.selected.filter((id) => typeof id === 'string' && id) : [];
  const materials = Array.isArray(data.materials) ? data.materials : [];
  const availableIds = new Set(materials.map((item) => item?.id).filter(Boolean));
  const priorIds = selectedIds.filter((id) => availableIds.has(id));
  const priorSource = typeof data.selection_source === 'string' ? data.selection_source : '';
  const manualPinned = priorSource === 'manual' && priorIds.length > 0;
  const mode = manualPinned || !hasTranscript ? 'manual' : 'auto';
  return {
    mode,
    checkedIds: manualPinned ? [...priorIds] : [],
    priorIds,
    priorSource,
    hasTranscript,
    materials,
    loadError: '',
  };
}

export function sortPickerMaterials(materials, checkedIds = []) {
  const checked = new Set(checkedIds || []);
  return [...(materials || [])].sort((left, right) => {
    const leftChecked = checked.has(left?.id) ? 1 : 0;
    const rightChecked = checked.has(right?.id) ? 1 : 0;
    if (leftChecked !== rightChecked) return rightChecked - leftChecked;
    const leftCreated = String(left?.created_at || '');
    const rightCreated = String(right?.created_at || '');
    if (leftCreated !== rightCreated) return rightCreated.localeCompare(leftCreated);
    return String(left?.name || '').localeCompare(String(right?.name || ''), 'zh-CN');
  });
}

export function buildMaterialHintText(state) {
  if (!state) return '正在读取课程资料…';
  if (state.loadError) return `无法读取课程资料列表：${state.loadError}；若点击生成将按自动重新匹配处理。`;
  const namesById = new Map((state.materials || []).map((item) => [item.id, item.name]));
  const priorNames = (state.priorIds || []).map((id) => namesById.get(id)).filter(Boolean);
  if (!state.hasTranscript) {
    return priorNames.length
      ? `当前记录没有可用语音转写，需手动指定课件；上次使用：${priorNames.join('、')}。`
      : '当前记录没有可用语音转写，请勾选至少 1 份课件来生成笔记。';
  }
  if (state.priorSource === 'manual' && priorNames.length) {
    return `上次已手动指定：${priorNames.join('、')}；默认保留已选范围，也可勾选调整或切回“自动重新匹配”。`;
  }
  if (priorNames.length) {
    return `当前自动关联了：${priorNames.join('、')}；“自动重新匹配”会清空旧范围并按最新资料库匹配，如需用刚上传的新课件请直接在下方勾选。`;
  }
  return '默认按当前课程资料库与转写内容自动匹配；如需明确指定某几份课件（如新上传的章节），直接在下方勾选即可。';
}

export function resolveRegenerateMaterialRequest({
  mode = 'auto',
  checkedIds = [],
  completeMaterials = false,
  hasTranscript = true,
  materialsLoaded = true,
} = {}) {
  const cleanChecked = [...new Set((checkedIds || []).filter((id) => typeof id === 'string' && id))];
  const effectiveMode = completeMaterials ? 'manual' : mode;
  if (effectiveMode === 'manual') {
    if (!materialsLoaded) {
      return { ok: false, error: '课程资料仍在读取或读取失败，请稍候再试或改选“自动重新匹配”' };
    }
    if (!cleanChecked.length) {
      return { ok: false, error: '请至少勾选 1 份本节使用的课件，或改选“自动重新匹配”' };
    }
    return {
      ok: true,
      saveManualIds: cleanChecked,
      summaryOptions: {
        completeMaterials: Boolean(completeMaterials),
        regenerate: true,
        preservePendingMaterials: true,
      },
    };
  }
  if (!hasTranscript) {
    return { ok: false, error: '当前记录没有可用语音转写，请选“指定本节课件”并勾选至少 1 份课件' };
  }
  return {
    ok: true,
    saveManualIds: null,
    summaryOptions: {
      completeMaterials: false,
      regenerate: true,
      preservePendingMaterials: false,
    },
  };
}

function formatShortDate(iso) {
  if (!iso) return '';
  const time = Date.parse(iso);
  if (!Number.isFinite(time)) return '';
  const date = new Date(time);
  return `${date.getMonth() + 1}/${date.getDate()} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
}

export function createRegenerateMaterialsController({
  hintEl,
  modeAutoEl,
  modeManualEl,
  listEl,
  completeCheckboxEl,
  confirmButtonEl,
}) {
  let activeToken = 0;
  let materialsLoaded = false;
  let state = initialRegenerateMaterialState();

  function syncModeInputs() {
    modeAutoEl.disabled = !state.hasTranscript;
    modeManualEl.disabled = !materialsLoaded && Boolean(state.loadError);
    modeAutoEl.checked = state.mode === 'auto';
    modeManualEl.checked = state.mode === 'manual';
    if (state.mode !== 'manual' && completeCheckboxEl.checked) {
      completeCheckboxEl.checked = false;
    }
  }

  function renderList() {
    listEl.replaceChildren();
    if (!materialsLoaded && !state.loadError) {
      const loading = document.createElement('p');
      loading.className = 'regenerate-materials-empty';
      loading.textContent = '正在读取当前课程资料…';
      listEl.append(loading);
      return;
    }
    if (!state.materials.length) {
      const empty = document.createElement('p');
      empty.className = 'regenerate-materials-empty';
      empty.textContent = state.loadError
        ? '课程资料读取失败，可关闭后重试。'
        : '当前课程资料库暂无可选课件，可先到“PDF 资料库”上传后再勾选。';
      listEl.append(empty);
      return;
    }
    const priorSet = new Set(state.priorIds);
    const checkedSet = new Set(state.checkedIds);
    const ordered = sortPickerMaterials(state.materials, state.checkedIds);
    for (const item of ordered) {
      const label = document.createElement('label');
      label.className = 'regenerate-material-item';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.value = item.id;
      input.checked = checkedSet.has(item.id);
      input.addEventListener('change', () => {
        if (input.checked) checkedSet.add(item.id);
        else checkedSet.delete(item.id);
        state.checkedIds = [...checkedSet];
        if (input.checked || state.mode !== 'manual') {
          state.mode = 'manual';
          syncModeInputs();
        }
      });

      const body = document.createElement('span');
      body.className = 'regenerate-material-main';
      const title = document.createElement('b');
      title.textContent = item.name || item.id;
      const meta = document.createElement('small');
      const parts = [
        item.kind || '',
        formatConversionLabel(item.conversion_status),
        formatShortDate(item.created_at),
        priorSet.has(item.id) ? (state.priorSource === 'manual' ? '上次指定' : '当前关联') : '',
      ].filter(Boolean);
      meta.textContent = parts.join(' · ');
      body.append(title, meta);
      label.append(input, body);
      listEl.append(label);
    }
  }

  function render() {
    hintEl.textContent = buildMaterialHintText(state);
    syncModeInputs();
    renderList();
  }

  modeAutoEl?.addEventListener('change', () => {
    if (!modeAutoEl.checked) return;
    state.mode = 'auto';
    syncModeInputs();
  });

  modeManualEl?.addEventListener('change', () => {
    if (!modeManualEl.checked) return;
    state.mode = 'manual';
    syncModeInputs();
  });

  completeCheckboxEl?.addEventListener('change', () => {
    if (completeCheckboxEl.checked && state.mode !== 'manual') {
      state.mode = 'manual';
      syncModeInputs();
    }
  });

  async function open(record) {
    const token = ++activeToken;
    materialsLoaded = false;
    state = initialRegenerateMaterialState({
      has_transcript: Boolean(record?.segments?.some?.((item) => String(item?.corrected || item?.raw || '').trim()) ?? true),
    });
    if (confirmButtonEl) confirmButtonEl.disabled = true;
    render();
    try {
      const response = await fetch(`/api/recordings/${encodeURIComponent(record.id)}/review-materials`, {
        cache: 'no-store',
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '无法读取课程资料');
      if (token !== activeToken) return;
      materialsLoaded = true;
      state = initialRegenerateMaterialState(data);
    } catch (error) {
      if (token !== activeToken) return;
      state.loadError = error?.message || '请求失败';
    } finally {
      if (token === activeToken && confirmButtonEl) {
        confirmButtonEl.disabled = false;
      }
    }
    render();
  }

  function resolveSubmit() {
    return resolveRegenerateMaterialRequest({
      mode: state.mode,
      checkedIds: state.checkedIds,
      completeMaterials: Boolean(completeCheckboxEl?.checked),
      hasTranscript: state.hasTranscript,
      materialsLoaded,
    });
  }

  return { open, resolveSubmit };
}
