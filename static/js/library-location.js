// Selecting a location only edits the form. Moving files always requires confirmation.
export function createLibraryLocation({toast, loadLibrary}) {
  const byId = id => document.getElementById(id);
  const field = byId('storageRoot'), hint = byId('storageRootHint');
  const local = byId('localStorageRoot'), choose = byId('chooseStorageRoot'), save = byId('saveStorageRoot');
  let current = '', suggested = '', isolated = false, shared = false, busy = false;

  function render() {
    const path = field.value.trim();
    const pending = path && path !== current;
    field.disabled = choose.disabled = busy;
    save.disabled = busy || !current || !pending;
    local.hidden = !suggested;
    local.disabled = busy || path === suggested;
    local.textContent = isolated ? '使用数据目录' : '使用程序目录';
    local.title = suggested;
    if (pending) {
      hint.textContent = '尚未移动文件。点击“迁移并保存”并确认后才会更换资料库。';
    } else if (current && current === suggested && !isolated) {
      hint.textContent = '课程资料、录音和笔记保存在程序的 library 文件夹。更新或删除程序前，请备份资料库和私有数据。';
    } else {
      hint.textContent = 'PDF 原件、录音和笔记按课程保存。更换资料库位置前请先备份。';
    }
  }

  function update(payload) {
    const changed = current !== payload.storage_root;
    current = payload.storage_root || '';
    suggested = payload.local_library_root || '';
    isolated = Boolean(payload.isolated_library);
    shared = payload.library_layout === 'shared-courses-v1';
    // Background refreshes should not discard an unsaved choice.
    if (changed) field.value = current;
    render();
  }

  field.addEventListener('input', render);
  local.addEventListener('click', () => { field.value = suggested; render(); });
  choose.addEventListener('click', async () => {
    busy = true; render();
    try {
      const response = await fetch('/api/library/choose-root', {
        method: 'POST', headers: {'X-SonaLore-Client': 'workbench'}, cache: 'no-store',
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || '无法打开文件夹选择器');
      if (!payload.cancelled) field.value = payload.storage_root;
    } catch (error) { toast(error.message, 5200); }
    finally { busy = false; render(); }
  });
  save.addEventListener('click', async () => {
    const requested = field.value.trim();
    if (!current || !requested || requested === current || busy) return;
    const scope = shared ? '会移动已登记的整个课程文件夹，包括手动放入的文件。'
      : '会移动课程资料、录音、笔记和课程配置。';
    const warning = requested === suggested && !isolated ? '\n删除程序目录也会删除其中的资料。' : '';
    if (!window.confirm(`从 ${current}\n迁移到 ${requested}\n\n${scope}${warning}\n请先备份。确认迁移吗？`)) return;
    busy = true; render();
    try {
      const response = await fetch('/api/library/settings', {
        method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({storage_root: requested, migrate: true}),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || '无法保存位置');
      field.value = payload.storage_root;
      update(payload);
      const count = Number(payload.migration?.migrated_records || 0);
      toast(count ? `资料库已迁移，共 ${count} 条录音` : '资料库位置已保存');
      await loadLibrary();
    } catch (error) { toast(error.message, 6200); }
    finally { busy = false; render(); }
  });
  render();
  return {update};
}
