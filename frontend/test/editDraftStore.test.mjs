import assert from 'node:assert/strict';
import test from 'node:test';
import * as draftStore from '../src/utils/editDraftStore.js';
import { readFileSync } from 'node:fs';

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

test('editing sessions for the same result use different draft keys', () => {
  assert.equal(typeof draftStore.sessionDraftKey, 'function');
  const first = draftStore.sessionDraftKey(85, 11, 'session-a');
  const second = draftStore.sessionDraftKey(85, 11, 'session-b');
  assert.notEqual(first, second);
  assert.notEqual(first, draftKey(85, 11));
});

test('draft listing includes legacy and session entries only for the exact result', () => {
  assert.equal(typeof draftStore.draftBelongsToResult, 'function');
  assert.equal(draftStore.draftBelongsToResult('85:11', 85, 11), true);
  assert.equal(draftStore.draftBelongsToResult('85:11:session-a', 85, 11), true);
  assert.equal(draftStore.draftBelongsToResult('85:110:session-a', 85, 11), false);
  assert.equal(draftStore.draftBelongsToResult('850:11:session-a', 85, 11), false);
});

test('reload keeps the current draft after flushing it, and reports storage failure', () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('async reloadResult() {');
  const end = source.indexOf('this.destroyMap();', start);
  const reload = source.slice(start, end);
  assert.match(reload, /await this\.flushLocalDraft\(\)/);
  assert.doesNotMatch(reload, /clearEditDraft/);
  assert.match(source, /本机草稿保存失败/);
});

test('stale draft download does not delete the only stored copy', () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('发现旧版本的草稿');
  const end = source.indexOf('async discardStoredDraft(', start);
  assert.doesNotMatch(source.slice(start, end), /clearEditDraft/);
});

test('drafts from other sessions require explicit confirmation before deletion', () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('async discardStoredDraft(');
  const end = source.indexOf('restoreLocalDraft(draft)', start);
  assert.ok(start > 0 && end > start);
  assert.match(source.slice(start, end), /await this\.\$confirm/);
  assert.match(source.slice(start, end), /clearEditDraftIfUnchanged\(key, draft\)/);
  assert.match(source.slice(start, end), /草稿已变化/);
});

test('network or timeout errors do not claim an unverified local draft exists', () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf("} else if (error?.kind === 'timeout')");
  const end = source.indexOf('} finally {', start);
  const errors = source.slice(start, end);
  assert.doesNotMatch(errors, /修改仍在本机草稿里|修改仍存在本机|修改仍保留在画布和本机草稿里/);
});

test('changing the result route is guarded before the address changes', () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('async beforeRouteUpdate(');
  const end = source.indexOf('methods: {', start);
  assert.ok(start > 0 && end > start);
  const guard = source.slice(start, end);
  assert.match(guard, /confirmDiscardUnsaved/);
  assert.match(guard, /flushLocalDraft/);
  assert.match(guard, /next\(false\)/);
});

test('reloading after a conflict preserves the old draft when editing the new revision', async () => {
  const { completedDraftJson } = await import('../src/utils/editorFeatureList.mjs');
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const methodsStart = source.indexOf('    currentDraftKey() {');
  const methodsEnd = source.indexOf('    // 打开成果时看本机有没有它的草稿', methodsStart);
  const methods = source.slice(methodsStart, methodsEnd).trim().replace(/,\s*$/, '');
  const saved = new Map();
  const editor = new Function('sessionDraftKey', 'saveEditDraft', 'completedDraftJson', `return ({${methods}})`)(
    draftStore.sessionDraftKey,
    async (key, draft) => { saved.set(key, structuredClone(draft)); return true; },
    completedDraftJson,
  );
  const reloadStart = source.indexOf('    async reloadResult() {');
  const reloadEnd = source.indexOf('      this.destroyMap();', reloadStart);
  const reloadHead = source.slice(reloadStart, reloadEnd).replace(/^\s*async reloadResult\(\) \{/, '');
  editor.reloadHead = new Function(`return async function() { ${reloadHead} }`)();
  Object.assign(editor, {
    context: { projectId: 85, resultId: 11 }, result: { current_revision_no: 1 },
    draftSessionId: 'old', draftWriteQueue: Promise.resolve(true), isDirty: true,
    draw: { getAll: () => ({ features: [] }) }, currentDrawJson: () => '{"features":[],"label":"old changes"}', isSketching: () => false,
    $route: { fullPath: '/editor' }, confirmDiscardUnsaved: async () => true,
    newDraftSession: () => 'new', $message: { error: () => {} },
  });
  await editor.reloadHead();
  editor.result.current_revision_no = 2;
  editor.currentDrawJson = () => '{"features":[],"label":"new changes"}';
  assert.equal(await editor.writeLocalDraft(editor.currentDraftKey()), true);
  assert.equal(saved.size, 2);
  assert.equal(saved.get('85:11:old').baseRevision, 1);
  assert.equal(JSON.parse(saved.get('85:11:old').drawJson).label, 'old changes');
  assert.equal(saved.get('85:11:new').baseRevision, 2);
});

test('a confirmed route change stops reloading when its final draft write fails', async () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('    async reloadResult() {');
  const end = source.indexOf('      this.destroyMap();', start);
  const head = source.slice(start, end).replace(/^\s*async reloadResult\(\) \{/, '');
  const reload = new Function(`return async function() { ${head} }`)();
  const replacements = [];
  const editor = {
    routeReloadConfirmed: { target: '/next', previous: '/previous' }, $route: { fullPath: '/next' }, reloadSeq: 7,
    $router: { replace: async (path) => { replacements.push(path); editor.$route.fullPath = path; } },
    flushLocalDraft: async () => false,
    confirmDiscardUnsaved: async () => { throw new Error('不应二次确认'); },
    newDraftSession: () => 'new',
  };
  await reload.call(editor);
  assert.equal(editor.reloadSeq, 7);
  assert.deepEqual(replacements, ['/previous']);
});

test('route leave and route update both cancel navigation if draft persistence fails', async () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('  async beforeRouteLeave(');
  const end = source.indexOf('  methods: {', start);
  const guards = source.slice(start, end).trim().replace(/,\s*$/, '');
  const editor = new Function(`return ({${guards}})`)();
  editor.confirmDiscardUnsaved = async () => true;
  editor.flushLocalDraft = async () => false;
  for (const guard of ['beforeRouteLeave', 'beforeRouteUpdate']) {
    const results = [];
    await editor[guard]({ fullPath: '/next' }, {}, (value) => results.push(value));
    assert.deepEqual(results, [false]);
  }
});

