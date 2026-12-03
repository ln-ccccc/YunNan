import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildIndexChart,
  describeIndexDefinition,
  describeIndexSources,
  hasSharedPeriods,
  indexNoDataText,
  indexOriginLabel,
  indexSourceDetail,
} from '../src/components/indexDisplay.js';

const importedPoint = (year, yearEnd, value) => ({ year, year_end: yearEnd, value, origin: 'imported', label: yearEnd === year ? String(year) : `${year}–${yearEnd}` });
const computedPoint = (year, value) => ({ year, year_end: year, value, origin: 'computed', label: String(year) });

test('指数曲线：横轴是统计周期，历史导入的两年均值不再被画成单个年份', () => {
  const entry = {
    origin: 'imported',
    source_file: 'NDVI_2year.xlsx',
    sources: [{ origin: 'imported', file: 'NDVI_2year.xlsx', periods: ['2017–2018', '2019–2020'] }],
    data: [importedPoint(2019, 2020, 0.3), importedPoint(2017, 2018, 0.2), importedPoint(2025, 2025, 0.6)],
  };
  const chart = buildIndexChart(entry, 'ndvi');
  assert.deepEqual(chart.labels, ['2017–2018', '2019–2020', '2025']);
  assert.equal(chart.series.length, 1);
  assert.equal(chart.series[0].name, '历史导入');
  assert.deepEqual(chart.series[0].data, [0.2, 0.3, 0.6]);
  assert.equal(chart.series[0].lineStyle.type, 'solid');
  // 周期之间没有观测：折线相连，不用平滑曲线画出数据里没有的起伏
  assert.equal(chart.series[0].smooth, false);
});

test('指数曲线：历史导入与系统计算分两条线，同周期各占一格', () => {
  const entry = {
    origin: 'mixed',
    source_file: 'NDVI_2year.xlsx',
    data: [
      importedPoint(2017, 2018, 0.2), importedPoint(2019, 2020, 0.3), importedPoint(2025, 2025, 0.6),
      computedPoint(2024, 0.88), computedPoint(2025, 0.91), computedPoint(2017, 0.9),
    ],
  };
  const chart = buildIndexChart(entry, 'ndvi');
  assert.deepEqual(chart.labels, ['2017', '2017–2018', '2019–2020', '2024', '2025']);
  assert.deepEqual(chart.series.map((item) => item.name), ['历史导入', '系统计算']);
  assert.deepEqual(chart.series[0].data, [null, 0.2, 0.3, null, 0.6]);
  assert.deepEqual(chart.series[1].data, [0.9, null, null, 0.88, 0.91]);
  assert.equal(chart.series[0].lineStyle.type, 'dashed');
  assert.equal(hasSharedPeriods(entry), true);
  assert.equal(indexOriginLabel(entry), '历史导入 + 系统计算');
});

test('指数曲线：旧文件的点没有 origin，按条目的 source_file 判断来源', () => {
  const legacyImported = { source_file: 'NDVI_2year.xlsx', data: [{ year: 2017, value: 0.4 }, { year: 2019, value: 0.5 }] };
  const chart = buildIndexChart(legacyImported, 'ndvi');
  assert.deepEqual(chart.labels, ['2017', '2019']);
  assert.equal(chart.series[0].name, '历史导入');
  const legacyComputed = { source_file: 'project_inference', data: [{ year: 2024, value: 0.3 }] };
  assert.equal(buildIndexChart(legacyComputed, 'ndvi').series[0].name, '系统计算');
  assert.equal(hasSharedPeriods(legacyImported), false);
});

test('来源说明：历史导入写明文件与周期，系统计算写明算法，旧迁移数据说明原始周期未记录', () => {
  assert.equal(
    describeIndexSources({ sources: [{ origin: 'imported', file: 'NDVI_2year.xlsx', periods: ['2017–2018', '2019–2020', '2021–2022', '2023–2024', '2025'] }] }),
    '历史导入：NDVI_2year.xlsx，2017–2018 … 2025（共 5 期）',
  );
  assert.equal(
    describeIndexSources({ sources: [{ origin: 'computed', note: 'x' }] }),
    '系统计算：解译平台「光谱指数计算」，取矿山边界内有效像元的均值（单年）',
  );
  assert.match(describeIndexSources({ sources: [{ origin: 'imported', file: 'NDVI_2year.xlsx', legacy: true }] }), /原始周期未记录/);
  assert.equal(describeIndexSources({ source_file: 'NDVI_2year.xlsx', sources: [] }), '历史导入：NDVI_2year.xlsx');
  assert.equal(describeIndexSources(null), '');

  // 先后导入过多份表：最近一次排最前（当前的值就是它给的），更早的只列文件名
  const twice = {
    origin: 'imported',
    sources: [
      { origin: 'imported', file: 'NDVI_2year_改动演练.xlsx', imported_at: '2026-12-02T08:58:37+00:00', periods: ['2017–2018', '2025'] },
      { origin: 'imported', file: 'NDVI_2year.xlsx', imported_at: '2026-12-02T08:58:44+00:00', periods: ['2017–2018', '2019–2020', '2021–2022', '2023–2024', '2025'] },
    ],
  };
  assert.equal(
    describeIndexSources(twice),
    '历史导入：NDVI_2year.xlsx，2017–2018 … 2025（共 5 期）；更早的导入：NDVI_2year_改动演练.xlsx',
  );
  // 徽标后面不重复写"历史导入"
  assert.equal(indexSourceDetail(twice), 'NDVI_2year.xlsx，2017–2018 … 2025（共 5 期）；更早的导入：NDVI_2year_改动演练.xlsx');
  const mixed = { origin: 'mixed', sources: [{ origin: 'imported', file: 'NDVI_2year.xlsx' }, { origin: 'computed' }] };
  assert.match(indexSourceDetail(mixed), /^历史导入：NDVI_2year\.xlsx；系统计算：/);
});

test('定义与缺失：定义由后端随条目下发；没有数据时明说"暂无真实数据"并指出入口', () => {
  assert.equal(
    describeIndexDefinition({ definition: { formula: '(近红外 − 红光) ÷ (近红外 + 红光)', reading: '取值 −1～1，越高植被越密' } }, 'NDVI'),
    'NDVI = (近红外 − 红光) ÷ (近红外 + 红光)。取值 −1～1，越高植被越密',
  );
  assert.equal(describeIndexDefinition({}, 'NDSI'), 'NDSI 取值 −1～1。');
  assert.equal(indexNoDataText({ message: '暂无真实的 NDBI 数据：……' }, 'NDBI'), '暂无真实的 NDBI 数据：……');
  assert.match(indexNoDataText(null, 'NDVI'), /暂无真实的 NDVI 数据.*项目工作台「指数数据」/);
  assert.equal(indexOriginLabel({ origin: 'missing' }), '暂无数据');
});
