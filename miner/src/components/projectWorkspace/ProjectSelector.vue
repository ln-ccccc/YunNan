<template>
  <section class="project-selector">
    <div class="filter-grid" aria-label="项目筛选">
      <label>
        项目名称
        <input :value="filters?.name || ''" type="search" placeholder="搜索项目" @input="updateFilter('name', $event.target.value)" />
      </label>
      <label>
        区域
        <input :value="filters?.region || ''" placeholder="按区域查找" @input="updateFilter('region', $event.target.value)" />
      </label>
      <label>
        监测年份
        <input :value="filters?.monitorYear || ''" inputmode="numeric" placeholder="四位年份" @input="updateFilter('monitorYear', $event.target.value)" />
      </label>
      <label>
        项目状态
        <select :value="filters?.status || ''" @change="updateFilter('status', $event.target.value)">
          <option value="">全部状态</option>
          <option v-for="status in lifecycleStatuses" :key="status" :value="status">
            {{ formatLifecycleStatus(status) }}
          </option>
        </select>
      </label>
    </div>

    <div class="action-row">
      <button class="secondary-btn" type="button" @click="$emit('reset')">重置筛选</button>
      <button class="secondary-btn" type="button" :disabled="loading" @click="$emit('refresh')">
        {{ loading ? '加载中…' : '刷新列表' }}
      </button>
      <template v-if="checkedIds.length">
        <button class="secondary-btn" type="button" @click="$emit('batch-archive', checkedIds)">
          批量归档（{{ checkedIds.length }}）
        </button>
        <button class="danger-btn" type="button" @click="$emit('batch-delete', checkedIds)">
          批量删除（{{ checkedIds.length }}）
        </button>
      </template>
    </div>

    <div class="panel-title-row">
      <h2>项目列表</h2>
      <span class="list-count">{{ loading ? '加载中…' : `${visibleItems.length} 个项目` }}</span>
      <button class="ghost-btn trash-btn" type="button" @click="$emit('open-trash')">回收站</button>
    </div>
    <p v-if="error" class="error-text">{{ error }}</p>

    <div class="project-card-list">
      <p v-if="loading && !visibleItems.length" class="empty-block">项目列表加载中…</p>
      <template v-else>
        <div
          v-for="item in visibleItems"
          :key="item.id"
          class="project-card-row"
        >
          <input
            class="project-check"
            type="checkbox"
            :checked="checkedIds.includes(item.id)"
            :aria-label="`选择项目 ${item.name}`"
            @change="toggleChecked(item.id)"
          />
          <button
            class="project-card"
            :class="{ active: isSelected(item.id) }"
            :aria-pressed="isSelected(item.id)"
            type="button"
            @click="$emit('select', item.id)"
          >
          <span class="project-card-top">
            <strong>{{ item.name || '未命名项目' }}</strong>
            <span class="status-pill">{{ formatLifecycleStatus(item.lifecycle_status) }}</span>
          </span>
          <span class="project-period">{{ item.region || '未填写区域' }} · {{ formatYearRange(item.monitor_start_year, item.monitor_end_year) }}</span>
          <span>矿山 {{ item.mine_count ?? '—' }} 座，数据 {{ item.dataset_count ?? '—' }} 份，图斑 {{ item.feature_count ?? '—' }} 个</span>
          <span class="project-card-inference">
            解译进度：{{ formatInference(item.latest_inference) }}
          </span>
        </button>
        </div>
        <p v-if="!visibleItems.length" class="empty-block">暂无匹配项目</p>
      </template>
    </div>
  </section>
</template>

<script setup>
import { computed } from 'vue';

import { filterProjects } from '../../projectWorkspace/projectWorkspaceHelpers.js';
import { formatDate } from '../../utils/formatDate.js';
import { formatJobStatus, formatLifecycleStatus } from '../../utils/projectStatusLabels.js';

const formatInference = (latest) => {
  if (!latest || !latest.status) return '暂无解译';
  const text = formatJobStatus(latest.status, '解译中');
  if (!latest.create_time) return text;
  const date = new Date(latest.create_time);
  const time = Number.isNaN(date.getTime())
    ? String(latest.create_time)
    : formatDate(date);
  return `${text}（${time}）`;
};

const checkedIds = defineModel('checkedIds', { type: Array, default: () => [] });