test('返回 Miner 前先确认未完成绘制，并在草稿写入失败时留在编辑器', async () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('    async goBack() {');
  const end = source.indexOf('\n    },', start);
  const method = source.slice(start, end + 6).trim().replace(/,\s*$/, '');
  const calls = [];
  const editor = new Function('window', `return ({${method}})`)(
    { location: { assign: () => calls.push('navigate') } },
  );
  Object.assign(editor, {
    minerReturnUrl: 'http://localhost:24000/#/editing',
    confirmDiscardUnsaved: async () => { calls.push('confirm'); return true; },
    flushLocalDraft: async () => { calls.push('flush'); return false; },
  });
  await editor.goBack();
  assert.deepEqual(calls, ['confirm', 'flush']);
});

test('离开守卫完成后仍有新编辑时，卸载前先保存最后快照', () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const start = source.indexOf('  beforeUnmount() {');
  const end = source.indexOf('\n  },', start);
  const hook = source.slice(start, end + 4).trim().replace(/,\s*$/, '');
  const calls = [];
  const editor = new Function('document', 'window', 'setUnsavedEditsProvider', `return ({${hook}})`)(
    { removeEventListener() {} }, { removeEventListener() {} }, () => {},
  );
  Object.assign(editor, {
    isDirty: true, draw: {}, result: {}, currentDraftKey: () => '1:2:session',
    writeLocalDraft: (key) => calls.push(`save:${key}`),
    destroyMap: () => calls.push('destroy'),
  });
  editor.beforeUnmount();
  assert.deepEqual(calls, ['save:1:2:session', 'destroy']);
});

test('恢复其他会话的草稿后，当前会话的草稿一落盘就清掉被恢复的那份；删不掉的留着下次再试', async () => {
  const { completedDraftJson } = await import('../src/utils/editorFeatureList.mjs');
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const methodsStart = source.indexOf('    currentDraftKey() {');
  const methodsEnd = source.indexOf('    // 打开成果时看本机有没有它的草稿', methodsStart);
  const methods = source.slice(methodsStart, methodsEnd).trim().replace(/,\s*$/, '');
  const cleared = [];
  let outcome = 'deleted';
  const editor = new Function('sessionDraftKey', 'saveEditDraft', 'completedDraftJson', 'clearEditDraftIfUnchanged', `return ({${methods}})`)(
    draftStore.sessionDraftKey,
    async () => true,
    completedDraftJson,
    async (key, draft) => { cleared.push([key, draft]); return outcome; },
  );
  Object.assign(editor, {
    context: { projectId: 85, resultId: 12 }, result: { current_revision_no: 34 }, draftSessionId: 'new',
    draftWriteQueue: Promise.resolve(true), isDirty: true, draw: {}, lastCompletedDrawJson: '{"features":[]}',
    currentDrawJson: () => '{"features":[]}', isSketching: () => false, $message: { error() {} },
  });
  // 刷新页面 → 恢复的是上一个会话（或旧版单键）的草稿：它被恢复进画布后归当前会话
  const adopted = { key: draftKey(85, 12), draft: { baseRevision: 34, drawJson: '{"features":[]}' } };
  editor.adoptedDrafts = [adopted];
  assert.equal(await editor.writeLocalDraft(editor.currentDraftKey()), true);
  assert.deepEqual(cleared, [[adopted.key, adopted.draft]], '新键落盘后原那份按「内容未变」条件清除');
  assert.deepEqual(editor.adoptedDrafts, []);
  outcome = 'failed';
  editor.adoptedDrafts = [adopted];
  await editor.releaseAdoptedDrafts();
  assert.deepEqual(editor.adoptedDrafts, [adopted], '存储写入失败不丢，下次再清');
});

test('恢复分支只在草稿真的进了画布时登记待释放；回到已保存状态时也释放', () => {
  const source = readFileSync(new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url), 'utf8');
  const restore = source.slice(source.indexOf("if (choice === 'restore') {"), source.indexOf("if (choice === 'cancel') await this.discardStoredDraft"));
  assert.match(restore, /if \(this\.restoreLocalDraft\(draft\)\) this\.adoptedDrafts\.push\(entry\);/);
  const restoreMethod = source.slice(source.indexOf('    restoreLocalDraft(draft) {'), source.indexOf('    downloadLocalDraft(draft) {'));
  assert.match(restoreMethod, /return false;/, '画布已有内容或草稿损坏时不登记');
  assert.match(restoreMethod, /\$message\.success\('已恢复未保存的修改[^']*'\);\s*return true;/);
  const sync = source.slice(source.indexOf('    syncLocalDraft() {'), source.indexOf('    currentDraftKey() {'));
  assert.match(sync, /this\.releaseAdoptedDrafts\(\);/);
});
