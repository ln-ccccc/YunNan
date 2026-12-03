import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildClassificationItems,
  buildMatrixYearLabels,
  buildOriginalImageryItems,
  buildRatioCoverageRow,
  buildTraceabilityYears,
  changeMatrixStateNote,
  formatImagerySize,
} from '../src/components/mineDetailPresentation.js';

test('single-year classification stays visible without a change matrix', () => {
  const items = buildClassificationItems({
    old_year: null,
    new_year: 2022,
    images: { old: null, new: '/new.png' },
    has_change_matrix: false,
  });

  assert.deepEqual(items, [
    { key: 'new', title: '当前地物分类', year: 2022, url: '/new.png' },
  ]);
});

test('matrix and classification labels use real result years', () => {
  const data = {
    old_year: 2020,
    new_year: 2022,
    images: { old: '/old.png', new: '/new.png' },
  };

  assert.deepEqual(buildMatrixYearLabels(data), { old: 2020, new: 2022 });
  assert.deepEqual(buildClassificationItems(data).map((item) => item.year), [2020, 2022]);
});

test('buildOriginalImageryItems normalizes rows and flags missing files as non-downloadable', () => {
  const items = buildOriginalImageryItems({
    fid: 713,
    items: [
      {
        job_id: 'j-1', year: 2024, filename: 'abc.tif', size_bytes: 572 * 1024 * 1024,
        file_exists: true, job_status: 'succeeded_with_fallback', created_at: '2026-09-22T08:40:00',
      },
      { job_id: 'j-2', year: null, filename: 'gone.tif', size_bytes: null, file_exists: false, job_status: 'failed' },
    ],
  });
  assert.equal(items.length, 2);
  assert.equal(items[0].title, '原始影像（2024）');
  assert.equal(items[0].sizeText, '572.0MB');
  assert.equal(items[0].statusText, '已完成（CPU 回退）');
  assert.equal(items[0].downloadable, true);
  // 文件缺失仍保留行（溯源要能看到用过哪个输入），但不可下载
  assert.equal(items[1].title, '原始影像（未知年份）');
  assert.equal(items[1].sizeText, '文件缺失');
  assert.equal(items[1].downloadable, false);
  assert.ok(items[1].key.includes('j-2'));
});

test('buildOriginalImageryItems tolerates missing payload shapes', () => {
  assert.deepEqual(buildOriginalImageryItems(null), []);
  assert.deepEqual(buildOriginalImageryItems({}), []);
  assert.deepEqual(buildOriginalImageryItems({ items: 'not-a-list' }), []);
});

test('formatImagerySize covers the human ladder and malformed input', () => {
  assert.equal(formatImagerySize(0), '0B');
  assert.equal(formatImagerySize(2048), '2.0KB');
  assert.equal(formatImagerySize(3 * 1024 * 1024), '3.0MB');
  assert.equal(formatImagerySize(2.5 * 1024 * 1024 * 1024), '2.50GB');
  assert.equal(formatImagerySize(null), '未知大小');
  assert.equal(formatImagerySize('abc'), '未知大小');
});

test('changeMatrixStateNote stays silent for current matrices and legacy payloads', () => {
  // 已按人工修订重算 / 没有人工修订：不需要提示
  assert.deepEqual(changeMatrixStateNote({ change_matrix_state: 'revised' }, { has_change_matrix: true }), { state: 'revised', note: '' });
  assert.deepEqual(changeMatrixStateNote({ change_matrix_state: 'inference' }, { has_change_matrix: true }), { state: 'inference', note: '' });
  // 旧版后端的响应没有这两个字段：照旧不提示，不报错
  assert.deepEqual(changeMatrixStateNote({}, undefined), { state: null, note: '' });
  assert.deepEqual(changeMatrixStateNote(null, null), { state: null, note: '' });
});

