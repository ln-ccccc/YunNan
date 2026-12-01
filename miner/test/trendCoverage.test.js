import assert from 'node:assert/strict';
import test from 'node:test';

import { formatCoverageCell, isIncomparable, trendCoverageThreshold } from '../src/components/trendCoverage.js';

// 趋势表的「解译范围」：某一期影像只盖住矿区一角时，两期占比相减得到的升降没有意义
const partial = { fid: 424, start_coverage_ratio: 0.9974, end_coverage_ratio: 0.057, delta_percent: -65.89 };

test('a row is incomparable as soon as either endpoint is known to cover too little of the mine', () => {
  assert.equal(isIncomparable(partial, 0.8), true);
  assert.equal(isIncomparable({ start_coverage_ratio: 0.99, end_coverage_ratio: 0.97 }, 0.8), false);
  // 只有起始年份低：同样不可比
  assert.equal(isIncomparable({ start_coverage_ratio: 0.4, end_coverage_ratio: null }, 0.8), true);
  // 两端都无从得知：不算不可比（不把未知当成 0）
  assert.equal(isIncomparable({ start_coverage_ratio: null, end_coverage_ratio: null }, 0.8), false);
  assert.equal(isIncomparable({}, 0.8), false);
});

test('coverage cell lists both endpoints and says 未知 where the backend cannot tell', () => {
  assert.equal(formatCoverageCell(partial), '99.7% → 5.7%');
  assert.equal(formatCoverageCell({ start_coverage_ratio: 0.9974 }), '99.7% → 未知');
  assert.equal(formatCoverageCell({}), '未知');
});

test('threshold comes from the report and falls back to the documented default', () => {
  assert.equal(trendCoverageThreshold({ coverage_warn_ratio: 0.6 }), 0.6);
  assert.equal(trendCoverageThreshold({ coverage_warn_ratio: null }), 0.8);
  assert.equal(trendCoverageThreshold(null), 0.8);
  // 配置值超出 0~1 视为没给
  assert.equal(trendCoverageThreshold({ coverage_warn_ratio: 80 }), 0.8);
});
