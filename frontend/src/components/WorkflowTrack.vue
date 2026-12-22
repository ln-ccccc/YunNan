<template>
  <nav class="workflow-track" aria-label="分析流程">
    <button
      v-for="(step, index) in steps"
      :key="step.target"
      type="button"
      class="workflow-step"
      :class="{ 'is-active': activeTarget === step.target }"
      :aria-current="activeTarget === step.target ? 'step' : undefined"
      @click="scrollToStep(step.target)"
    >
      <span class="workflow-step-num">{{ String(index + 1).padStart(2, '0') }}</span>
      <span class="workflow-step-label">{{ step.label }}</span>
    </button>
    <span role="status">{{ message }}</span>
  </nav>
</template>

<script>
// 解译工作流分步条：对齐江西 analysis-workflow 的「01 数据源 → 02 参数 → 03 执行 → 04 结果」结构。
export default {
  name: "WorkflowTrack",
  props: {
    files: Number,
    running: Boolean,
    results: Number,
    requiresYear: Boolean,
    year: String,
    steps: {
      type: Array,
      required: true,
    },
  },
  computed: {
    activeTarget() {
      if (this.running) return "wf-run";
      if (!this.files) return "wf-data";
      return this.requiresYear && !/^\d{4}$/.test(this.year.trim()) ? "wf-params" : "wf-run";
    },
    message() {
      if (this.running) return "正在处理，请勿重复提交";
      if (!this.files) return this.results ? '历史记录 · 已加载 ' + this.results + ' 组' : "等待选择影像";
      if (this.activeTarget === "wf-params") return "请填写四位年份";
      return '已选 ' + this.files + ' 个文件，核对参数后执行';
    },
  },
  methods: {
    scrollToStep(target) {
      const el = document.getElementById(target);
      if (!el) return;
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      el.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
      el.querySelector("input, button")?.focus({ preventScroll: true });
    },
  },
};
</script>

<style scoped>
.workflow-track {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  color: var(--text-secondary);
  font-size: 13px;
  gap: 8px;
  margin: 12px 0;
}

.workflow-step {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 14px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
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
