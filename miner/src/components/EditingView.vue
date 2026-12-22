<template>
  <div class="editing-view">
    <header class="editing-header">
      <div>
        <p class="workspace-kicker">图斑编辑</p>
        <h1>分类成果修订</h1>
        <p class="muted-text">
          选择项目与成果年份，跳转 GeoView 编辑器完成矢量修订（保存为新修订版本）。
          同一矿山同年有多条成果时，概览、台账与溯源只认其中最新的一条；标有「已被取代」的成果改了不会体现在统计里。
        </p>
      </div>
    </header>

    <section class="editing-body">
      <div class="editing-row">
        <label for="editing-project">项目</label>
        <select id="editing-project" v-model="selectedProjectId" @change="loadResults">
          <option :value="null" disabled>请选择项目</option>
          <option v-for="project in projects" :key="project.id" :value="project.id">
            {{ project.name }}（{{ formatLifecycleStatus(project.lifecycle_status || project.status) }}）
          </option>
        </select>
      </div>

      <div class="result-filters" v-if="selectedProjectId">
        <label>矿山名称或 FID <input v-model="filters.query" type="search" placeholder="搜索矿山" @input="resetPage" /></label>
        <label>年份 <input v-model="filters.year" type="search" inputmode="numeric" placeholder="搜索年份" @input="resetPage" /></label>
        <label>成果状态 <select v-model="filters.status" @change="resetPage">
          <option value="all">全部状态</option><option value="ready">矢量就绪</option>
          <option value="ready_empty">空成果</option><option value="vector_failed">矢量化失败</option>
        </select></label>
        <label>有效性 <select v-model="filters.effectiveness" @change="resetPage">
          <option value="current">有效或未知</option><option value="all">全部成果</option><option value="superseded">已被取代</option>
        </select></label>
        <label>排序 <select v-model="filters.sort" @change="resetPage">
          <option value="year_desc">年份从新到旧</option><option value="year_asc">年份从旧到新</option>
        </select></label>
      </div>
      <p v-if="loading" class="empty-block">成果清单加载中…</p>
      <p v-else-if="error" class="error-text">{{ error }}</p>
      <p v-else-if="!selectedProjectId" class="empty-block">先选择项目</p>
      <p v-else-if="!results.length" class="empty-block">该项目暂无分类成果（需先在智能解译中完成推理）</p>
      <p v-else-if="!filteredResults.length" class="empty-block">没有符合筛选条件的成果</p>
      <div v-else class="result-list">
        <p class="muted-text">匹配 {{ filteredResults.length }} 条；当前筛选：{{ effectivenessText }}</p>
        <div v-for="row in visibleResults" :key="row.key" class="result-row">
          <div class="result-main">
            <strong>
              矿山 {{ row.mineName ? `${row.mineName}（FID ${row.fid}）` : row.fid }} · {{ row.year ?? '未知年份' }}
              <span
                v-if="row.effective === false"
                class="superseded-tag"
                title="这座矿山这一年之后又做过新的推理；概览、台账、变化矩阵与溯源只认最新的那一条成果"
              >已被取代</span>
            </strong>
            <span class="muted-text">
              图斑 {{ row.featureCount }} 个 · {{ statusText(row.vectorStatus) }} · 修订 v{{ row.currentRevisionNo ?? 0 }}
            </span>
          </div>
          <a
            v-if="row.editable"
            class="primary-btn"
            :href="editorUrl(row)"
            :title="row.effective === false ? '该成果已被取代，修订不会体现在统计中' : '在 GeoView 编辑器中打开'"
            @click="rememberState"
            @auxclick="rememberState"
          >编辑矢量</a>
          <span v-else class="disabled-btn" title="矢量未就绪，不能编辑">不可编辑</span>
        </div>
        <div class="pager-row">
          <button type="button" :disabled="page <= 1" @click="changePage(page - 1)">上一页</button>
          <span>第 {{ page }} / {{ totalPages }} 页</span>
          <button type="button" :disabled="page >= totalPages" @click="changePage(page + 1)">下一页</button>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
