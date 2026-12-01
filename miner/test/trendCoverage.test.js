import assert from 'node:assert/strict';
import test from 'node:test';

import {
  comparability,
  formatCommonValidCell,
  formatCoverageCell,
  formatDeltaCell,
  warnPercentText,
} from '../src/components/trendCoverage.js';

// 可比性由后端按两期解译范围的空间交集（共同有效范围）判定，前端只呈现
const incomparable = {
  fid: 424, comparable: false, common_valid_ratio: 0.0565, common_valid_area_m2: 3656.1,
  start_coverage_ratio: 0.9974, end_coverage_ratio: 0.0571, delta_percent: -65.89,
};
const comparable = { fid: 7, comparable: true, common_valid_ratio: 0.97, common_valid_area_m2: 630000, delta_percent: 1.2 };

test('comparability comes straight from the backend verdict', () => {
  assert.equal(comparability(incomparable), 'incomparable');
  assert.equal(comparability(comparable), 'comparable');
  // 没有共同有效范围数据（或没配提醒值）时不猜
  assert.equal(comparability({ comparable: null, start_coverage_ratio: 0.9, end_coverage_ratio: 0.9 }), 'unknown');
  assert.equal(comparability({}), 'unknown');
});

test('coverage cells list both endpoints and the common range', () => {
  assert.equal(formatCoverageCell(incomparable), '99.7% → 5.7%');
  assert.equal(formatCommonValidCell(incomparable), '3,656 m²（5.7%）');
  assert.equal(formatCoverageCell({ start_coverage_ratio: 0.9974 }), '99.7% → 未知');
  assert.equal(formatCommonValidCell({}), '未知');
  assert.equal(formatCommonValidCell({ common_valid_ratio: 0.5 }), '比例未知（50.0%）');
});

test('an incomparable mine gets no rise or fall number', () => {
  assert.equal(formatDeltaCell(incomparable), '不可比');
  assert.equal(formatDeltaCell(comparable), '1.20');
  // 未判定的照常给数，由界面加「可比性未判定」标记
  assert.equal(formatDeltaCell({ comparable: null, delta_percent: -3.456 }), '-3.46');
  assert.equal(formatDeltaCell({ comparable: true, delta_percent: null }), '-');
});

test('warn percent text says when no threshold is configured', () => {
  assert.equal(warnPercentText(0.8), '80%');
  assert.equal(warnPercentText(null), '（未配置）');
});