const toggleChecked = (projectId) => {
  const current = new Set(checkedIds.value);
  if (current.has(projectId)) current.delete(projectId);
  else current.add(projectId);
  checkedIds.value = Array.from(current);
};

const props = defineProps({
  items: {
    type: Array,
    default: () => [],
  },
  selectedId: {
    type: [Number, String],
    default: null,
  },
  filters: {
    type: Object,
    default: () => ({}),
  },
  loading: {
    type: Boolean,
    default: false,
  },
  error: {
    type: String,
    default: '',
  },
});

const emit = defineEmits(['select', 'update:filters', 'reset', 'refresh', 'create', 'toggle-check', 'batch-archive', 'batch-delete', 'open-trash']);

const lifecycleStatuses = ['draft', 'active', 'completed', 'archived'];
const visibleItems = computed(() => filterProjects(props.items, props.filters));

function updateFilter(key, value) {
  emit('update:filters', { ...props.filters, [key]: value });
}

function isSelected(projectId) {
  return String(projectId) === String(props.selectedId);
}


function formatYearRange(startYear, endYear) {
  if (!startYear && !endYear) return '未设置';
  return `${startYear || '--'} - ${endYear || '--'}`;
}
</script>

<style scoped>
.project-selector,
.project-card-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.filter-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

label,
.project-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

input,
select,
button {
  font: inherit;
}

input,
select {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--jx-border);
  border-radius: 10px;
  padding: 9px 11px;
}

.action-row,
.panel-title-row,
.project-card-top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.action-row {
  flex-wrap: wrap;
}

.panel-title-row,
.project-card-top {
  justify-content: space-between;
}

.panel-title-row h2,
.panel-title-row span {
  margin: 0;
}

.list-count {
  margin-right: auto;
  font-size: 13px;
  color: var(--jx-text-muted);
}

.project-card {
  border: 1px solid var(--jx-border);
  border-radius: 12px;
  padding: 12px;
  background: var(--jx-surface);
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.project-card.active {
  border-color: #2f7a68;
  background: var(--jx-selected);
}

.status-pill {
  white-space: nowrap;
  border-radius: 999px;
  padding: 3px 8px;
  background: var(--jx-selected);
  color: var(--jx-primary);
  font-size: 12px;
}

.primary-btn,
.secondary-btn {
  border-radius: 10px;
  padding: 8px 12px;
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

.error-text {
  margin: 0;
  color: var(--jx-danger);
}

.empty-block {
  margin: 0;
  color: var(--jx-text-muted);
}

@media (max-width: 720px) {
  .filter-grid {
    grid-template-columns: 1fr;
  }
}
.project-card-row { display: flex; align-items: flex-start; gap: 8px; }
.project-check { margin-top: 10px; width: 15px; height: 15px; cursor: pointer; flex-shrink: 0; }
.project-card { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: 13px; }
.project-card strong { font-size: 14px; font-weight: 600; }
.danger-btn {
  background: rgba(192, 57, 43, 0.1);
  border: 1px solid #c0392b;
  color: var(--jx-danger);
  border-radius: 6px;
  padding: 6px 12px;
  cursor: pointer;
  font-size: 13px;
}
.danger-btn:hover { background: var(--jx-danger); color: var(--jx-primary-ink); }
.ghost-btn { border: none; background: transparent; color: var(--jx-primary); cursor: pointer; border-radius: 10px; padding: 8px 12px; }
.ghost-btn:hover { background: var(--jx-selected); }
.project-card-inference {
  font-size: 12px;
  color: var(--jx-text-muted);
}
@media (min-width: 1101px) and (min-height: 650px) {
  .project-selector { min-height: 0; overflow-y: auto; padding: 2px 4px; }
  .project-card-list { min-height: 140px; overflow-y: auto; padding: 4px; gap: 8px; }
}
.filter-grid label { font-size: 13px; color: var(--jx-text-muted); }
.filter-grid :is(input, select) { font-size: 14px; padding: 8px 10px; }
.project-period { color: var(--jx-text-muted); font-variant-numeric: tabular-nums; }
.project-card-top { align-items: flex-start; }
.project-card-row { flex-shrink: 0; }
.panel-title-row h2 { font-size: 17px; font-weight: 600; }
</style>
