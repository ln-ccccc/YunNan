import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyOverlapReport, describeOverlapAttention, needsConfirmation, overlapRowLabel } from '../src/utils/editorTopology.mjs';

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
