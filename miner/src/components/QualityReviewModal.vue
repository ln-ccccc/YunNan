<template>
  <transition name="fade">
    <div v-if="visible" class="modal-overlay" @click.self="$emit('close')">
      <div class="modal-content glass-panel" role="dialog" aria-modal="true" aria-labelledby="review-title" @keydown.esc="$emit('close')">
        <div class="modal-header">
          <h3 id="review-title">智能复核 · 矿山 {{ resultLabel }}</h3>
          <button class="close-btn" aria-label="关闭复核" autofocus type="button" @click="$emit('close')">×</button>
        </div>

        <div class="modal-body">
          <p class="review-note">
            标出面积小于阈值的图斑，供人工复核。筛查结果不代表识别精度。
          </p>

          <div class="threshold-row">
            <label for="review-threshold">细碎阈值（m²）</label>
            <input
              id="review-threshold"
              v-model.number="threshold"
              class="form-input threshold-input"
              type="number"
              min="1"
              :max="MAX_SMALL_AREA_THRESHOLD_M2"
              step="50"
              @keyup.enter="loadReview"
            >
            <span class="threshold-hint">≈ {{ formatMu(threshold) }}</span>
            <button class="btn-refresh" type="button" :disabled="loading" @click="loadReview">重新筛查</button>
          </div>
          <div class="threshold-presets">
            <span class="preset-label">快捷档：</span>
            <button
              v-for="preset in THRESHOLD_PRESETS_M2"
              :key="preset"
              type="button"
              class="preset-btn"
              :class="{ active: Number(threshold) === preset }"
              :aria-pressed="Number(threshold) === preset"
              :disabled="loading"
              @click="applyThreshold(preset)"
            >{{ formatArea(preset) }} m²（{{ formatMu(preset) }}）</button>
          </div>
          <p class="review-note threshold-note">
            阈值按项目保存。矿区较大或影像分辨率较低时，可适当调高。
          </p>

          <p v-if="loading" class="empty-block">质检分析中…</p>
          <p v-else-if="error" class="error-msg">{{ error }}</p>
          <template v-else-if="report">
            <div class="stat-grid">
              <div class="stat-cell">
                <span class="review-value">{{ report.feature_count }}</span>
                <span class="review-label">图斑总数</span>
              </div>
              <div class="stat-cell">
                <span class="review-value">{{ report.class_kind_count }}</span>
                <span class="review-label">地类数</span>
              </div>
              <div class="stat-cell">
                <span class="review-value">{{ formatArea(report.total_area_m2) }}</span>
                <span class="review-label">合计面积（m²）</span>
              </div>
              <div class="stat-cell" :class="{ warn: report.small_feature_count > 0 }">
                <span class="review-value">{{ report.small_feature_count }}</span>
                <span class="review-label">细碎图斑（{{ report.small_feature_ratio_percent }}%）</span>
              </div>
            </div>

            <h4 class="section-title">地类构成</h4>
            <table v-if="report.class_stats.length" class="review-table">
              <thead>
                <tr><th>类别</th><th>图斑数</th><th>面积（m²）</th><th>面积占比</th></tr>
              </thead>
              <tbody>
                <tr v-for="row in report.class_stats" :key="String(row.class_code)">
                  <td>{{ formatClass(row) }}</td>
                  <td>{{ row.count }}</td>
                  <td>{{ formatArea(row.area_m2) }}</td>
                  <td>{{ row.area_percent === null ? '--' : `${row.area_percent}%` }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="empty-block">该成果暂无矢量数据（{{ vectorStatusLabel }}）。</p>

            <template v-if="report.class_stats.length">
              <h4 class="section-title">
                疑似细碎图斑
                <span v-if="report.suspects_truncated" class="truncated-hint">（仅显示前 {{ report.suspects.length }} 条）</span>
              </h4>
              <table v-if="report.suspects.length" class="review-table">
                <thead>
                  <tr><th>#</th><th>类别</th><th>面积（m²）</th><th>质心坐标</th><th v-if="locatable">定位</th></tr>
                </thead>
                <tbody>
                  <tr v-for="row in report.suspects" :key="row.feature_index">
                    <td>{{ row.feature_index }}</td>
                    <td>{{ formatClass(row) }}</td>
                    <td>{{ formatArea(row.area_m2) }}</td>
                    <td class="mono">{{ formatCentroid(row.centroid) }}</td>
                    <td v-if="locatable">
                      <a v-if="row.feature_id" class="locate-link" :href="locateUrl(row)">在编辑器中定位</a>
                      <span v-else class="locate-link" title="这条图斑没有稳定编号，只能在编辑器里手动查找">无编号</span>
                    </td>
                  </tr>
                </tbody>
              </table>
              <p v-else class="empty-block">当前阈值下未发现细碎图斑。</p>

              <p v-if="editable" class="review-note">
                点「在编辑器中定位」直接跳到该图斑；或「去编辑器修订」后在编辑器里用「上一处 / 下一处」逐个处理。
                修改地类或删除细碎图斑后保存新版本，线索会按新版本重新筛查。
              </p>
            </template>
          </template>
        </div>

        <div class="modal-footer">
          <button class="btn-cancel" type="button" @click="$emit('close')">关闭</button>
          <a v-if="editable && editorUrl" class="btn-submit" :href="reviewEditorUrl || editorUrl">去编辑器修订</a>
        </div>
      </div>
    </div>
  </transition>
</template>

<script setup>
import axios from 'axios';
import { computed, ref, watch } from 'vue';
import { formatLandClass } from '../utils/landClassLabels.js';
import { withReviewParams } from '../utils/qualityReviewEditorUrl.js';
import {
  MAX_SMALL_AREA_THRESHOLD_M2,
  THRESHOLD_PRESETS_M2,
  formatMu,
  isValidThreshold,
  readRememberedThreshold,
  rememberThreshold,
} from '../utils/qualityReviewThreshold.js';

const props = defineProps({
  visible: { type: Boolean, default: false },
  projectId: { type: [Number, String], default: null },
  resultId: { type: [Number, String], default: null },
  resultLabel: { type: String, default: '' },
  vectorStatusLabel: { type: String, default: '' },
  editable: { type: Boolean, default: false },
  editorUrl: { type: String, default: '' },
});

const emit = defineEmits(['close']);

const MINER_API_BASE_URL = import.meta.env.VITE_MINER_API_BASE_URL || '';

const loading = ref(false);
const error = ref('');
const report = ref(null);
const threshold = ref(100);

// 线索能带进编辑器定位的前提：按当前已保存版本算的（vector_source=current）、带修订号，且成果可编辑。
// 回退 auto 的线索没有版本约束力，只提供普通的编辑器入口
const locatable = computed(() => Boolean(
  props.editable && props.editorUrl && report.value?.vector_source === 'current'
  && Number.isSafeInteger(report.value?.revision_no),
));
const reviewEditorUrl = computed(() => (locatable.value
  ? withReviewParams(props.editorUrl, { revisionNo: report.value.revision_no, thresholdM2: report.value.small_area_threshold_m2 })
  : ''));
const locateUrl = (row) => (locatable.value && row.feature_id
  ? withReviewParams(props.editorUrl, {
    revisionNo: report.value.revision_no,
    thresholdM2: report.value.small_area_threshold_m2,
    featureId: row.feature_id,
  })
  : '');

// 阈值按项目记住（localStorage）：浏览器禁用存储时也能正常筛查，只是每次回到默认值
const thresholdStorage = () => {
  try {
    return globalThis.localStorage || null;
  } catch {
    return null;
  }
};

// 竞态门控：快速切换成果时旧响应不得落地（同 SmartInterpretationView.loadHistory 惯例）
let reviewSeq = 0;

const loadReview = async () => {
  if (!props.projectId || !props.resultId) return;
  // 阈值边界：负数/0/非数字/超上限不透传（后端会 400/吞默认，前端先给出明确提示）
  const thresholdValue = Number(threshold.value);
  if (!isValidThreshold(thresholdValue)) {
    error.value = `细碎阈值需为 1 到 ${MAX_SMALL_AREA_THRESHOLD_M2.toLocaleString('zh-CN')} 之间的数字（m²）`;
    return;
  }
  const seq = (reviewSeq += 1);
  loading.value = true;
  error.value = '';
  try {
    const res = await axios.get(
      `${MINER_API_BASE_URL}/api/projects/${props.projectId}/classification-results/${props.resultId}/quality-review`,
      { params: { small_area_threshold_m2: thresholdValue } },
    );
    if (seq !== reviewSeq) return;
    report.value = res.data?.data || null;
    // 筛查成功才记住：输入到一半的值不会被当成下次的默认值
    rememberThreshold(thresholdStorage(), props.projectId, thresholdValue);
  } catch (e) {
    if (seq !== reviewSeq) return;
    error.value = e?.response?.data?.msg || '质检数据读取失败';
  } finally {
    if (seq === reviewSeq) loading.value = false;
  }
};

const applyThreshold = (value) => {
  threshold.value = value;
  loadReview();
};

watch(
  () => [props.visible, props.resultId],
  ([visible]) => {
    if (visible) {
      report.value = null;
      threshold.value = readRememberedThreshold(thresholdStorage(), props.projectId);
      loadReview();
    }
  },
  { immediate: true },
);

const formatArea = (value) => {
  if (value === null || value === undefined) return '--';
  return Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
};

// 类别编码 + 中文名（接口给的是英文类名：5 · water → 5 · 水体）
const formatClass = (row) => {
  const name = formatLandClass(row.class_name || '');
  return row.class_code === null || row.class_code === undefined
    ? (name || '未知类别')
    : (name ? `${row.class_code} · ${name}` : `类别 ${row.class_code}`);
};

const formatCentroid = (centroid) => {
  if (!Array.isArray(centroid) || centroid.length < 2) return '--';
  return `${centroid[0]}, ${centroid[1]}`;
};
</script>

<style scoped>
.modal-overlay {
  position: fixed; inset: 0; background: rgba(15, 35, 31, 0.55);
  display: flex; align-items: center; justify-content: center; z-index: 60;
}
.modal-content {
  width: min(720px, 92vw); max-height: 84vh; display: flex; flex-direction: column;
  background: var(--jx-bg-elevated); border-radius: 12px; border: 1px solid var(--jx-border);
}
.modal-header {
  display: flex; align-items: center; justify-content: space-between;
  padding: 14px 18px; border-bottom: 1px solid var(--jx-border);
}
.modal-header h3 { margin: 0; font-size: 16px; color: var(--jx-text); }
.close-btn { background: none; border: none; font-size: 20px; cursor: pointer; color: var(--jx-text-muted); }
.modal-body { padding: 14px 18px; overflow-y: auto; }
.modal-footer {
  display: flex; justify-content: flex-end; gap: 10px;
  padding: 12px 18px; border-top: 1px solid var(--jx-border);
}

.review-note { margin: 0 0 10px; font-size: 12px; color: var(--jx-text-muted); }
.threshold-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 12px; }
.threshold-row label { font-size: 13px; color: var(--jx-text); }
.threshold-input { width: 110px; padding: 6px 8px; border: 1px solid var(--jx-border); border-radius: 6px; }
.btn-refresh {
  background: var(--jx-surface); border: 1px solid var(--jx-border); color: var(--jx-primary);
  border-radius: 6px; padding: 6px 14px; cursor: pointer; font-size: 12px;
}
.btn-refresh:disabled { opacity: 0.55; cursor: not-allowed; }
.threshold-hint { font-size: 12px; color: var(--jx-text-muted); white-space: nowrap; }
.threshold-presets { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: -4px 0 8px; }
.preset-label { font-size: 12px; color: var(--jx-text-muted); }
.preset-btn {
  background: var(--jx-surface); border: 1px solid var(--jx-border); color: var(--jx-primary);
  border-radius: 999px; padding: 3px 10px; cursor: pointer; font-size: 12px;
}
.preset-btn.active { background: var(--jx-primary); color: var(--jx-primary-ink); border-color: var(--jx-primary); }
.preset-btn:disabled { opacity: 0.55; cursor: not-allowed; }
.threshold-note { margin: 0 0 10px; }

