const KEY = 'miner.interpretation-return-project';

export function rememberInterpretationReturn(storage, projectId) {
  const id = Number(projectId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  try { storage.setItem(KEY, String(id)); } catch (_) { /* 会话存储不可用时仍允许编辑 */ }
}

export function takeInterpretationReturn(storage, projects) {
  try {
    const id = Number(storage.getItem(KEY));
    storage.removeItem(KEY);
    return Number.isSafeInteger(id) && id > 0 && projects.some((project) => project.id === id) ? id : null;
  } catch (_) {
    return null;
  }
}
