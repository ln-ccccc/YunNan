<template>
  <section class="export-snapshot-panel">
    <div class="panel-title-row">
      <div>
        <h2>导出与项目配置快照</h2>
        <p class="muted-text">导出和配置快照由服务端写入当前项目的受控目录。</p>
      </div>
      <div class="action-row">
        <button
          v-for="format in exportFormats"
          :key="format"
          class="secondary-btn"
          type="button"
          :disabled="loading || busy || !capabilities?.can_export"
          @click="$emit('create-export', format)"
        >
          导出 {{ format.toUpperCase() }}
        </button>
        <button class="primary-btn" type="button" :disabled="loading || busy" @click="$emit('create-snapshot')">
          生成项目配置快照
        </button>
      </div>
    </div>

    <p v-if="error" class="error-text">{{ error }}</p>

    <!-- 下载在项目操作进行中会被工作台直接忽略（不排队的保护），按钮同步置灰，避免点了没反应（2026-12-01 验收） -->
    <section class="sub-panel">
      <div class="section-title-row">
        <h3>导出记录</h3>
        <span>{{ exports.length }} 条</span>
      </div>
      <div class="table-list">
        <article v-for="item in exports" :key="item.id" class="table-row">
          <strong>{{ String(item.format || '').toUpperCase() || '导出成果' }}</strong>
          <span>{{ formatRecordStatus(item.status) }}</span>
          <span>{{ item.download_name || item.artifact_name || '制品处理中' }}</span>
          <small>{{ formatTimestamp(item.create_time) }}</small>
          <button
            v-if="item.status === 'completed'"
            class="link-btn"
            type="button"
            :disabled="busy"
            @click="$emit('download-export', item)"
          >下载</button>
        </article>
        <p v-if="!exports.length" class="empty-block">暂无导出记录</p>
      </div>
    </section>

    <section class="sub-panel">
      <div class="section-title-row">
        <h3>项目配置快照</h3>
        <span>{{ snapshots.length }} 条</span>
      </div>
      <div class="table-list">
        <article v-for="item in snapshots" :key="item.id" class="table-row snapshot-row">
          <strong>{{ item.snapshot_name || '项目配置快照' }}</strong>
          <span>{{ formatRecordStatus(item.status) }}</span>
          <small>{{ formatTimestamp(item.create_time) }}</small>
          <span class="row-actions">
            <button
              class="link-btn"
              type="button"
              :disabled="busy"
              @click="$emit('download-snapshot', item)"
            >下载清单</button>
            <button
              class="link-btn"
              type="button"
              :disabled="loading || busy || !item.restorable"
              @click="$emit('restore-snapshot', item.id)"
            >恢复配置</button>
          </span>
          <!-- 这份快照里有什么：指数数据带没带，在这里就看得见（2026-12-02） -->
          <p class="snapshot-content">{{ formatSnapshotContent(item.content) }}</p>
        </article>
        <p v-if="!snapshots.length" class="empty-block">暂无项目配置快照</p>
      </div>
    </section>
  </section>
</template>

<script setup>
import { formatDateTime } from '../../utils/formatDate.js';
import { snapshotContentText } from '../../projectWorkspace/snapshotContent.js';
defineProps({
  exports: {
    type: Array,
    default: () => [],
  },
  snapshots: {
    type: Array,
    default: () => [],
  },
  capabilities: {
    type: Object,
    default: () => ({}),
  },
  loading: {
    type: Boolean,
    default: false,
  },
  busy: {
    type: Boolean,
    default: false,
  },
  error: {
    type: String,
    default: '',
  },
});

defineEmits(['create-export', 'create-snapshot', 'restore-snapshot', 'download-export', 'download-snapshot']);

const formatSnapshotContent = snapshotContentText;

const exportFormats = ['geojson', 'csv', 'shp', 'xlsx', 'dxf'];

function formatRecordStatus(status) {
  return {
    pending: '等待处理',
    processing: '处理中',
    completed: '已完成',
    failed: '失败',
  }[status] || status || '--';
}

function formatTimestamp(value) {
  if (!value) return '时间未记录';
  const timestamp = new Date(value);
  return formatDateTime(timestamp);
}
</script>

<style scoped>
.export-snapshot-panel,
.sub-panel,
.table-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.panel-title-row,
.section-title-row,
.action-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.panel-title-row,
.section-title-row {
  justify-content: space-between;
}

.action-row {
  flex-wrap: wrap;
}

.panel-title-row h2,
.panel-title-row p,
.section-title-row h3,
.error-text,
.row-actions { display: flex; align-items: center; gap: 10px; }

.empty-block {
  margin: 0;
}

.sub-panel {
  border-top: 1px solid var(--jx-border);
  padding-top: 12px;
}

.table-row {
  display: grid;
  grid-template-columns: minmax(120px, 1fr) auto minmax(150px, 1fr) minmax(150px, 1fr) auto;
  align-items: center;
  gap: 10px;
  border: 1px solid var(--jx-border);
  border-radius: 12px;
  padding: 11px 12px;
  background: var(--jx-surface);
}

.snapshot-row {
  grid-template-columns: minmax(140px, 1fr) auto minmax(150px, 1fr) auto;
}

.snapshot-content {
  grid-column: 1 / -1;
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
}

button {
  border-radius: 10px;
  padding: 8px 12px;
  font: inherit;
  cursor: pointer;
}

.primary-btn {
  border: none;
  background: var(--jx-primary);
  color: var(--jx-primary-ink);
}

.secondary-btn {
  border: 1px solid var(--jx-border);
  background: var(--jx-selected);
  color: var(--jx-primary);
}

.link-btn {
  border: none;
  background: transparent;
  color: var(--jx-primary);
}

.muted-text,
.empty-block,
small {
  color: var(--jx-text-muted);
}

.error-text {
  color: var(--jx-danger);
}

@media (max-width: 840px) {
  .panel-title-row {
    align-items: flex-start;
    flex-direction: column;
  }

  .table-row,
  .snapshot-row {
    grid-template-columns: 1fr;
  }
}
</style>
