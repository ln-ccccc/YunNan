<template>
  <div class="interpretation-view" @click.capture="rememberEditorReturn">
    <header class="view-header">
      <div>
        <p class="kicker">智能解译</p>
        <h1>推理记录与成果</h1>
        <p class="muted-text">项目维度的解译历史浏览；发起解译经地图工作台，修订成果经图斑编辑。</p>
      </div>
    </header>

    <section class="view-body">
      <div class="toolbar-row">
        <label for="interpretation-project">项目</label>
        <select id="interpretation-project" v-model="selectedProjectId" :disabled="inferenceRunning" @change="resetAndLoad">
          <option :value="null" disabled>请选择项目</option>
          <option v-for="project in projects" :key="project.id" :value="project.id">
            {{ project.name }}（{{ formatLifecycleStatus(project.lifecycle_status || project.status) }}）
          </option>
        </select>
        <button
          class="primary-btn"
          type="button"
          :disabled="!canStartInference || inferenceRunning"
          :title="inferenceUnavailableReason"
          @click="openInferenceModal"
        >
          发起新解译
        </button>
        <button class="link-btn" type="button" :disabled="!selectedProjectId" @click="$emit('go-map', selectedProjectId)">打开地图工作台</button>
      </div>
      <p v-if="inferenceUnavailableReason" class="hint-text" role="status">{{ inferenceUnavailableReason }}</p>
      <!-- 2026-12-01：原指引写的是「影像管理」，那一页只有清单、没有登记入口，用户照着走是死路 -->
      <p class="hint-text">
        发起前请先在项目工作台的「登记推理影像」上传影像；解译按矿山逐座执行，完成后记录自动出现在下方。
        标有「已被取代」的记录指向旧的解译成果：编辑或复核它，不会体现在概览、台账与溯源中。
      </p>

      <p v-if="loading" class="empty-block">解译记录加载中…</p>
      <p v-else-if="error" class="error-text">{{ error }}</p>
      <p v-else-if="!selectedProjectId" class="empty-block">先选择项目</p>
      <p v-else-if="!records.length" class="empty-block">该项目暂无解译记录（可在地图工作台发起）</p>
      <template v-else>
        <div v-for="row in records" :key="row.record_id" class="record-row">
          <div class="thumb-group">
            <img class="thumb" :src="row.before_img" alt="原图" loading="lazy" />
            <img class="thumb" :src="row.after_img" alt="预测结果" loading="lazy" />
          </div>
          <div class="record-main">
            <strong>
              矿山 {{ row.data?.fid ?? '?' }} · {{ row.data?.year ?? '未知年份' }}
              <span
                v-if="resolveRowTarget(row)?.effective === false"
                class="superseded-tag"
                title="这次推理之后，这座矿山这一年又做过新的推理；概览、台账、变化矩阵与溯源只认最新的那一条成果"
              >已被取代</span>
            </strong>
            <span class="muted-text">
              {{ row.type }} · {{ row.data?.file || '未知产物' }}
            </span>
          </div>
          <button
            v-if="resolveRowTarget(row)?.editable"
            class="edit-btn"
            type="button"
            title="自动筛查细碎图斑等疑似误判线索"
            @click="openReview(row)"
          >智能复核</button>
          <a
            v-if="resolveRowTarget(row)?.editable"
            class="edit-btn"
            :href="editorUrl(resolveRowTarget(row))"
            :title="resolveRowTarget(row)?.effective === false
              ? '这条成果已被同矿山同年更新的成果取代：修订只留在它自己的版本记录里，不会体现在概览、台账、变化矩阵与溯源中'
              : '在 GeoView 编辑器中打开'"
          >编辑矢量</a>
          <span class="record-mode">{{ row.data?.mode === 'project' ? '项目推理' : '快速推理' }}</span>
        </div>

        <div class="pager-row">
          <button type="button" :disabled="page <= 1" @click="changePage(page - 1)">上一页</button>
          <span class="muted-text">第 {{ page }} 页 / 共 {{ totalPages }} 页（{{ total }} 条）</span>
          <button type="button" :disabled="page >= totalPages" @click="changePage(page + 1)">下一页</button>
        </div>
      </template>
    </section>

    <InferenceModal
      :visible="showInferenceModal"
      :running="inferenceRunning"
      :error="imageryAssetsError || inferenceError"
      :result="inferenceResult"
      :imagery-assets="imageryAssets"
      :assets-loading="imageryAssetsLoading"
      @close="showInferenceModal = false"
      @load-imagery="loadImageryAssets"
      @submit="handleInferenceSubmit"
    />

    <QualityReviewModal
      :visible="Boolean(reviewTarget)"
      :project-id="selectedProjectId"
      :result-id="reviewTarget?.resultId"
      :result-label="reviewTarget ? `${reviewTarget.fid} · ${reviewTarget.year}` : ''"
      :vector-status-label="reviewTarget?.vectorStatus || ''"
      :editable="Boolean(reviewTarget?.editable)"
      @close="reviewTarget = null"
      :editor-url="reviewTarget?.editable ? editorUrl(reviewTarget) : ''"
    />
  </div>
