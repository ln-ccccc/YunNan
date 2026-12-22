<template>
  <section class="project-form-panel">
    <div class="panel-title-row">
      <h2>{{ editing ? '编辑项目' : '新建项目基本信息' }}</h2>
      <button class="ghost-btn" type="button" :disabled="busy" @click="$emit('cancel')">关闭</button>
    </div>

    <form class="project-form" @submit.prevent="submit">
      <label>
        项目名称
        <input
          v-model.trim="draft.name"
          required
          placeholder="项目名称"
          @invalid.prevent="nameError = '请填写项目名称'"
          @input="nameError = ''"
        />
        <span v-if="nameError" class="field-error" role="alert">{{ nameError }}</span>
      </label>
      <label>
        区域
        <input v-model.trim="draft.region" placeholder="区域" />
      </label>
      <label>
        负责人
        <input v-model.trim="draft.manager" placeholder="负责人" />
      </label>
      <label>
        项目状态
        <select v-model="draft.status">
          <option v-for="status in lifecycleStatuses" :key="status" :value="status">
            {{ formatLifecycleStatus(status) }}
          </option>
        </select>
      </label>
      <label>
        开始年份
        <input v-model.number="draft.monitor_start_year" type="number" min="1900" max="9999" placeholder="开始年份" @input="yearError = ''" />
      </label>
      <label>
        结束年份
        <input
          v-model.number="draft.monitor_end_year"
          type="number"
          min="1900"
          max="9999"
          placeholder="结束年份"
          @input="yearError = ''"
          :aria-invalid="Boolean(yearError)"
          :aria-describedby="yearError ? 'project-year-error' : undefined"
        />
        <span v-if="yearError" id="project-year-error" class="field-error" role="alert">{{ yearError }}</span>
      </label>
      <label class="full-width">
        备注
        <textarea v-model.trim="draft.remark" placeholder="备注"></textarea>
      </label>
      <div class="form-actions full-width">
        <button class="primary-btn" type="submit" :disabled="busy">
          {{ busy ? '保存中…' : '保存项目' }}
        </button>
        <button class="secondary-btn" type="button" :disabled="busy" @click="$emit('cancel')">取消</button>
      </div>
    </form>
    <p v-if="error" class="error-text">{{ error }}</p>
  </section>
</template>

<script setup>
import { reactive, ref, watch } from 'vue';

const props = defineProps({
  model: {
    type: Object,
    default: () => ({}),
  },
  editing: {
    type: [Boolean, Number, String],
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

const emit = defineEmits(['submit', 'cancel']);
const lifecycleStatuses = ['draft', 'active', 'completed', 'archived'];
const draft = reactive(createEmptyModel());
// 原生 required 的气泡提示在截图/无障碍树里不可见，改为同登录页风格的行内红字
const nameError = ref('');
const yearError = ref('');

watch(
  () => props.model,
  (model) => {
    Object.assign(draft, createEmptyModel(), model || {});
    yearError.value = '';
    if (!lifecycleStatuses.includes(draft.status)) draft.status = 'draft';
  },
  { deep: true, immediate: true },
);

function createEmptyModel() {
  return {
    name: '',
    region: '',
    manager: '',
    remark: '',
    status: 'draft',
    monitor_start_year: '',
    monitor_end_year: '',
  };
}

function submit() {
  const start = normalizeYear(draft.monitor_start_year);
  const end = normalizeYear(draft.monitor_end_year);
  const yearsChanged = !props.editing || start !== normalizeYear(props.model.monitor_start_year)
    || end !== normalizeYear(props.model.monitor_end_year);
  if (yearsChanged && start !== null && end !== null && start > end) {
    yearError.value = '开始年份不能晚于结束年份';
    return;
  }
  yearError.value = '';
  emit('submit', {
    name: String(draft.name || '').trim(),
    region: String(draft.region || '').trim(),
    manager: String(draft.manager || '').trim(),
    remark: String(draft.remark || '').trim(),
    status: draft.status,
    monitor_start_year: start,
    monitor_end_year: end,
  });
}

function normalizeYear(value) {
  const year = Number(value);
  return Number.isInteger(year) && year > 0 ? year : null;
}

function formatLifecycleStatus(status) {
  return {
    draft: '草稿',
    active: '进行中',
    completed: '已完成',
    archived: '已归档',
  }[status] || status || '--';
}
</script>

<style scoped>
.project-form-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.panel-title-row,
.form-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.panel-title-row {
  justify-content: space-between;
}

.panel-title-row h2 {
  margin: 0;
}

.project-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

label {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.full-width {
  grid-column: 1 / -1;
}

input,
select,
textarea,
button {
  font: inherit;
}

input,
select,
textarea {
  box-sizing: border-box;
  width: 100%;
  border: 1px solid var(--jx-border);
  border-radius: 10px;
  padding: 9px 11px;
}

textarea {
  min-height: 90px;
  resize: vertical;
}

button {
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

.ghost-btn {
  border: none;
  background: transparent;
  color: var(--jx-primary);
}

.error-text {
  margin: 0;
  color: var(--jx-danger);
}

.field-error {
  display: block;
  margin-top: 4px;
  color: var(--jx-danger);
  font-size: 12px;
}

@media (max-width: 720px) {
  .project-form {
    grid-template-columns: 1fr;
  }
}
</style>
