<template>
  <header class="header">
    <h1 class="title">矿山地图</h1>
    <select
      aria-label="切换地图项目"
      :value="projectId"
      :disabled="disabled || !projects.length"
      title="切换项目，地图未就绪时返回工作台"
      @change="switchProject"
    >
      <option v-if="!projects.some(item => Number(item.id) === projectId)" :value="projectId">
        项目 {{ projectId }}
      </option>
      <option v-for="item in projects" :key="item.id" :value="item.id">
        {{ item.name }} · {{ item.id }}
      </option>
    </select>
    <button v-if="secondaryActionLabel" type="button" class="secondary-btn" @click="$emit('secondary-action')">
      {{ secondaryActionLabel }}
    </button>
  </header>
</template>

<script setup>
const props = defineProps({
  projects: { type: Array, required: true },
  projectId: { type: Number, required: true },
  disabled: Boolean,
  secondaryActionLabel: String,
});

const emit = defineEmits(['secondary-action', 'switch-project']);

function switchProject(event) {
  const next = Number(event.target.value);
  // 旧地图仍可见时保留原项目名，等服务端确认能力后再切换。
  event.target.value = String(props.projectId);
  emit('switch-project', next);
}
</script>

<style scoped>
.header {
  display: flex;
  align-items: center;
  gap: 16px;
  min-height: 52px;
  padding: 8px 16px;
}
.title { font-size: 18px; font-weight: 600; }
select {
  font: inherit;
  font-size: 14px;
  padding: 7px 10px;
  min-width: 0;
  width: min(36vw, 460px);
  border: 1px solid var(--jx-border);
}
.secondary-btn {
  margin-left: auto;
  padding: 8px 12px;
  border: 1px solid var(--jx-border);
  cursor: pointer;
}
</style>