</template>

<script setup>
import axios from 'axios';
import { computed, ref } from 'vue';

import InferenceModal from './InferenceModal.vue';
import QualityReviewModal from './QualityReviewModal.vue';
import { useProjectInference } from '../composables/useProjectInference.js';
import { buildGeoViewEditorUrl } from '../navigation/geoviewNavigation.js';
import { getSelectedProjectId, setSelectedProjectId } from '../services/projectSelectionStore.js';
import { rememberInterpretationReturn, takeInterpretationReturn } from '../utils/interpretationReturnState.js';
import { formatLifecycleStatus } from '../utils/projectStatusLabels.js';
import { sortInterpretationRecords } from '../utils/interpretationOrdering.js';

defineEmits(['go-map']);

const MINER_API_BASE_URL = import.meta.env.VITE_MINER_API_BASE_URL || '';

const projects = ref([]);
const selectedProjectId = ref(null);
const records = ref([]);
const page = ref(1);
const limit = 20;
const total = ref(0);
const loading = ref(false);
const error = ref('');

let requestSeq = 0;
let editorTargetsSeq = 0;

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / limit)));

// 成果映射：fid+year → 可编辑的 result_id。仅作回退——解译记录行优先用
// 自身携带的 result_id（同年多任务两行成果各指各的，2026-10-24 审查 P2-7），
// 旧记录/缺 result_id 时按溯源口径取同年最新成功成果（对齐后端
// mine_traceability：id 倒序首个非 vector_failed）
const editorTargets = ref(new Map());
// 各成果是否为"当前有效"（result_id → true/false，来自后端清单的 effective 字段）。
// 概览、台账、变化矩阵、溯源只认有效成果（同矿山同年 id 最大者）。解译记录行各指向
// 自己那一次推理的成果，之后又推理过就已被取代——2026-11-24 核对生产数据：
// 3036 条可编辑成果里 2387 条属于这种情况，而行上看不出来，改完哪里都不体现
const resultEffectiveness = ref(new Map());
const EDITABLE_STATUS = new Set(['ready', 'ready_empty']);
// 旧后端没有 effective 字段时为 null：不显示任何标记
const effectivenessOf = (item) => (typeof item?.effective === 'boolean' ? item.effective : null);

const loadEditorTargets = async () => {
  if (!selectedProjectId.value) {
    editorTargets.value = new Map();
    resultEffectiveness.value = new Map();
    return;
  }
  // 竞态门控：快速切换项目时旧项目的成果映射不得覆盖新项目。
  // 独立计数器——不得复用 requestSeq（loadHistory 与本函数并发触发时，
  // 共用计数器会让先发请求的响应被后发者作废，记录列表永远卡在加载中）
  const seq = (editorTargetsSeq = (editorTargetsSeq || 0) + 1);
  const projectIdAtRequest = selectedProjectId.value;
  try {
    const res = await axios.get(`${MINER_API_BASE_URL}/api/projects/${projectIdAtRequest}/classification-results`);
    if (seq !== editorTargetsSeq || projectIdAtRequest !== selectedProjectId.value) return;
    const items = res.data?.data?.items || res.data?.data || [];
    const map = new Map();
    const effectiveness = new Map();
    for (const item of Array.isArray(items) ? items : []) {
      if (!item?.result_id) continue;
      effectiveness.set(item.result_id, effectivenessOf(item));
      const key = `${item.mine_fid}:${item.year ?? ''}`;
      const existing = map.get(key);
      // 清单按年份+id 倒序：首个即最新；矢量化失败的最新行不抹掉既有好成果
      if (!existing || (existing.vectorStatus === 'vector_failed' && item.vector_status !== 'vector_failed')) {
        map.set(key, {
          resultId: item.result_id,
          editable: EDITABLE_STATUS.has(item.vector_status),
          vectorStatus: item.vector_status || '',
          effective: effectivenessOf(item),
        });
      }
    }
    editorTargets.value = map;
    resultEffectiveness.value = effectiveness;
  } catch (_) {
    if (seq !== editorTargetsSeq || projectIdAtRequest !== selectedProjectId.value) return;
    editorTargets.value = new Map();
    resultEffectiveness.value = new Map();
  }
};

