import assert from 'node:assert/strict';
import test from 'node:test';

import { redirectToLegacyLogin, setReloginPrompt } from '../src/utils/authRedirect.js';
import { hasUnsavedEdits, setUnsavedEditsProvider } from '../src/utils/unsavedEdits.js';

// 用一个最小的 window 替身记录跳转；模块在调用时才读取全局 window
function fakeWindow(pathname = '/classification-results/editor', search = '?project_id=1&result_id=2') {
  const assigned = [];
  globalThis.window = {
    location: { pathname, search, assign: (target) => assigned.push(target) },
  };
  return assigned;
}

test.afterEach(() => {
  setUnsavedEditsProvider(null);
  setReloginPrompt(null);
  delete globalThis.window;
});

test('没有未保存编辑时照旧跳转登录页，并带上回跳地址', () => {
  const assigned = fakeWindow();
  redirectToLegacyLogin('expired');
  assert.deepEqual(assigned, ['/login?redirect=%2Fclassification-results%2Feditor%3Fproject_id%3D1%26result_id%3D2&reason=expired']);
});

test('有未保存编辑时不跳转，改为提示去重新登录（2026-12-01：跳转会让未保存的编辑丢失）', async () => {
  const assigned = fakeWindow();
  let dirty = true;
  setUnsavedEditsProvider(() => dirty);
  const prompts = [];
  let release;
  setReloginPrompt(async (reason) => {
    prompts.push(reason);
    await new Promise((resolve) => { release = resolve; });
  });
  redirectToLegacyLogin('expired');
  redirectToLegacyLogin('expired');
  await Promise.resolve();
  assert.deepEqual(assigned, [], '不得离开页面');
  assert.deepEqual(prompts, ['expired'], '并发的两个 401 只提示一次');
  release();
  await new Promise((resolve) => setImmediate(resolve));
  // 用户已重新登录并保存后（不再有未保存编辑），之后的 401 才恢复跳转
  dirty = false;
  redirectToLegacyLogin('expired');
  assert.equal(assigned.length, 1);
  assert.match(assigned[0], /^\/login\?redirect=/);
});

test('未保存状态读取函数抛错时按“没有未保存编辑”处理，不吞掉正常的登录跳转', () => {
  const assigned = fakeWindow();
  setUnsavedEditsProvider(() => { throw new Error('组件已卸载'); });
  assert.equal(hasUnsavedEdits(), false);
  redirectToLegacyLogin('expired');
  assert.equal(assigned.length, 1);
});