.stat-grid { display: grid; grid-template-columns: 1fr 1fr 1.55fr 1fr; gap: 10px; margin-bottom: 14px; }
.stat-cell {
  background: var(--jx-surface); border: 1px solid var(--jx-border); border-radius: 8px;
  padding: 10px; display: flex; flex-direction: column; gap: 4px; text-align: center;
}
.stat-cell { justify-content: center; }
.stat-cell.warn { border-color: rgba(180, 60, 47, 0.45); }
.review-value { overflow-wrap: anywhere; font-variant-numeric: tabular-nums; font-size: 18px; font-weight: 600; color: var(--jx-text); }
.stat-cell.warn .review-value { color: var(--jx-danger); }
.review-label { font-size: 12px; color: var(--jx-text-muted); }

.section-title { margin: 12px 0 8px; font-size: 13px; color: var(--jx-text); }
.truncated-hint { font-weight: 400; font-size: 12px; color: var(--jx-text-muted); }
.review-table { font-variant-numeric: tabular-nums; width: 100%; border-collapse: collapse; font-size: 12px; background: var(--jx-surface); }
.review-table th, .review-table td {
  border: 1px solid var(--jx-border); padding: 6px 8px; text-align: left; color: var(--jx-text);
}
.review-table th { background: var(--jx-surface-muted); }
.mono { font-family: monospace; }

.empty-block { margin: 14px 0; text-align: center; color: var(--jx-text-muted); font-size: 13px; }
.error-msg { margin: 10px 0; color: var(--jx-danger); font-size: 13px; }
.btn-cancel {
  background: var(--jx-surface); border: 1px solid var(--jx-border); color: var(--jx-text);
  border-radius: 6px; padding: 8px 18px; cursor: pointer; font-size: 13px;
}
a.btn-submit { text-decoration: none; }
.locate-link { color: var(--jx-primary); white-space: nowrap; }
.btn-submit {
  background: var(--jx-primary); color: var(--jx-primary-ink); border: none; border-radius: 6px;
  padding: 8px 18px; cursor: pointer; font-size: 13px;
}
.review-table tbody tr:hover, .preset-btn:not(.active):enabled:hover, .btn-refresh:enabled:hover {
  background: var(--jx-selected);
}
.modal-header h3, .section-title { font-weight: 600; }
.modal-body { line-height: 1.6; }
.modal-body button { min-height: 32px; }
@media (max-width: 700px) {
  .stat-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