test('changeMatrixStateNote explains terminal states in the backend wording', () => {
  const empty = changeMatrixStateNote(
    { change_matrix_state: 'revised_empty', change_matrix_note: '有一期图斑为空，没有地类转移数据' },
    { has_change_matrix: false },
  );
  assert.equal(empty.note, '有一期图斑为空，没有地类转移数据');

  const unavailable = changeMatrixStateNote(
    { change_matrix_state: 'unavailable', change_matrix_note: '变化矩阵无法按审校矢量计算（2023 年 label 缺失）' },
    { has_change_matrix: true },
  );
  assert.equal(unavailable.note, '变化矩阵无法按审校矢量计算（2023 年 label 缺失）');
});

test('changeMatrixStateNote flags a stale matrix while the rebuild is pending', () => {
  const pending = { change_matrix_state: 'pending', change_matrix_note: '正在按人工修订重算变化矩阵，稍后自动更新' };
  // 页面上还挂着一张（重算前的）矩阵：必须说明它不是现值
  const stale = changeMatrixStateNote(pending, { has_change_matrix: true });
  assert.match(stale.note, /正在按人工修订重算/);
  assert.match(stale.note, /重算前的内容/);
  // 没有矩阵可显示（例如被推理发布清空）：只提示正在重算
  const bare = changeMatrixStateNote(pending, { has_change_matrix: false });
  assert.equal(bare.note, '正在按人工修订重算变化矩阵，稍后自动更新');
  assert.equal(bare.state, 'pending');
});

// 2026-11-28 变化矩阵覆盖率披露
import { buildMatrixCoverage, matrixRowHasSamples, formatAreaM2 } from '../src/components/mineDetailPresentation.js';

const coverageMatrix = (overrides = {}) => ({
  has_change_matrix: true,
  old_year: 2022,
  new_year: 2025,
  coverage: {
    old_year: 2022, new_year: 2025, roi_area_m2: 152331, old_valid_area_m2: 152136,
    new_valid_area_m2: 8732, common_valid_area_m2: 8726, old_valid_ratio: 0.9987,
    new_valid_ratio: 0.0573, common_valid_ratio: 0.0573,
    note: '变化矩阵仅统计两期均有有效分类、且位于矿区边界内的区域，不代表整个矿区。',
  },
  area_m2: [[10, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0]],
  coverage_warn_ratio: null,
  ...overrides,
});

test('matrix coverage lists each year, the common area and the ROI share', () => {
  const view = buildMatrixCoverage(coverageMatrix());
  assert.equal(view.legacy, false);
  assert.equal(view.warn, false);
  assert.match(view.note, /不代表整个矿区/);
  const text = view.lines.map((line) => `${line.label}:${line.value}`).join('|');
  assert.match(text, /矿区面积:15\.23 公顷/);
  assert.match(text, /2025 年有效覆盖:8732 m²（5\.7%）/);
  assert.match(text, /两期共同有效:8726 m²（5\.7%）/);
});

test('low-coverage reminder only fires when a threshold is configured', () => {
  assert.equal(buildMatrixCoverage(coverageMatrix({ coverage_warn_ratio: null })).warn, false);
  const warned = buildMatrixCoverage(coverageMatrix({ coverage_warn_ratio: 0.3 }));
  assert.equal(warned.warn, true);
  assert.match(warned.note, /仅占矿区 5\.7%，低于提醒值 30%/);
});

test('legacy matrix without coverage is flagged as unaligned', () => {
  const view = buildMatrixCoverage({ has_change_matrix: true, matrix: [] });
  assert.equal(view.legacy, true);
  assert.equal(view.warn, true);
  assert.match(view.note, /未做空间对齐/);
});

test('missing ROI ratio is shown as not computable, not 0%', () => {
  const data = coverageMatrix();
  data.coverage = { ...data.coverage, roi_area_m2: null, common_valid_ratio: null, old_valid_ratio: null, new_valid_ratio: null };
  const text = buildMatrixCoverage(data).lines.map((line) => line.value).join('|');
  assert.match(text, /无法计算/);
  assert.doesNotMatch(text, /0\.0%/);
  assert.equal(formatAreaM2(null), '未知');
});