const resolveRowTarget = (row) => {
  const fid = row.data?.fid;
  const year = row.data?.year ?? '';
  if (row.data?.result_id) {
    const status = row.data.vector_status || '';
    const resultId = row.data.result_id;
    return {
      fid,
      year,
      resultId,
      editable: EDITABLE_STATUS.has(status),
      vectorStatus: status,
      effective: resultEffectiveness.value.has(resultId) ? resultEffectiveness.value.get(resultId) : null,
    };
  }
  const fallback = editorTargets.value.get(`${fid}:${year}`);
  if (!fallback) return null;
  return {
    fid,
    year,
    resultId: fallback.resultId,
    editable: fallback.editable,
    vectorStatus: fallback.vectorStatus,
    effective: fallback.effective ?? null,
  };
};

// 智能复核（优化建议三.3）：细碎图斑线索筛查 + 一键转编辑器修订
const reviewTarget = ref(null);
const openReview = (row) => {
  const target = resolveRowTarget(row);
  if (!target) return;
  reviewTarget.value = {
    fid: target.fid,
    year: target.year,
    resultId: target.resultId,
    editable: Boolean(target.editable),
    vectorStatus: target.vectorStatus || '',
  };
};

const editorUrl = (target) => {
  if (!target?.resultId || !selectedProjectId.value) return '';
  const url = buildGeoViewEditorUrl(
    import.meta.env.VITE_GEOVIEW_URL || `${window.location.protocol}//${window.location.hostname}:3000`,
    window.location,
    selectedProjectId.value,
    target.resultId,
  );
  return `${url}${url.includes('?') ? '&' : '?'}source=interpretation`;
};

const rememberEditorReturn = (event) => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
  const link = event.target.closest?.('a[href]');
  if (!link || link.target === '_blank') return;
  const target = new URL(link.href, window.location.href);
  if (target.pathname !== '/classification-results/editor' || target.searchParams.get('source') !== 'interpretation') return;
  try { rememberInterpretationReturn(window.sessionStorage, selectedProjectId.value); } catch (_) { /* 会话存储不可用 */ }
};

// M5.3：页内发起推理（编排复用 useProjectInference，与地图工作台同一实现）
const showInferenceModal = ref(false);
const {
  inferenceRunning,
  inferenceResult,
  inferenceError,
  imageryAssets,
  imageryAssetsLoading,
  imageryAssetsError,
  canStartInference,
  inferenceUnavailableReason,
  refreshInferenceAvailability,
  loadImageryAssets,
  runProjectInference,
} = useProjectInference(() => selectedProjectId.value);

const loadProjects = async () => {
  try {
    const res = await axios.get(`${MINER_API_BASE_URL}/api/projects`);
    projects.value = res.data?.data?.items || [];
    // 共享项目上下文：模块页首次载入时自动回选工作台/其他模块选中的项目（gui-audit #5）
    let returnProjectId = null;
    try { returnProjectId = takeInterpretationReturn(window.sessionStorage, projects.value); } catch (_) { /* 会话存储不可用 */ }
    const sharedProjectId = returnProjectId || getSelectedProjectId();
    if (!selectedProjectId.value && sharedProjectId && projects.value.some((p) => p.id === sharedProjectId)) {
      selectedProjectId.value = sharedProjectId;
      resetAndLoad();
    }
  } catch (_) {
    error.value = '项目列表读取失败';
  }
};

