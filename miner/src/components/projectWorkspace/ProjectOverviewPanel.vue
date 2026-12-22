<template>
  <section class="overview-panel">
    <p v-if="error" class="error-text">{{ error }}</p>
    <p v-else-if="loading && !overview" class="empty-block">项目概览加载中…</p>
    <template v-else-if="overview">
      <div class="panel-title-row">
        <div>
          <h2>{{ overview.summary?.name || '未命名项目' }}</h2>
          <p class="muted-text">
            {{ overview.summary?.region || '未填写区域' }}
            · {{ formatYearRange(overview.summary?.monitor_start_year, overview.summary?.monitor_end_year) }}
          </p>
        </div>
        <div class="action-row">
          <button class="secondary-btn" type="button" :disabled="busy" @click="$emit('edit')">编辑项目</button>
          <button class="secondary-btn" type="button" :disabled="loading" @click="$emit('refresh')">刷新详情</button>
          <button
            class="primary-btn"
            type="button"
            :disabled="busy || !overview.capabilities?.can_open_map"
            @click="$emit('open-map')"
          >
            打开矿山地图
          </button>
          <button
            v-if="overview.capabilities?.can_start_inference"
            class="secondary-btn"
            type="button"
            :disabled="busy"
            @click="$emit('start-inference')"
          >
            开始地物分类
          </button>
          <button
            v-if="overview.lifecycle_status !== 'archived'"
            class="ghost-btn"
            type="button"
            :disabled="busy"
            @click="$emit('archive')"
          >归档</button>
          <button v-else class="ghost-btn" type="button" :disabled="busy" @click="$emit('restore')">恢复</button>
          <!-- 活动项目也可直接删除（移入回收站），有进行中任务时后端拒删并给出原因 -->
          <button class="danger-btn" type="button" :disabled="busy" @click="$emit('delete')">删除</button>
        </div>
      </div>

      <section v-if="overview.next_actions?.length" class="detail-section next-actions">
        <h3>下一步</h3>
        <div class="action-row">
          <button
            v-for="action in overview.next_actions"
            :key="`${action.action_code}:${action.target || ''}`"
            class="secondary-btn"
            type="button"
            @click="$emit('run-action', action)"
          >
            {{ formatActionLabel(action.action_code) }}
          </button>
        </div>
      </section>
      <div class="summary-grid">
        <article class="summary-card">
          <span>生命周期</span>
          <strong>{{ formatLifecycleStatus(overview.lifecycle_status) }}</strong>
        </article>
        <article class="summary-card">
          <span>工作流准备度</span>
          <strong>{{ formatReadiness(overview.readiness?.status) }}</strong>
          <progress v-if="overview.readiness?.total && overview.readiness.passed != null" aria-label="工作流检查通过数" :value="overview.readiness.passed" :max="overview.readiness.total" />
        </article>
        <article class="summary-card">
          <span>负责人</span>
          <strong>{{ overview.summary?.manager || '未填写' }}</strong>
        </article>
        <article class="summary-card">
          <span>资产数量</span>
          <strong>{{ overview.counts?.assets ?? '—' }}</strong>
          <small v-if="overview.counts?.failed_assets" class="error-text">失败 {{ overview.counts.failed_assets }} 项</small>
        </article>
      </div>

      <p v-if="overview.summary?.remark" class="muted-text">{{ overview.summary.remark }}</p>

      <section class="detail-section">
        <div class="section-title-row">
          <h3>工作流检查</h3>
          <span>{{ overview.readiness?.passed ?? '—' }} / {{ overview.readiness?.total ?? '—' }}</span>
        </div>
        <ul class="check-list">
          <li v-for="check in overview.readiness?.checks || []" :key="check.code">
            <span>{{ formatCheckLabel(check.code) }}</span>
            <span :class="check.status === 'passed' ? 'success-text' : 'warning-text'">
              {{ check.status === 'passed' ? '已满足' : formatBlocker(check.reason_code) }}
            </span>
          </li>
        </ul>
      </section>

    </template>
    <p v-else class="empty-block">选择项目后查看项目概览。</p>
  </section>
