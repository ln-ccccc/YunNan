import assert from 'node:assert/strict';
import test from 'node:test';

import {
  clearEditDraft,
  decideDraftAction,
  draftKey,
  loadEditDraft,
  saveEditDraft,
} from '../src/utils/editDraftStore.js';

// 本机草稿（2026-12-01）：误刷新 / 误关闭 / 崩溃后重新打开同一成果可以恢复未保存的修改

test('draft is keyed by project and result so different results never share a draft', () => {
  assert.equal(draftKey(85, 11), '85:11');
  assert.notEqual(draftKey(85, 11), draftKey(85, 12));
});

test('a draft is restored only when it was made on the version that is still current', () => {
  const draft = { baseRevision: 3, drawJson: '{"type":"FeatureCollection","features":[]}' };
  assert.equal(decideDraftAction(draft, 3), 'restore');
  assert.equal(decideDraftAction(draft, '3'), 'restore');
  // 成果已有新版本：旧版本上的修改不能盖到新版本上
  assert.equal(decideDraftAction(draft, 4), 'stale');
  assert.equal(decideDraftAction(draft, 2), 'stale');
  assert.equal(decideDraftAction(null, 3), 'none');
  assert.equal(decideDraftAction({ baseRevision: 3 }, 3), 'none', '没有画布内容的草稿不算草稿');
});

test('without IndexedDB the store degrades to "no draft" instead of breaking the editor', async () => {
  // Node 里没有 indexedDB：读写都不得抛出
  assert.equal(await saveEditDraft('85:11', { baseRevision: 1, drawJson: '{}' }), false);
  assert.equal(await loadEditDraft('85:11'), null);
  assert.equal(await clearEditDraft('85:11'), false);
});

test('decideDraftAction tolerates a malformed draft', () => {
  assert.equal(decideDraftAction({ baseRevision: 'x', drawJson: '{}' }, 3), 'stale');
  assert.equal(decideDraftAction(undefined, undefined), 'none');
});