const loadHistory = async () => {
  // 竞态门控：快速切换项目/翻页时旧响应不得落地（同 EditingView 惯例）
  const seq = (requestSeq += 1);
  if (!selectedProjectId.value) return;
  loading.value = true;
  error.value = '';
  try {
    const res = await axios.get(`${MINER_API_BASE_URL}/api/interpretation/kml-roi-history`, {
      params: { project_id: selectedProjectId.value, page: page.value, limit },
    });
    if (seq !== requestSeq) return;
    // 展示排序原在 BFF，M3 塑形收口移到前端消费方
    records.value = sortInterpretationRecords(res.data?.data || []);
    total.value = res.data?.count ?? 0;
  } catch (e) {
    if (seq !== requestSeq) return;
    error.value = e?.response?.data?.msg || '解译记录读取失败';
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
};

const resetAndLoad = () => {
  showInferenceModal.value = false;
  reviewTarget.value = null;
  void refreshInferenceAvailability();
  setSelectedProjectId(Number(selectedProjectId.value) || null); // 用户手选同步共享上下文
  page.value = 1;
  loadHistory();
  loadEditorTargets();
};

const changePage = (next) => {
  page.value = next;
  loadHistory();
};

const openInferenceModal = () => {
  if (canStartInference.value && !inferenceRunning.value) showInferenceModal.value = true;
};

const handleInferenceSubmit = async (formData) => {
  if (!showInferenceModal.value || !canStartInference.value) return;
  try {
    const terminal = await runProjectInference(formData);
    if (['succeeded', 'succeeded_with_fallback', 'partial_failed'].includes(terminal?.status)) {
      showInferenceModal.value = false;
      resetAndLoad();
    }
  } catch (_) {
    // 失败详情已由 composable 写入 inferenceError，弹窗内展示；弹窗保持打开
  }
};

loadProjects();
</script>

<style scoped>
.interpretation-view {
  max-width: 860px;
  margin: 0 auto;
  padding: 28px 24px;
  color: var(--jx-text);
}
.view-header { margin-bottom: 18px; }
.view-header h1 { margin: 4px 0 6px; font-size: 22px; }
.kicker { color: var(--jx-text-muted); font-size: 13px; margin: 0; }
.muted-text { color: var(--jx-text-muted); font-size: 12px; }

.view-body {
  background: var(--jx-surface);
  border: 1px solid var(--jx-border);
  border-radius: 10px;
  padding: 18px 20px;
}

.toolbar-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.toolbar-row label { font-size: 14px; }
.toolbar-row select {
  padding: 7px 10px; border-radius: 6px;
  border: 1px solid var(--jx-border); font-size: 13px;
}
.hint-text { margin: 10px 0 0; font-size: 12px; color: var(--jx-text-muted); }

.superseded-tag {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 7px;
  border: 1px solid rgba(217, 119, 6, 0.45);
  border-radius: 999px;
  background: rgba(255, 251, 235, 0.9);
  color: var(--jx-warning);
  font-size: 12px;
  font-weight: 500;
  line-height: 18px;
  vertical-align: middle;
}

.primary-btn {
  background: var(--jx-primary); color: var(--jx-primary-ink); border: none; border-radius: 6px;
  padding: 8px 18px; cursor: pointer; font-size: 13px;
}
.primary-btn:disabled { cursor: not-allowed; opacity: 0.55; }
.link-btn {
  background: none; border: none; color: var(--jx-primary); cursor: pointer;
  font-size: 12px; text-decoration: underline;
}

.empty-block { margin: 18px 0; text-align: center; color: var(--jx-text-muted); font-size: 13px; }
.error-text { margin: 12px 0 0; color: var(--jx-danger); font-size: 13px; }

.record-row {
  display: flex; align-items: center; gap: 14px;
  padding: 10px 4px; border-bottom: 1px solid var(--jx-border);
}
.thumb-group { display: flex; gap: 6px; }
.thumb {
  width: 72px; height: 54px; object-fit: cover; border-radius: 4px;
  border: 1px solid var(--jx-border); background: var(--jx-surface-muted);
}
.record-main { flex: 1; display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.record-main strong { font-size: 14px; }
.record-mode { font-size: 12px; color: var(--jx-text-muted); }
.edit-btn {
  background: none; border: 1px solid var(--jx-border); color: var(--jx-primary);
  border-radius: 6px; padding: 6px 14px; cursor: pointer; font-size: 12px;
}
a.edit-btn { text-decoration: none; white-space: nowrap; }
.edit-btn:hover { background: rgba(47, 111, 97, 0.08); }

.pager-row {
  display: flex; align-items: center; justify-content: center; gap: 14px;
  margin-top: 14px; font-size: 12px;
}
.pager-row button {
  padding: 5px 14px; border-radius: 6px; cursor: pointer; font-size: 12px;
  border: 1px solid var(--jx-border); background: var(--jx-surface); color: var(--jx-text);
}
.pager-row button:disabled { cursor: not-allowed; opacity: 0.5; }
</style>