</template>

<script setup>
import { formatActionLabel } from '../../projectWorkspace/projectWorkspaceViewModel.js';
import { formatLifecycleStatus } from '../../utils/projectStatusLabels.js';

defineProps({
  overview: {
    type: Object,
    default: null,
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

defineEmits(['edit', 'refresh', 'archive', 'restore', 'open-map', 'start-inference', 'run-action', 'delete']);


function formatReadiness(status) {
  return {
    blocked: '受阻',
    partial: '部分就绪',
    ready: '已就绪',
  }[status] || status || '--';
}

function formatCheckLabel(code) {
  return {
    PROJECT_PROFILE: '项目建档',
    MINE_BOUNDARY: '矿山边界',
    ACTIVE_BASEMAP: '激活底图',
    INFERENCE_INPUT: '推理影像',
    REVIEWABLE_RESULT: '可审阅成果',
  }[code] || code || '--';
}

function formatBlocker(code) {
  return {
    PROJECT_PROFILE_INCOMPLETE: '项目基本信息不完整',
    NO_MINE_BOUNDARY: '缺少矿山边界',
    NO_ACTIVE_BASEMAP: '缺少激活底图',
    ACTIVE_BASEMAP_TILES_MISSING: '激活底图瓦片缺失，请重新切片激活',
    NO_INFERENCE_INPUT: '缺少推理影像',
    NO_REVIEWABLE_RESULT: '缺少可审阅成果',
  }[code] || code || '待处理';
}

function formatYearRange(startYear, endYear) {
  if (!startYear && !endYear) return '监测期未设置';
  return `${startYear || '--'} - ${endYear || '--'}`;
}
</script>

<style scoped>
.overview-panel,
.detail-section {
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

.panel-title-row h2,
.section-title-row h3,
.detail-section h3,
.muted-text,
.error-text,
.empty-block {
  margin: 0;
}

.action-row {
  flex-wrap: wrap;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.summary-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  border: 1px solid var(--jx-border);
  border-radius: 12px;
  padding: 12px;
  background: var(--jx-surface-muted);
}

.summary-card small,
.muted-text,
.empty-block {
  color: var(--jx-text-muted);
}

.check-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.check-list li {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  border-radius: 10px;
  padding: 10px;
  background: var(--jx-surface);
}

button {
  font: inherit;
  border-radius: 10px;
  padding: 8px 12px;
  cursor: pointer;
}

.secondary-btn {
  border: 1px solid var(--jx-border);
  background: var(--jx-selected);
  color: var(--jx-primary);
}

.ghost-btn {
  border: none;
  background: transparent;
  color: var(--jx-primary);
}

.success-text {
  color: var(--jx-primary);
}

.warning-text,
.error-text {
  color: var(--jx-danger);
}

@media (max-width: 900px) {
  .panel-title-row {
    align-items: flex-start;
    flex-direction: column;
  }

  .summary-grid,
  .check-list {
    grid-template-columns: 1fr;
  }
}
.danger-btn {
  background: rgba(192, 57, 43, 0.1);
  border: 1px solid #c0392b;
  color: var(--jx-danger);
  border-radius: 6px;
  padding: 6px 14px;
  cursor: pointer;
  font-size: 13px;
}
.danger-btn:hover { background: var(--jx-danger); color: var(--jx-primary-ink); }
.next-actions {
  flex-direction: row;
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: var(--jx-selected);
  border-radius: var(--jx-radius);
}
.primary-btn { border: 0; }
.primary-btn:disabled { opacity: .5; }
.summary-card { overflow-wrap: anywhere; }
.summary-card > span { font-size: 13px; color: var(--jx-text-muted); }
.summary-card strong, h3 { font-weight: 600; }
.summary-card progress { width: 100%; height: 6px; }
.check-list li { border-bottom: 1px solid var(--jx-border); border-radius: 0; }
.check-list li span:last-child { text-align: right; }
.check-list .warning-text { color: var(--jx-warning); }
.next-actions h3, .section-title-row h3 { font-size: 16px; }
.panel-title-row h2 { overflow-wrap: anywhere; }
</style>