import axios from 'axios';
import { computed, nextTick, reactive, ref } from 'vue';
import { editingEditorUrl, filterEditingResults, normalizeEditingState } from '../utils/editingResults.js';
import { getSelectedProjectId, setSelectedProjectId } from '../services/projectSelectionStore.js';
import { formatLifecycleStatus } from '../utils/projectStatusLabels.js';

const MINER_API_BASE_URL = import.meta.env.VITE_MINER_API_BASE_URL || '';
const GEOVIEW_BASE_URL = import.meta.env.VITE_GEOVIEW_URL || `${window.location.protocol}//${window.location.hostname}:3000`;

const projects = ref([]);
const selectedProjectId = ref(null);
const results = ref([]);
const loading = ref(false);
const error = ref('');
const STORAGE_KEY = 'miner.editing-list-state';
let restoredState = null;
try {
  const stored = window.sessionStorage.getItem(STORAGE_KEY);
  if (stored) restoredState = normalizeEditingState(JSON.parse(stored));
} catch (_) { /* 会话存储不可用时使用默认筛选 */ }
const filters = reactive(normalizeEditingState(restoredState || {}));
const page = ref(filters.page);
const PAGE_SIZE = 100;
const filteredResults = computed(() => filterEditingResults(results.value, filters));
const totalPages = computed(() => Math.max(1, Math.ceil(filteredResults.value.length / PAGE_SIZE)));
const visibleResults = computed(() => filteredResults.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE));
const effectivenessText = computed(() => ({ current: '有效或未知', all: '全部成果', superseded: '已被取代' }[filters.effectiveness]));
const scrollContainer = () => document.querySelector('.content-area.scrollable');
// 返回状态只用一次：从编辑器回来时恢复项目、筛选、页码与滚动位置，用完即删。
// 留着的话，同一标签页里之后换过项目再进本页，会被旧项目的选中状态带偏
const forgetStoredState = () => {
  restoredState = null;
  try { window.sessionStorage.removeItem(STORAGE_KEY); } catch (_) { /* 会话存储不可用不阻止编辑 */ }
};
const rememberState = () => {
  try {
    const state = normalizeEditingState({ ...filters, projectId: selectedProjectId.value, page: page.value, scrollTop: scrollContainer()?.scrollTop || 0 });
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch (_) { /* 会话存储不可用不阻止编辑 */ }
};
const resetPage = () => { page.value = 1; };
const changePage = (next) => { page.value = Math.min(totalPages.value, Math.max(1, next)); };
const editorUrl = (row) => editingEditorUrl(GEOVIEW_BASE_URL, window.location, selectedProjectId.value, row.resultId);

const loadProjects = async () => {
  try {
    const res = await axios.get(`${MINER_API_BASE_URL}/api/projects`);
    projects.value = res.data?.data?.items || [];
    // 存着的返回状态指向已不存在的项目（如已被删除）：丢弃，回到跟随当前选中的项目
    if (restoredState?.projectId && !projects.value.some((p) => p.id === restoredState.projectId)) forgetStoredState();
    // 共享项目上下文：模块页首次载入时自动回选工作台/其他模块选中的项目（gui-audit #5）
    const sharedProjectId = restoredState?.projectId || getSelectedProjectId();
    if (!selectedProjectId.value && sharedProjectId && projects.value.some((p) => p.id === sharedProjectId)) {
      selectedProjectId.value = sharedProjectId;
      loadResults();
    }
  } catch (_) {
    error.value = '项目列表读取失败';
  }
};

const EDITABLE_STATUS = new Set(['ready', 'ready_empty']);

let resultsSeq = 0;

const loadResults = async () => {
  setSelectedProjectId(Number(selectedProjectId.value) || null); // 用户手选同步共享上下文
  // 竞态门控：快速切换项目时旧响应不得落地（收官审查 P2）
  const seq = (resultsSeq += 1);
  results.value = [];
  if (!selectedProjectId.value) return;
  loading.value = true;
  error.value = '';
  try {
    const res = await axios.get(
      `${MINER_API_BASE_URL}/api/projects/${selectedProjectId.value}/classification-results`,
    );
    if (seq !== resultsSeq) return;
    const items = res.data?.data?.items || res.data?.data || [];
    results.value = (Array.isArray(items) ? items : []).map((item, index) => ({
      key: `${item.result_id ?? index}`,
      resultId: item.result_id ?? item.id,
      fid: item.mine_fid,
      mineName: item.mine_name || '',
      year: item.year,
      featureCount: item.feature_count ?? 0,
      vectorStatus: item.vector_status,
      currentRevisionNo: item.current_revision_no,
      editable: EDITABLE_STATUS.has(item.vector_status),
      // 后端 2026-11-24 起给出；旧后端没有该字段时为 null，不显示标记
      effective: typeof item.effective === 'boolean' ? item.effective : null,
    }));
    page.value = Math.min(page.value, totalPages.value);
    loading.value = false;
    if (restoredState) {
      // 只在回到当初那个项目时恢复滚动位置；无论如何这份状态只用一次
      const scrollTop = restoredState.projectId === Number(selectedProjectId.value) ? restoredState.scrollTop : 0;
      forgetStoredState();
      if (scrollTop) {
        await nextTick();
        window.requestAnimationFrame(() => {
          if (seq !== resultsSeq) return;
          const container = scrollContainer();
          if (container) container.scrollTop = scrollTop;
        });
      }
    }
  } catch (e) {
    if (seq !== resultsSeq) return;
    error.value = e?.response?.data?.msg || '分类成果清单读取失败';
  } finally {
    if (seq === resultsSeq) loading.value = false;
  }
};

const statusText = (status) => ({
  ready: '矢量就绪',
  ready_empty: '空成果（可人工勾绘）',
  vector_failed: '矢量化失败',
}[status] || status || '状态未知');

loadProjects();
</script>

<style scoped>
.editing-view {
  max-width: 860px;
  margin: 0 auto;
  padding: 28px 24px;
  color: var(--jx-text);
}

.editing-header { margin-bottom: 18px; }
.editing-header h1 { margin: 4px 0 6px; font-size: 22px; }
.workspace-kicker { color: var(--jx-text-muted); font-size: 13px; margin: 0; }
.muted-text { color: var(--jx-text-muted); font-size: 13px; }

.editing-body {
  background: var(--jx-surface);
  border: 1px solid var(--jx-border);
  border-radius: 10px;
  padding: 18px 20px;
}

.editing-row { display: flex; align-items: center; gap: 12px; margin-bottom: 14px; }
.editing-row label { font-size: 14px; }
.editing-row select {
  flex: 1; padding: 8px 10px; border-radius: 6px;
  border: 1px solid var(--jx-border);
}

.result-filters { display: flex; flex-wrap: wrap; gap: 10px; margin: 14px 0; }
.result-filters label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; }
.result-filters input, .result-filters select { border: 1px solid #b7ccc6; border-radius: 5px; padding: 6px; min-width: 110px; }
.result-list { display: flex; flex-direction: column; gap: 8px; }
.pager-row { display: flex; justify-content: center; align-items: center; gap: 12px; margin-top: 10px; }
.disabled-btn { color: var(--jx-text-muted); font-size: 13px; }
a.primary-btn { text-decoration: none; white-space: nowrap; }
.result-row {
  display: flex; justify-content: space-between; align-items: center; gap: 12px;
  background: var(--jx-surface-muted);
  border: 1px solid var(--jx-border);
  border-radius: 8px; padding: 10px 14px;
}
.result-main { display: flex; flex-direction: column; gap: 2px; }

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
  padding: 7px 18px; cursor: pointer; font-size: 13px;
}
.primary-btn:hover { background: var(--jx-primary); }
.primary-btn:disabled { opacity: 0.45; cursor: not-allowed; }

.error-text { color: var(--jx-danger); font-size: 13px; }
.empty-block { color: var(--jx-text-muted); font-size: 14px; text-align: center; padding: 22px 0; }
</style>
