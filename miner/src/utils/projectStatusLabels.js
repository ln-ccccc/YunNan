// 项目相关的状态与动作码中文映射的唯一来源（收敛 3 处重复定义，gui-audit #7/#M4）。
// 新增消费方一律 import 本模块，禁止在组件内再建本地映射表。
export const LIFECYCLE_STATUS_LABELS = Object.freeze({
  draft: '草稿',
  active: '进行中',
  completed: '已完成',
  archived: '已归档',
});

export function formatLifecycleStatus(status) {
  return LIFECYCLE_STATUS_LABELS[status] || status || '--';
}

// 后台任务（推理任务、空间任务）的状态取值；success 是早期活动记录里的写法
export const JOB_STATUS_LABELS = Object.freeze({
  queued: '排队中',
  running: '运行中',
  succeeded: '已完成',
  success: '成功',
  succeeded_with_fallback: '已完成（CPU 回退）',
  partial_failed: '部分失败',
  failed: '失败',
  cancelled: '已取消',
});

/** runningText：同一状态在不同页面按业务说法显示（项目选择器里叫"解译中"）。 */
export function formatJobStatus(status, runningText) {
  if (status === 'running' && runningText) return runningText;
  return JOB_STATUS_LABELS[status] || status || '--';
}

// 空间资源（矿山边界、底图）的原始状态取值
export const SPATIAL_RESOURCE_STATUS_LABELS = Object.freeze({
  pending: '待处理',
  processing: '处理中',
  active: '使用中',
  retained: '已保留',
  failed: '失败',
});

export function formatSpatialResourceStatus(status) {
  return SPATIAL_RESOURCE_STATUS_LABELS[status] || status || '--';
}

// 空间任务的阶段
export const SPATIAL_STAGE_LABELS = Object.freeze({
  preparing: '准备中',
  queued: '排队中',
  tiling: '切片中',
  assembling: '整理中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
});

export function formatSpatialStage(stage) {
  return SPATIAL_STAGE_LABELS[stage] || stage || '--';
}
