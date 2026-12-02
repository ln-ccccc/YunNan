import assert from 'node:assert/strict';
import test from 'node:test';

import {
  DEFAULT_SMALL_AREA_THRESHOLD_M2,
  MAX_SMALL_AREA_THRESHOLD_M2,
  THRESHOLD_PRESETS_M2,
  formatMu,
  isValidThreshold,
  readRememberedThreshold,
  rememberThreshold,
} from '../src/utils/qualityReviewThreshold.js';

function fakeStorage(initial = {}, { broken = false } = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (key) => { if (broken) throw new Error('QuotaExceeded'); return map.has(key) ? map.get(key) : null; },
    setItem: (key, value) => { if (broken) throw new Error('QuotaExceeded'); map.set(key, String(value)); },
    dump: () => Object.fromEntries(map),
  };
}

test('阈值取值范围与后端一致：1 到 100 万平方米', () => {
  assert.equal(DEFAULT_SMALL_AREA_THRESHOLD_M2, 100);
  assert.equal(MAX_SMALL_AREA_THRESHOLD_M2, 1_000_000);
  assert.equal(isValidThreshold(1), true);
  assert.equal(isValidThreshold(1000), true);
  assert.equal(isValidThreshold(1_000_000), true);
  assert.equal(isValidThreshold(0), false);
  assert.equal(isValidThreshold(-5), false);
  assert.equal(isValidThreshold(1_000_001), false);
  assert.equal(isValidThreshold('abc'), false);
  assert.equal(isValidThreshold(''), false);
  assert.equal(isValidThreshold(null), false);
});

test('快捷档位都在合法范围内且是常用值', () => {
  assert.deepEqual([...THRESHOLD_PRESETS_M2], [100, 500, 1000, 5000]);
  for (const preset of THRESHOLD_PRESETS_M2) assert.ok(isValidThreshold(preset));
});

test('按项目记住上次用的阈值；没记过回到默认 100', () => {
  const storage = fakeStorage();
  assert.equal(readRememberedThreshold(storage, 7), 100);
  assert.equal(rememberThreshold(storage, 7, 1000), true);
  assert.equal(readRememberedThreshold(storage, 7), 1000);
  assert.equal(readRememberedThreshold(storage, 8), 100, '别的项目不受影响');
  assert.equal(rememberThreshold(storage, 7, 500), true);
  assert.equal(readRememberedThreshold(storage, 7), 500, '以最后一次为准');
});

test('记下的值坏了（超出范围、非数字）就回到默认，不把坏值带进请求', () => {
  assert.equal(readRememberedThreshold(fakeStorage({ 'yunnan.qualityReview.threshold.7': '0' }), 7), 100);
  assert.equal(readRememberedThreshold(fakeStorage({ 'yunnan.qualityReview.threshold.7': '-3' }), 7), 100);
  assert.equal(readRememberedThreshold(fakeStorage({ 'yunnan.qualityReview.threshold.7': 'abc' }), 7), 100);
  assert.equal(readRememberedThreshold(fakeStorage({ 'yunnan.qualityReview.threshold.7': '99999999' }), 7), 100);
});

test('非法阈值不会被记住；没有项目编号也不记', () => {
  const storage = fakeStorage();
  assert.equal(rememberThreshold(storage, 7, 0), false);
  assert.equal(rememberThreshold(storage, 7, 'x'), false);
  assert.equal(rememberThreshold(storage, null, 100), false);
  assert.deepEqual(storage.dump(), {});
});

test('存储不可用时静默降级：读回默认值、写入返回 false，不抛异常', () => {
  const broken = fakeStorage({}, { broken: true });
  assert.equal(readRememberedThreshold(broken, 7), 100);
  assert.equal(rememberThreshold(broken, 7, 500), false);
  assert.equal(readRememberedThreshold(null, 7), 100);
  assert.equal(rememberThreshold(undefined, 7, 500), false);
  assert.equal(readRememberedThreshold(fakeStorage(), null), 100);
});

test('平方米折成亩保留两位小数', () => {
  assert.equal(formatMu(100), '0.15 亩');
  assert.equal(formatMu(5000), '7.50 亩');
  assert.equal(formatMu(666.6666667), '1.00 亩');
  assert.equal(formatMu('abc'), '--');
});