test('rows without samples are distinguished from real zero change', () => {
  const data = coverageMatrix();
  assert.equal(matrixRowHasSamples(data, 0), true);
  assert.equal(matrixRowHasSamples(data, 2), false);
  assert.equal(matrixRowHasSamples({ has_change_matrix: true }, 2), true, 'legacy data without areas keeps old display');
});

// 2026-12-01 真实数据：某矿 2025 年影像只盖住矿区 5.7%，页面上却写着「草地 83%」——
// 地类占比的分母是图斑自身，必须让使用人看得到每一年到底解译了多大范围
test('year rows say how much of the mine each year covers and only count manual revisions', () => {
  const traceability = {
    years: [
      {
        year: 2022, result_id: 11, vector_status: 'ready', feature_count: 56,
        revisions: [
          { revision_no: 1, action: 'manual_save', actor: 'qa' },
          { revision_no: 0, action: 'baseline_created', actor: 'system' },
        ],
        coverage: { interpreted_ratio: 0.9972, mine_area_m2: 64682 },
      },
      {
        year: 2025, result_id: 12, vector_status: 'ready', feature_count: 72,
        revisions: [{ revision_no: 0, action: 'baseline_created', actor: 'system' }],
        coverage: { interpreted_ratio: 0.0571, mine_area_m2: 64682 },
      },
      { year: 2020, result_id: 9, vector_status: 'vector_failed', revisions: [], coverage: null },
    ],
  };
  const years = buildTraceabilityYears(traceability, 0.8);
  assert.deepEqual(years.map((year) => year.year), [2025, 2022, 2020]);
  assert.equal(years[0].coverage.text, '解译范围占矿区 5.7%');
  assert.equal(years[0].coverage.warn, true);
  assert.equal(years[0].revisionCount, 0, '自动生成的基线不算修订');
  assert.equal(years[0].vectorStatusText, '已生成图斑');
  assert.equal(years[1].coverage.text, '解译范围占矿区 99.7%');
  assert.equal(years[1].coverage.warn, false);
  assert.equal(years[1].revisionCount, 1);
  assert.deepEqual(years[1].revisions.map((revision) => revision.action), ['人工保存', '自动生成']);
  assert.equal(years[2].coverage, null);
  assert.equal(years[2].vectorStatusText, '图斑生成失败');

  // 历年占比表最上面的一行，年份顺序与表头一致（正序）
  const row = buildRatioCoverageRow(traceability, 0.8);
  assert.equal(row.label, '解译范围占矿区（%）');
  assert.deepEqual(row.cells, ['—', '99.7', '5.7']);
  assert.deepEqual(row.warns, [false, false, true]);
});

test('coverage reminder uses the documented default when the backend sends no threshold', () => {
  const traceability = { years: [{ year: 2024, result_id: 1, revisions: [], coverage: { interpreted_ratio: 0.6 } }] };
  assert.equal(buildTraceabilityYears(traceability, undefined)[0].coverage.warn, true);
  assert.equal(buildTraceabilityYears(traceability, 0.5)[0].coverage.warn, false, '接口显式给了提醒值就按接口的算');
  const wholeMine = { years: [{ year: 2024, revisions: [], coverage: { interpreted_ratio: 0.9999 } }] };
  assert.equal(buildTraceabilityYears(wholeMine, 0.8)[0].coverage.text, '解译范围覆盖整个矿区');
  assert.equal(buildRatioCoverageRow(wholeMine, 0.8).cells[0], '100');
  // 没有任何一年算得出比例：不出这一行
  assert.equal(buildRatioCoverageRow({ years: [{ year: 2024, revisions: [], coverage: null }] }, 0.8), null);
  assert.deepEqual(buildTraceabilityYears(null), []);
});
