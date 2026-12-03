export const ACTIVITY_LABELS = {
  PROJECT_CREATED: '创建项目',
  PROJECT_UPDATED: '更新项目',
  MINE_BINDING_REPLACED: '更新矿山绑定',
  DATASET_REGISTERED: '登记推理影像',
  PROJECT_ARCHIVED: '归档项目',
  PROJECT_RESTORED: '恢复项目',
  SPATIAL_RESOURCE_REMOVED: '移除空间资源版本',
  SPATIAL_RESOURCE_ACTIVATED: '激活空间资源',
  SPATIAL_JOB_QUEUED: '提交空间处理任务',
  SPATIAL_JOB_RETRIED: '重试空间处理任务',
  SPATIAL_JOB_CANCEL_REQUESTED: '请求取消空间处理任务',
  EXPORT_CREATED: '生成导出成果',
  SNAPSHOT_CREATED: '生成项目配置快照',
  SNAPSHOT_RESTORED: '恢复项目配置快照',
  INFERENCE_RESULT_PUBLISHED: '发布解译成果',
  INFERENCE_FAILED: '解译任务失败',
  // 2026-12-02 生产走查：这几类事件后端没有单独的动作码，按事件名大写直接上屏（BASEMAP_REACTIVATED 等）
  INDICES_IMPORTED: '导入光谱指数',
  BASEMAP_REACTIVATED: '重新激活底图',
  DATASET_DELETED: '删除数据登记',
  PROJECT_UNDELETED: '恢复已删除项目',
  LEGACY_INDICES_MIGRATED: '迁移历史指数数据',
  LEGACY_DATA_MIGRATED: '迁移历史成果',
  YUNNAN_PROJECT_SEEDED: '初始化云南示例项目',
  // service.py ACTION_CODE_BY_EVENT_TYPE 之外的回退码（timeline 上屏 PROJECT_IMPORTED / PROJECT_DELETED）
  PROJECT_IMPORTED: '导入快照',
  PROJECT_DELETED: '删除项目',
  PROJECT_PURGED: '彻底删除项目',
};

export function formatActivityAction(actionCode) {
  return ACTIVITY_LABELS[actionCode] || actionCode || '未知操作';
}


export function createSlice() {
  return { data: null, loading: false, error: '' };
}


export function createSelectionGate() {
  let revision = 0;
  return {
    next() {
      revision += 1;
      return revision;
    },
    isCurrent(token) {
      return token === revision;
    },
  };
}


export const INVALIDATION = {
  project: ['list', 'overview', 'activity'],
  spatial: ['overview', 'assets', 'activity', 'mineOptions', 'spatial'],
  dataset: ['overview', 'assets', 'activity'],
  export: ['overview', 'assets', 'exports', 'activity'],
  snapshot: ['overview', 'assets', 'snapshots', 'activity'],
  restoreSnapshot: ['list', 'overview', 'assets', 'activity', 'exports', 'snapshots', 'mineOptions', 'spatial'],
};


export const NEXT_ACTION_LABELS = {
  IMPORT_MINE_BOUNDARY: '导入矿山边界',
  CONFIGURE_BASEMAP: '配置空间资源',
  REGISTER_INFERENCE_INPUT: '登记推理影像',
  REVIEW_RESULT: '审阅成果',
};

export const NEXT_ACTION_TARGETS = {
  IMPORT_MINE_BOUNDARY: 'spatial-resources',
  CONFIGURE_BASEMAP: 'spatial-resources',
  REGISTER_INFERENCE_INPUT: 'dataset-registration',
  REVIEW_RESULT: 'project-assets',
};


export function formatActionLabel(actionCode) {
  return NEXT_ACTION_LABELS[actionCode] || actionCode || '未知操作';
}


export function actionTarget(actionCode) {
  return NEXT_ACTION_TARGETS[actionCode] || null;
}


export function resolveSpatialWizardStep(spatial = {}) {
  const jobs = Array.isArray(spatial?.jobs) ? spatial.jobs : [];
  if (jobs.some((job) => ['queued', 'running'].includes(job?.status))) return 4;

  const missingResources = spatial?.missing_resources;
  if (Array.isArray(missingResources) && missingResources.includes('mine_vector')) return 2;
  if (Array.isArray(missingResources) && missingResources.includes('basemap')) return 3;
  return 4;
}
