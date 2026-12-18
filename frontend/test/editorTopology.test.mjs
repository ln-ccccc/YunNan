import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyOverlapReport, describeOverlapAttention, describeRollbackOverlap, needsConfirmation, overlapRowLabel, rollbackConfirmMessage } from '../src/utils/editorTopology.mjs';

const row = (status, inside) => ({ status, ...(inside === undefined ? {} : { inside_historical_overlap: inside }) });
const report = (overlaps, change = {}) => ({ overlaps, overlap_change: { gained_area_m2: 0, lost_area_m2: 0, ...change } });
const area = (value) => Number(value || 0).toFixed(2);

test('只有 new / increased / changed 需要确认，历史重叠与消除、减少不需要', () => {
  assert.deepEqual(['new', 'increased', 'changed'].filter((status) => needsConfirmation(row(status))), ['new', 'increased', 'changed']);
  for (const status of ['unchanged', 'reduced', 'removed']) assert.equal(needsConfirmation(row(status)), false);
  assert.equal(needsConfirmation(undefined), false);
});

test('带新编号的新画图斑压到别人身上，算真新增重叠，不说成编号变化', () => {
  const result = classifyOverlapReport(report([row('new', false)], { gained_area_m2: 12.5 }));
  assert.equal(result.genuine.length, 1);
  assert.equal(result.insideHistorical.length, 0);
  assert.match(describeOverlapAttention(report([row('new', false)], { gained_area_m2: 12.5 }), area), /1 对新增或扩大的重叠，新增重叠范围 12\.50 m²/);
  assert.doesNotMatch(describeOverlapAttention(report([row('new', false)])), /编号/);
});

test('拆分、合并后历史重叠改挂到新编号：照实列出，但说明没有新增重叠范围', () => {
  const split = report([row('removed'), row('new', true), row('new', true), row('unchanged')]);
  const result = classifyOverlapReport(split);
  assert.deepEqual((result.attention.length, result.insideHistorical.length, result.genuine.length), (2, 2, 0));
  const text = describeOverlapAttention(split, area);
  assert.match(text, /2 对落在当前版本已有的重叠范围之内，没有新增重叠范围/);
  assert.doesNotMatch(text, /新增或扩大的重叠，新增/);
  assert.equal(overlapRowLabel(row('new', true), '新关系'), '编号变化');
});

test('真新增与纯编号变化同时出现时分开计数', () => {
  const mixed = report([row('new', true), row('new', false), row('increased', false)], { gained_area_m2: 3 });
  const text = describeOverlapAttention(mixed, area);
  assert.match(text, /2 对新增或扩大的重叠，新增重叠范围 3\.00 m²；1 对落在当前版本已有的重叠范围之内/);
  assert.equal(overlapRowLabel(row('increased', true), '增加'), '增加（在已有重叠范围内）');
  assert.equal(overlapRowLabel(row('reduced', false), '减少'), '减少');
});

test('旧服务端的报告没有新字段：退回笼统说法，没有需要确认的重叠时不说话', () => {
  assert.equal(describeOverlapAttention(report([row('new')])), '发现 1 对新增或扩大的重叠');
  assert.equal(describeOverlapAttention(report([row('unchanged'), row('removed')])), '');
  assert.equal(describeOverlapAttention(null), '');
  assert.equal(overlapRowLabel(row('new'), '新关系'), '新关系');
});

test('回滚确认框按「变回目标版本当时的状态」说重叠，不套拆分合并的说法，并说明回滚不修正', () => {
  const restored = report([row('new', true), row('new', true), row('increased', true), row('removed'), row('unchanged')], { gained_area_m2: 207.5, lost_area_m2: 12 });
  const text = describeRollbackOverlap(restored, 68, area);
  assert.equal(text, '重叠会变回 V68 当时的状态：与当前版本相比新增 2 对、扩大 1 对、消除 1 对（新增重叠范围 207.50 m²，消失 12.00 m²）。恢复后出现的重叠都是 V68 原有的，回滚不会修正，可在恢复后用「检查几何」查看并处理。');
  const message = rollbackConfirmMessage({ target_revision: { feature_count: 77 }, diff: { counts: { added: 1 } }, topology: restored }, 68, 70, area, 'qa · 2026/12/5 08:50');
  assert.match(message, new RegExp(`${text}$`));
  assert.match(message, /并创建新版本 V70；历史版本保持不变。/);
});

test('回滚只消除或减少重叠时不提「恢复后出现的重叠」；没有变化、报告不完整各有说法', () => {
  const fewer = describeRollbackOverlap(report([row('removed', 2), row('removed'), row('reduced')], { lost_area_m2: 5 }), 3, area);
  assert.equal(fewer, '重叠会变回 V3 当时的状态：与当前版本相比减少 1 对、消除 2 对（消失 5.00 m²）。');
  assert.equal(describeRollbackOverlap(report([row('unchanged')]), 3), '重叠情况与当前版本相同。');
  assert.equal(describeRollbackOverlap({ overlaps: [] }, 3), '');
  assert.equal(describeRollbackOverlap(null, 3), '');
  assert.match(rollbackConfirmMessage({ diff: { counts: {} }, topology: report([]), target_revision: { feature_count: 2 } }, 5, 9), /重叠情况与当前版本相同。$/);
});
