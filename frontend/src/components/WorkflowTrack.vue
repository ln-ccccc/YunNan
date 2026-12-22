<template>
  <nav class="workflow-track" aria-label="分析流程">
    <button
      v-for="(step, index) in steps"
      :key="step.target"
      type="button"
      class="workflow-step"
      :class="{ 'is-active': activeTarget === step.target }"
      @click="scrollToStep(step.target)"
    >
      <span class="workflow-step-num">{{ String(index + 1).padStart(2, '0') }}</span>
      <span class="workflow-step-label">{{ step.label }}</span>
    </button>
  </nav>
</template>

<script>
// 解译工作流分步条：对齐江西 analysis-workflow 的「01 数据源 → 02 参数 → 03 执行 → 04 结果」结构。
// 纯锚点导航，不承载业务状态；页面各阶段用 id 标注。
export default {
  name: "WorkflowTrack",
  props: {
    steps: {
      type: Array,
      required: true,
    },
  },
  data() {
    return {
      activeTarget: this.steps.length ? this.steps[0].target : "",
    };
  },
  methods: {
    scrollToStep(target) {
      const el = document.getElementById(target);
      if (!el) return;
      this.activeTarget = target;
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    },
  },
};
</script>

<style scoped>
.workflow-track {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 4px 0 12px;
}

.workflow-step {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 14px;
  border: 1px solid var(--border-color);
  border-radius: 999px;
  background: var(--bg-tertiary);
  color: var(--text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: all var(--transition-fast);
}

.workflow-step:hover {
  border-color: var(--border-dark);
  color: var(--text-primary);
}

.workflow-step.is-active {
  background: var(--primary-hover);
  border-color: var(--border-dark);
  color: var(--text-primary);
  font-weight: 600;
}

.workflow-step-num {
  font-variant-numeric: tabular-nums;
  font-weight: 700;
  color: var(--primary-color);
}
</style>
