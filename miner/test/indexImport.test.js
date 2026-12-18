import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildIndexUploadPayload,
  fileToBase64,
  formatIndexConflict,
  sourceLabelOf,
  statusLineOf,
  summarizeIndexPlan,
} from '../src/projectWorkspace/indexImport.js';

test('指数 Excel：读成 base64 上传体（与矿山边界导入同一套 JSON 传法）', async () => {
  const file = new File([new Uint8Array([0, 1, 2, 250, 251, 255])], 'NDVI_2year.xlsx');
  const payload = buildIndexUploadPayload(file.name, await fileToBase64(file), { index_type: 'ndvi', dry_run: false });
  assert.deepEqual(payload, { filename: 'NDVI_2year.xlsx', content_b64: 'AAEC+vv/', index_type: 'ndvi', dry_run: false });
});

test('现状卡片：有数据/无数据、来源、统计周期', () => {
  assert.equal(sourceLabelOf({ points_imported: 0, points_computed: 0 }), '暂无真实数据');
  assert.equal(sourceLabelOf({ points_imported: 10, points_computed: 0 }), '历史导入');
  assert.equal(sourceLabelOf({ points_imported: 10, points_computed: 2 }), '历史导入 + 系统计算');
  assert.equal(statusLineOf({ mines_with_data: 0 }), '还没有数据');
  assert.equal(statusLineOf({ mines_with_data: 565, periods: ['2017–2018', '2019–2020'] }), '565 座矿山有数据；统计周期：2017–2018、2019–2020');
  assert.equal(statusLineOf({ mines_with_data: 565, periods: ['2017–2018', '2019–2020', '2021–2022', '2023–2024', '2025'] }), '565 座矿山有数据；统计周期：2017–2018 … 2025（共 5 期）');
});

test('预览结论：真实 NDVI 表导入项目 10 的情形——565 座对上、编号 1 不属于项目、全部是新增', () => {
  const summary = summarizeIndexPlan({
    mines_matched: 565, mines_unbound: 1, unbound_samples: [1], conflict_total: 0, conflicts: [],
    points: { to_add: 2825, unchanged: 0, to_overwrite: 0, kept_existing: 0, kept_computed: 0 },
    issue_counts: {}, periods: [{ label: '2017–2018' }],
  });
  assert.equal(summary.headline, '565 座矿山：新增 2825 个值');
  assert.deepEqual(summary.warnings, ['有 1 行的矿山编号不属于本项目（如 1），不会导入']);
  assert.equal(summary.canConfirm, true);
  assert.equal(summary.needsOverwrite, false);
});

