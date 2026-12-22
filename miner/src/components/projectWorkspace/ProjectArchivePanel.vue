<template>
  <section class="archive-panel">
    <div class="panel-title-row">
      <h2>项目档案</h2>
      <span class="muted-text">一项目一档案：资产台账 · 配置快照 · 活动时间线</span>
    </div>
    <p v-if="error" class="error-text error-strip">{{ error }}（以下为最近一次可用数据）</p>
    <p v-if="loading && !assetCount && !backups.length && !activities.length" class="empty-block">档案加载中…</p>
    <template v-else>
      <div class="archive-grid">
        <article class="archive-card">
          <h3>资产台账（{{ assetCount }} 项）</h3>
          <ul class="asset-type-list">
            <li v-for="row in assetTypeRows" :key="row.type">
              <span>{{ row.label }}</span>
              <strong>{{ row.count }}</strong>
            </li>
            <li v-if="!assetTypeRows.length" class="muted-text">暂无资产</li>
          </ul>
        </article>
        <article class="archive-card">
          <h3>配置快照（{{ backups.length }} 份）</h3>
          <div class="import-row">
            <input
              ref="importInputRef"
              type="file"
              accept=".json,application/json"
              style="display: none;"
              @change="handleImportFile"
            >
            <button class="secondary-btn" type="button" :disabled="importing || busy" @click="importInputRef?.click()">
              {{ importing || busy ? '导入中…' : '导入迁移清单（manifest.json）' }}
            </button>
          </div>
          <p class="muted-text">本项目快照请在导出区选择「恢复配置」。迁移影像文件需另行准备。</p>
          <ul class="backup-list">
            <li v-for="backup in backups.slice(0, 5)" :key="backup.id">
              <span>#{{ backup.id }} · {{ backup.scope }}</span>
              <span>{{ formatTime(backup.create_time) }}</span>
            </li>
            <li v-if="!backups.length" class="muted-text">暂无快照</li>
          </ul>
        </article>
        <article class="archive-card">
          <h3>最近活动</h3>
          <ul class="activity-list">
            <li v-for="activity in activities.slice(0, 8)" :key="activity.id || activity.created_at">
              <span>{{ formatActivityAction(activity.action_code) }}</span>
              <span class="muted-text">{{ formatTime(activity.created_at) }}</span>
            </li>
            <li v-if="!activities.length" class="muted-text">暂无活动</li>
          </ul>
        </article>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue';
import { formatDateTime } from '../../utils/formatDate.js';
import { formatActivityAction } from '../../projectWorkspace/projectWorkspaceViewModel.js';

// 数据由父级 slices 传入（assets/backups/activity 与其他面板同源），
// 本面板不再自请求同一项目状态（gui-audit 结构 H2 / AGENTS §7）
const props = defineProps({
  projectId: { type: Number, required: true },
  assets: { type: Array, default: () => [] },
  backups: { type: Array, default: () => [] },
  activities: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  busy: { type: Boolean, default: false },
});
const emit = defineEmits(['import-snapshot']);

const importing = ref(false);
const importInputRef = ref(null);

const ASSET_TYPE_LABELS = {
  mine_boundary: '矿山边界',
  basemap: '底图',
  imagery: '影像',
  index_source: '指数来源表',
  inference_result: '推理成果',
  vector_revision: '矢量修订',
  report: '报告',
  export: '导出',
  backup_snapshot: '配置快照',
};

const assetTypeRows = computed(() => {
  const counts = {};
  for (const asset of props.assets) {
    const type = asset.asset_type || asset.type || 'other';
    counts[type] = (counts[type] || 0) + 1;
  }
  return Object.entries(counts)
    .map(([type, count]) => ({ type, count, label: ASSET_TYPE_LABELS[type] || type }));
});

const assetCount = computed(() => props.assets.length);

const formatTime = (value) => {
  if (!value) return '时间未知';
  const date = new Date(value);
  return formatDateTime(date);
};

const handleImportFile = async (event) => {
  const file = event?.target?.files?.[0];
  if (!file) return;
  // 覆盖性操作必须在开始时锁定目标项目；读取期间切换项目后继续提交会写错对象
  const targetProjectId = props.projectId;
  importing.value = true;
  try {
    const text = await file.text();
    if (props.projectId !== targetProjectId) {
      window.alert('项目已切换，本次快照导入已取消');
      return;
    }
    let manifest;
    try {
      manifest = JSON.parse(text);
    } catch (_) {
      window.alert('文件不是合法的 JSON（应为导出的 manifest.json）');
      return;
    }
    emit('import-snapshot', { projectId: targetProjectId, manifest });
  } finally {
    importing.value = false;
    if (event?.target) event.target.value = '';
  }
};

</script>

<style scoped>
.archive-panel {
  background: var(--jx-surface);
  border: 1px solid var(--jx-border);
  border-radius: 10px;
  padding: 16px 18px;
}

.panel-title-row { display: flex; align-items: baseline; gap: 12px; margin-bottom: 12px; }
.panel-title-row h2 { margin: 0; font-size: 17px; color: var(--jx-text); }
.muted-text { color: var(--jx-text-muted); font-size: 12px; }

.error-strip { margin-bottom: 8px; }

.archive-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
}

.archive-card {
  background: var(--jx-surface-muted);
  border: 1px solid var(--jx-border);
  border-radius: 8px;
  padding: 12px;
}

.archive-card h3 { margin: 0 0 8px; font-size: 14px; color: var(--jx-text); }

.asset-type-list, .backup-list, .activity-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}

.asset-type-list li, .backup-list li, .activity-list li {
  display: flex;
  justify-content: space-between;
  gap: 8px;
}

.import-row { margin-bottom: 8px; }

.secondary-btn {
  background: var(--jx-surface);
  border: 1px solid #2f6f61;
  color: var(--jx-primary);
  border-radius: 6px;
  padding: 6px 14px;
  cursor: pointer;
  font-size: 13px;
}
.secondary-btn:hover { background: rgba(47, 111, 97, 0.08); }
.secondary-btn:disabled { opacity: 0.5; cursor: not-allowed; }

.error-text { color: var(--jx-danger); font-size: 13px; }
.empty-block { color: var(--jx-text-muted); font-size: 13px; padding: 16px 0; text-align: center; }
</style>
