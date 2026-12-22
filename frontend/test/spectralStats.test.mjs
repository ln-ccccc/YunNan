import test from 'node:test';
import assert from 'node:assert/strict';
import { meanScopeLabel, formatNumber } from '../src/utils/spectralStats.mjs';

test('光谱均值以服务端统计范围为准，旧记录按边界状态区分', () => {
  assert.equal(meanScopeLabel({ mean_scope: 'image', boundary_status: 'ok' }), '整幅影像平均值');
  assert.equal(meanScopeLabel({ mean_scope: 'mine_boundary' }), '矿界内平均值');
  assert.equal(meanScopeLabel({ boundary_status: 'no_boundary_overlap' }), '整幅影像平均值');
  assert.equal(meanScopeLabel({ boundary_status: 'ok' }), '矿界内平均值');
  assert.equal(meanScopeLabel({}), '平均值（范围未记录）');
});

test('光谱均值区分零、负数和不可用值', () => {
  assert.equal(formatNumber(0), '0.0000');
  assert.equal(formatNumber(-0.31256), '-0.3126');
  for (const value of [null, undefined, '', ' ', NaN, Infinity]) assert.equal(formatNumber(value), '暂无');
});