test('预览结论：同一份表重复导入——没有改动就不让重复写；有冲突时提示并可勾选覆盖', () => {
  const again = summarizeIndexPlan({ mines_matched: 2, points: { to_add: 0, unchanged: 10, to_overwrite: 0, kept_existing: 0, kept_computed: 0 }, conflicts: [] });
  assert.equal(again.canConfirm, false);
  assert.equal(again.nothingToChange, true);
  assert.match(again.headline, /已经都在系统里/);

  // 数据都在、只是表里改了几个值：不勾选覆盖就没有可写入的变化，要说清有几个不同
  const allPresent = summarizeIndexPlan({
    mines_matched: 565, conflict_total: 6,
    conflicts: [{ fid: 696, year: '2017–2018', kind: 'imported_differs', existing: 0.191, incoming: 0.291 }],
    points: { to_add: 0, unchanged: 2819, to_overwrite: 0, kept_existing: 6, kept_computed: 0 },
  });
  assert.equal(allPresent.canConfirm, false);
  assert.equal(allPresent.needsOverwriteToProceed, true);
  assert.match(allPresent.headline, /2819 个值完全相同，6 个值不同.*请勾选「覆盖」/);

  const clash = summarizeIndexPlan({
    mines_matched: 1, mines_unbound: 0, conflict_total: 3,
    conflicts: [
      { fid: 101, year: '2017–2018', kind: 'imported_differs', existing: 0.2, incoming: 0.25 },
      { fid: 101, year: '2025', kind: 'kept_computed', incoming: 0.7 },
      { fid: 101, year: '2025', kind: 'imported_differs', existing: 0.6, incoming: 0.7 },
    ],
    points: { to_add: 3, unchanged: 0, to_overwrite: 0, kept_existing: 2, kept_computed: 1 },
  });
  assert.equal(clash.needsOverwrite, true);
  assert.equal(clash.canConfirm, true);
  // 勾选覆盖后冲突条目变成"将覆盖"：勾选框要留着，才能取消勾选
  const checked = summarizeIndexPlan({
    mines_matched: 2, conflict_total: 6,
    conflicts: [{ fid: 696, year: '2017–2018', kind: 'overwritten', existing: 0.191, incoming: 0.291 }],
    points: { to_add: 0, unchanged: 2819, to_overwrite: 6, kept_existing: 0, kept_computed: 0 },
  });
  assert.equal(checked.needsOverwrite, true);
  assert.equal(checked.headline, '2 座矿山：覆盖 6 个历史导入值，2819 个值已存在、保持不变');
  assert.match(clash.headline, /新增 3 个值，2 个不同的历史导入值保留现有值/);
  assert.ok(clash.warnings.some((text) => /保留系统计算值/.test(text)));
  assert.ok(clash.warnings.some((text) => /勾选「覆盖」/.test(text)));
  assert.equal(formatIndexConflict({ year: '2017–2018', kind: 'imported_differs', existing: 0.2, incoming: 0.25 }), '2017–2018：现有 0.200，表中 0.250');
  assert.match(formatIndexConflict({ year: '2025', kind: 'kept_computed', incoming: 0.7 }), /已有系统计算值/);
});

test('预览结论：早期迁移进来的旧数据只有起始年——值相同时确认后补周期，不当成新数据重复存', () => {
  const legacy = summarizeIndexPlan({
    mines_matched: 565, mines_unbound: 1, conflict_total: 0, conflicts: [],
    points: { to_add: 0, unchanged: 2825, to_overwrite: 0, kept_existing: 0, kept_computed: 0, relabeled: 2825 },
  });
  assert.match(legacy.headline, /已经都在系统里（2825 个值完全相同）；确认后给 2825 个早期迁移进来的值补上统计周期和来源，数值不变/);
  assert.equal(legacy.canConfirm, true);
  assert.equal(legacy.nothingToChange, false);
});

test('预览结论：没有本项目的矿山时不能确认；质量问题逐类提示', () => {
  const blocked = summarizeIndexPlan({ mines_matched: 0, mines_unbound: 3, points: {}, conflicts: [] });
  assert.equal(blocked.canConfirm, false);
  assert.match(blocked.headline, /没有本项目的矿山/);
  const dirty = summarizeIndexPlan({
    mines_matched: 2, points: { to_add: 4 }, conflict_total: 0, conflicts: [], ignored_columns: ['备注'],
    issue_counts: { out_of_range: 1, duplicate_merged: 2 },
  });
  assert.deepEqual(dirty.warnings, ['超出 −1～1 的单元格，已忽略：1 处', '重复且数值相同的行，已合并：2 处', '未识别、已忽略的列：备注']);

  // 真实 NDVI 表的 2022 列只有编号 1 有值：列被识别了，但本项目的矿山一个值都没有，要明说不会导入
  const real = summarizeIndexPlan({
    mines_matched: 565, mines_unbound: 1, unbound_samples: [1], conflict_total: 0, conflicts: [],
    points: { to_add: 2825, unchanged: 0, to_overwrite: 0, kept_existing: 0, kept_computed: 0 },
    periods: ['2017–2018', '2019–2020', '2021–2022', '2023–2024', '2025', '2022'].map((label) => ({ label })),
    periods_written: ['2017–2018', '2019–2020', '2021–2022', '2023–2024', '2025'].map((label) => ({ label })),
  });
  assert.deepEqual(real.warnings, ['有 1 行的矿山编号不属于本项目（如 1），不会导入', '表里的 2022 列在本项目的矿山里没有数值，不会导入']);
});
