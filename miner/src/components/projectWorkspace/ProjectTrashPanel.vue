<template>
  <div v-if="open" class="trash-overlay" @click.self="$emit('update:open', false)">
    <section class="trash-panel" role="dialog" aria-modal="true" aria-label="回收站">
      <header class="trash-header">
        <div>
          <h2>回收站</h2>
          <p class="muted-text">已删除的项目在这里保留。恢复后回到删除前的状态；彻底删除不可恢复。</p>
        </div>
        <div class="trash-header-actions">
          <button class="secondary-btn" type="button" :disabled="loading" @click="$emit('refresh')">
            {{ loading ? '刷新中…' : '刷新' }}
          </button>
          <button class="close-btn" type="button" aria-label="关闭回收站" @click="$emit('update:open', false)">×</button>
        </div>
      </header>

      <p v-if="error" class="error-text">{{ error }}</p>
      <p v-else-if="loading && !items.length" class="empty-block">回收站加载中…</p>
      <p v-else-if="!items.length" class="empty-block">回收站是空的。删除后的项目会出现在这里。</p>
      <ul v-else class="trash-list">
        <li v-for="item in items" :key="item.id" class="trash-row">
          <div class="trash-info">
            <strong>{{ item.name || '未命名项目' }}</strong>
            <span>{{ item.region || '未填写区域' }} · 监测期 {{ formatYearRange(item.monitor_start_year, item.monitor_end_year) }}</span>
            <span>
              删除于 {{ formatDeletedAt(item.deleted_at) }}
              <template v-if="item.has_storage_directory === false">· 存储目录已不在回收站，恢复后需重新配置空间资源与影像</template>
            </span>
          </div>
          <div class="trash-actions">
            <button
              class="secondary-btn"
              type="button"
              :disabled="busy"
              @click="$emit('restore', item)"
            >恢复</button>
            <button
              class="danger-btn"
              type="button"
              :disabled="busy"
              @click="$emit('purge', item)"
            >彻底删除</button>
          </div>
        </li>
      </ul>

      <footer class="trash-footer">
        <span class="muted-text">
          共 {{ count }} 个项目<template v-if="count > items.length">（仅列出最近删除的 {{ items.length }} 个）</template>
        </span>
        <button class="secondary-btn" type="button" @click="$emit('update:open', false)">关闭</button>
      </footer>
    </section>
  </div>
</template>

<script setup>
import { onBeforeUnmount, watch } from 'vue';

import { formatDateTime } from '../../utils/formatDate.js';

// 回收站面板只负责展示 DTO 与上抛动作（恢复/彻底删除由工作台确认后调接口）
const props = defineProps({
  open: { type: Boolean, default: false },
  items: { type: Array, default: () => [] },
  count: { type: Number, default: 0 },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  busy: { type: Boolean, default: false },
});
const emit = defineEmits(['update:open', 'refresh', 'restore', 'purge']);

const formatYearRange = (startYear, endYear) => {
  if (!startYear && !endYear) return '未设置';
  return `${startYear || '--'} - ${endYear || '--'}`;
};

const formatDeletedAt = (value) => {
  if (!value) return '未知时间';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : formatDateTime(date);
};

// Esc 关闭（弹层本身不聚焦，监听窗口按键；仅在打开期间挂监听）
const handleKeydown = (event) => {
  if (event.key === 'Escape') emit('update:open', false);
};
watch(() => props.open, (open) => {
  if (open) window.addEventListener('keydown', handleKeydown);
  else window.removeEventListener('keydown', handleKeydown);
}, { immediate: true });
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown));
</script>

<style scoped>
.trash-overlay {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  background: rgba(18, 42, 44, 0.42);
}

.trash-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: min(760px, 100%);
  max-height: calc(100dvh - 32px);
  overflow-y: auto;
  box-sizing: border-box;
  padding: 20px;
  border: 1px solid var(--jx-border);
  border-radius: 16px;
  background: var(--jx-bg-elevated);
  color: var(--jx-text);
  box-shadow: 0 24px 80px rgba(15, 40, 43, 0.24);
}

.trash-header,
.trash-header-actions,
.trash-footer,
.trash-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.trash-header,
.trash-footer {
  justify-content: space-between;
}

.trash-header h2,
.trash-header p,
.trash-footer span {
  margin: 0;
}

.trash-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.trash-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px;
  border: 1px solid var(--jx-border);
  border-radius: 12px;
  background: var(--jx-surface);
}

.trash-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.trash-info span,
.muted-text,
.empty-block {
  color: var(--jx-text-muted);
  font-size: 13px;
}

.muted-text,
.empty-block,
.error-text {
  margin: 0;
}

.error-text {
  color: var(--jx-danger);
}

button {
  font: inherit;
  border-radius: 10px;
  padding: 8px 12px;
  cursor: pointer;
}

button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.secondary-btn {
  border: 1px solid var(--jx-border);
  background: var(--jx-selected);
  color: var(--jx-primary);
}

.danger-btn {
  border: 1px solid #c0392b;
  background: rgba(192, 57, 43, 0.1);
  color: var(--jx-danger);
}

.danger-btn:not(:disabled):hover {
  background: var(--jx-danger);
  color: var(--jx-primary-ink);
}

.close-btn {
  border: none;
  background: none;
  color: var(--jx-text-muted);
  font-size: 22px;
  line-height: 1;
  padding: 4px 8px;
}

@media (max-width: 720px) {
  .trash-row {
    flex-direction: column;
    align-items: stretch;
  }

  .trash-actions {
    justify-content: flex-end;
  }
}
</style>
