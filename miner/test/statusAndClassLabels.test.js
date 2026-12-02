import assert from 'node:assert/strict';
import test from 'node:test';

import { ACTIVITY_LABELS, formatActivityAction } from '../src/projectWorkspace/projectWorkspaceViewModel.js';
import { formatLandClass, formatMatrixClassLabel, LAND_CLASS_KEYS } from '../src/utils/landClassLabels.js';
import {
  formatJobStatus,
  formatSpatialResourceStatus,
  formatSpatialStage,
} from '../src/utils/projectStatusLabels.js';

const hasChinese = (text) => /[\u4e00-\u9fa5]/.test(String(text));

test('推理任务与空间任务的状态都有中文，运行中可按页面换说法，未知值原样显示', () => {
  // 取值来自后端 InferenceJob / 空间任务的状态集合
  for (const status of ['queued', 'running', 'succeeded', 'succeeded_with_fallback', 'partial_failed', 'failed', 'cancelled']) {
    assert.ok(hasChinese(formatJobStatus(status)), `状态 ${status} 缺少中文`);
  }
  assert.equal(formatJobStatus('running', '解译中'), '解译中');
  assert.equal(formatJobStatus('running'), '运行中');
  assert.equal(formatJobStatus('succeeded_with_fallback'), '已完成（CPU 回退）');
  // 不认识的值不吞掉：原样显示，便于发现后端新增了状态
  assert.equal(formatJobStatus('brand_new'), 'brand_new');
  assert.equal(formatJobStatus(undefined), '--');
});

test('空间资源状态与空间任务阶段显示中文', () => {
  // 后端 spatial 资源的原始状态：pending / processing / active / retained / failed
  for (const status of ['pending', 'processing', 'active', 'retained', 'failed']) {
    assert.ok(hasChinese(formatSpatialResourceStatus(status)), `资源状态 ${status} 缺少中文`);
  }
  // 空间任务的阶段：preparing / queued / tiling / assembling / completed / failed / cancelled
  for (const stage of ['preparing', 'queued', 'tiling', 'assembling', 'completed', 'failed', 'cancelled']) {
    assert.ok(hasChinese(formatSpatialStage(stage)), `阶段 ${stage} 缺少中文`);
  }
  assert.equal(formatSpatialStage(undefined), '--');
  assert.equal(formatSpatialResourceStatus('brand_new'), 'brand_new');
});

test('地类中文名与后端英文类名一一对应，顺序即类别编码 0–5', () => {
  assert.deepEqual([...LAND_CLASS_KEYS], ['grassland', 'forest', 'building', 'road', 'bareground', 'water']);
  assert.deepEqual(
    [...LAND_CLASS_KEYS].map((key) => formatLandClass(key)),
    ['草地', '林地', '建筑', '道路', '裸地', '水体'],
  );
  // 不认识的值与空值：原样返回，不编造名字
  assert.equal(formatLandClass('unknown'), 'unknown');
  assert.equal(formatLandClass(''), '');
  assert.equal(formatLandClass(undefined), '');
});

test('变化矩阵表头去掉期次前缀后取中文名', () => {
  assert.equal(formatMatrixClassLabel('T1_grassland'), '草地');
  assert.equal(formatMatrixClassLabel('T2_water'), '水体');
  assert.equal(formatMatrixClassLabel('FOREST'), '林地');
  assert.equal(formatMatrixClassLabel('T1_other'), 'other');
  assert.equal(formatMatrixClassLabel(''), '');
});

test('生产库出现过的事件类型，动作码全部有中文', () => {
  // 2026-12-02 查生产 project_activity_log 的 23 种 event_type，按后端规则转成动作码
  const eventTypes = [
    'inference_result_published', 'dataset_created', 'project_archived', 'project_deleted', 'project_created',
    'export_created', 'spatial_resource_activated', 'project_updated', 'spatial_job_queued', 'project_restored',
    'indices_imported', 'backup_created', 'project_imported', 'backup_restored', 'spatial_resource_removed',
    'inference_failed', 'legacy_indices_migrated', 'mine_binding_replaced', 'yunnan_project_seeded',
    'spatial_job_retried', 'project_undeleted', 'dataset_deleted', 'basemap_reactivated',
  ];
  const codesByEventType = {
    dataset_created: 'DATASET_REGISTERED', backup_created: 'SNAPSHOT_CREATED', backup_restored: 'SNAPSHOT_RESTORED',
  };
  for (const eventType of eventTypes) {
    const code = codesByEventType[eventType] || eventType.toUpperCase();
    assert.ok(hasChinese(formatActivityAction(code)), `事件 ${eventType}（动作码 ${code}）缺少中文`);
  }
  assert.ok(!hasChinese(formatActivityAction('SOMETHING_NEW')), '未知动作码应原样显示，不能假装认识');
  assert.equal(ACTIVITY_LABELS.PROJECT_DELETED, '删除项目');
});
