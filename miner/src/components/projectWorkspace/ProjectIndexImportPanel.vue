<template>
  <section class="index-panel">
    <div class="panel-title-row">
      <div>
        <h2>光谱指数数据</h2>
        <p class="muted-text">
          矿山详情里的 NDVI、NDBI、NDWI、NDSI 曲线来自这里：可以导入历史 Excel，也可以由解译平台用多光谱影像计算。
          导入先预览、后确认；不会改动已有的系统计算值。
        </p>
      </div>
      <button class="secondary-btn" type="button" :disabled="loading || busy" @click="loadSummary">刷新</button>
    </div>

    <p v-if="error" class="error-text">{{ error }}</p>
    <p v-else-if="loading && !summary" class="empty-block">指数数据现状加载中…</p>

    <div v-if="summary" class="index-status">
      <article v-for="meta in statusCards" :key="meta.key" class="index-card" :data-state="sourceLabelOf(meta)">
        <h3>{{ meta.code }} <small>{{ meta.name }}</small></h3>
        <p class="index-state">{{ sourceLabelOf(meta) }}</p>
        <p>{{ statusLineOf(meta) }}</p>
        <p class="muted-text">{{ meta.formula }}</p>
        <p v-if="!meta.mines_with_data" class="muted-text">
          不会用样例数据或其他指数推算。{{ requirements[key] }}
        </p>
      </article>
    </div>

    <div v-if="summary" class="index-upload">
      <label class="primary-btn upload-btn" :class="{ disabled: busy }">
        {{ busy ? '处理中…' : '选择指数 Excel' }}
        <input type="file" accept=".xlsx" :disabled="busy" @change="handleFile" />
      </label>
      <span class="muted-text">
        .xlsx 文件；第一张工作表；第一行是表头——一列矿山编号（FID_1 或 FID），其余列是统计期（如 2017-2018、2024）。
      </span>
    </div>

    <div v-if="plan" class="index-preview">
      <div class="file-facts">
        <strong>{{ plan.filename }}</strong>
        <label class="index-type-pick">
          识别为
          <select v-model="indexType" :disabled="busy" @change="repreview">
            <option v-for="(code, key) in codes" :key="key" :value="key">{{ code }}</option>
          </select>
        </label>
        <span v-if="plan.sheet">工作表「{{ plan.sheet }}」· 编号列 {{ plan.fid_column }} · 统计期 {{ plan.periods.map((period) => period.label).join('、') }}</span>
      </div>

      <p class="index-headline" :class="{ 'is-blocked': !planSummary.canConfirm }">{{ planSummary.headline }}</p>
      <ul v-if="planSummary.warnings.length" class="index-warnings">
        <li v-for="(warning, index) in planSummary.warnings" :key="index">{{ warning }}</li>
      </ul>

      <div v-if="plan.preview_rows?.length" class="preview-table">
        <div class="preview-row head">
          <span>矿山</span>
          <span v-for="period in plan.periods" :key="period.label">{{ period.label }}</span>
        </div>
        <div v-for="row in plan.preview_rows" :key="row.fid" class="preview-row" :class="{ unbound: !row.bound }">
          <span>{{ row.mine_name }}<small v-if="!row.bound">（不属于本项目）</small></span>
          <span v-for="period in plan.periods" :key="period.label">{{ showValue(row.values[period.label]) }}</span>
        </div>
        <p v-if="plan.mines_matched > plan.preview_rows.filter((row) => row.bound).length" class="muted-text">
          仅列出前 {{ plan.preview_rows.length }} 行；表里共有 {{ plan.mines_matched }} 座本项目的矿山。
        </p>
      </div>

      <ul v-if="plan.conflicts?.length" class="index-conflicts">
        <li v-for="(item, index) in plan.conflicts" :key="index">矿山 {{ item.fid }} · {{ formatIndexConflict(item) }}</li>
        <p v-if="plan.conflict_total > plan.conflicts.length" class="muted-text">另有 {{ plan.conflict_total - plan.conflicts.length }} 处未列出</p>
      </ul>

      <label v-if="planSummary.needsOverwrite" class="overwrite-pick">
        <input v-model="overwrite" type="checkbox" :disabled="busy" @change="repreview" />
        覆盖同周期但数值不同的历史导入值（系统计算值不会被覆盖）
      </label>

      <div class="index-actions">
        <button class="secondary-btn" type="button" :disabled="busy" @click="repreview">重新预览</button>
        <button class="primary-btn" type="button" :disabled="busy || !planSummary.canConfirm" @click="confirmImport">确认导入</button>
        <button class="ghost-btn" type="button" :disabled="busy" @click="reset">取消</button>
      </div>
    </div>

    <p v-if="notice" class="success-text" data-testid="index-import-notice">{{ notice }}</p>
  </section>
</template>

<script setup>
import axios from 'axios';
import { computed, onMounted, ref, watch } from 'vue';

import { workspaceErrorMessage } from '../../projectWorkspace/requestErrorMessage.js';
import {
  INDEX_CODES,
  INDEX_REQUIREMENTS,
  MAX_UPLOAD_BYTES,
  buildIndexUploadPayload,
  fileToBase64,
  formatIndexConflict,
  sourceLabelOf,
  statusLineOf,
  summarizeIndexPlan,
} from '../../projectWorkspace/indexImport.js';

// 与 ParcelPanel 同样的自包含面板：只拿 projectId，自己请求；写完通过 imported 通知工作台刷新。
// 预览与确认导入都走后端同一个 plan（index_series.plan_import），所以"预览看到的 = 写进去的"。
const props = defineProps({
  projectId: { type: Number, required: true },
});
const emit = defineEmits(['imported']);

const MINER_API_BASE_URL = import.meta.env.VITE_MINER_API_BASE_URL || '';
const codes = INDEX_CODES;
const requirements = INDEX_REQUIREMENTS;

const summary = ref(null);
const loading = ref(false);
const busy = ref(false);
const error = ref('');
const notice = ref('');
const file = ref(null);
const contentB64 = ref('');
const indexType = ref('ndvi');
const plan = ref(null);
const overwrite = ref(false);

// 卡片顺序与矿山详情的页签一致（NDVI、NDBI、NDWI、NDSI），不按接口返回的键名顺序
const statusCards = computed(() => Object.keys(codes).map((key) => ({ key, ...(summary.value?.indices?.[key] || {}) })));
const planSummary = computed(() => summarizeIndexPlan(plan.value));
const columnCount = computed(() => Math.max(1, plan.value?.periods?.length || 1));

const showValue = (value) => (typeof value === 'number' && Number.isFinite(value) ? value.toFixed(3) : '—');

const baseUrl = () => `${MINER_API_BASE_URL}/api/projects/${props.projectId}/indices`;

const loadSummary = async () => {
  loading.value = true;
  error.value = '';
  try {
    const res = await axios.get(baseUrl());
    summary.value = res.data?.data || null;
  } catch (e) {
    error.value = workspaceErrorMessage(e, '指数数据现状读取失败');
  } finally {
    loading.value = false;
  }
};

// 选中文件或改了指数类型/覆盖选项后重新预览（预览不写任何文件）
const repreview = async () => {
  if (!file.value) return;
  busy.value = true;
  error.value = '';
  notice.value = '';
  try {
    const payload = buildIndexUploadPayload(file.value.name, contentB64.value, { index_type: indexType.value, overwrite: overwrite.value });
    const res = await axios.post(`${baseUrl()}/preview`, payload);
    plan.value = res.data?.data || null;
    if (plan.value?.index_type) indexType.value = plan.value.index_type;
  } catch (e) {
    plan.value = null;
    error.value = workspaceErrorMessage(e, '指数文件预览失败');
  } finally {
    busy.value = false;
  }
};

const handleFile = async (event) => {
  const picked = event.target.files?.[0] || null;
  event.target.value = '';
  if (!picked) return;
  error.value = '';
  notice.value = '';
  plan.value = null;
  overwrite.value = false;
  if (!/\.xlsx$/i.test(picked.name)) {
    error.value = '只支持 .xlsx 格式的 Excel 文件，请另存为 .xlsx 后再选';
    return;
  }
  if (picked.size > MAX_UPLOAD_BYTES) {
    error.value = '文件超过 20MB，无法导入';
    return;
  }
  try {
    contentB64.value = await fileToBase64(picked);
  } catch (e) {
    error.value = workspaceErrorMessage(e, '文件读取失败');
    return;
  }
  file.value = picked;
  // 文件名里带指数缩写时先按它预选（ndvi_2year → ndvi），后端识别结果回来后再对齐
  const guessed = Object.keys(codes).find((key) => picked.name.toLowerCase().includes(key));
  indexType.value = guessed || indexType.value;
  await repreview();
};

const confirmImport = async () => {
  if (!file.value || !planSummary.value.canConfirm) return;
  busy.value = true;
  error.value = '';
  notice.value = '';
  try {
    const payload = buildIndexUploadPayload(file.value.name, contentB64.value, {
      index_type: indexType.value, overwrite: overwrite.value, dry_run: false,
    });
    const res = await axios.post(`${baseUrl()}/import`, payload);
    const done = res.data?.data || {};
    const points = done.points || {};
    notice.value = `已导入 ${done.index_code}：新增 ${points.to_add || 0} 个值`
      + (points.to_overwrite ? `，覆盖 ${points.to_overwrite} 个历史导入值` : '')
      + (points.relabeled ? `，给 ${points.relabeled} 个早期迁移的值补上了统计周期和来源（数值不变）` : '')
      + `，涉及 ${done.mines_to_write || 0} 座矿山。`;
    plan.value = null;
    file.value = null;
    contentB64.value = '';
    overwrite.value = false;
    emit('imported');
    await loadSummary();
  } catch (e) {
    error.value = workspaceErrorMessage(e, '指数数据导入失败');
  } finally {
    busy.value = false;
  }
};

const reset = () => {
  plan.value = null;
  file.value = null;
  contentB64.value = '';
  overwrite.value = false;
  error.value = '';
};

watch(() => props.projectId, () => {
  reset();
  notice.value = '';
  summary.value = null;
  loadSummary();
});

onMounted(loadSummary);

// 工作台在别处刷新后可以调用它重新读现状
defineExpose({ reload: loadSummary });
</script>

<style scoped>
.index-panel {
  background: var(--jx-surface);
  border: 1px solid var(--jx-border);
  border-radius: 10px;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.panel-title-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.panel-title-row h2 { margin: 0 0 4px; font-size: 17px; color: var(--jx-text); }
.panel-title-row p, .error-text, .success-text { margin: 0; }

.index-status { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 10px; }
.index-card {
  border: 1px solid var(--jx-border); border-radius: 8px; padding: 10px 12px; font-size: 13px;
}
.index-card h3 { margin: 0 0 4px; font-size: 15px; color: var(--jx-text); }
.index-card h3 small { font-weight: 400; color: var(--jx-text-muted); font-size: 12px; margin-left: 6px; }
.index-card p { margin: 4px 0 0; }
.index-state { font-weight: 600; color: var(--jx-primary); }
.index-card[data-state="暂无真实数据"] .index-state { color: var(--jx-warning); font-weight: 500; }
.muted-text { color: var(--jx-text-muted); font-size: 12px; line-height: 1.6; }

.index-upload { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; }
.upload-btn { cursor: pointer; display: inline-flex; align-items: center; }
.upload-btn.disabled { opacity: 0.55; cursor: not-allowed; }
.upload-btn input[type="file"] { display: none; }

.index-preview {
  border: 1px solid var(--jx-border); border-radius: 8px; padding: 12px 14px;
  display: flex; flex-direction: column; gap: 10px; background: rgba(47, 111, 97, 0.03);
}
.file-facts { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; font-size: 13px; }
.index-type-pick select { padding: 3px 8px; }
.index-headline { margin: 0; font-size: 14px; color: var(--jx-text); font-weight: 600; }
.index-headline.is-blocked { color: var(--jx-warning); }
.index-warnings, .index-conflicts { margin: 0; padding-left: 18px; font-size: 12px; color: var(--jx-warning); line-height: 1.7; }
.index-conflicts { color: var(--jx-warning); }
.preview-table { border: 1px solid var(--jx-border); border-radius: 8px; overflow-x: auto; }
.preview-row {
  display: grid; grid-template-columns: minmax(160px, 1.4fr) repeat(v-bind(columnCount), minmax(90px, 1fr));
  gap: 8px; padding: 6px 12px; font-size: 12px; align-items: center;
  border-bottom: 1px solid var(--jx-border);
}
.preview-row.head { background: var(--jx-surface-muted); font-weight: 600; position: sticky; top: 0; }
.preview-row.unbound { color: #9b6a6a; }
.preview-row small { color: #b0736a; margin-left: 6px; }
.overwrite-pick { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--jx-warning); }
.index-actions { display: flex; gap: 10px; align-items: center; }
.primary-btn:disabled, .secondary-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.ghost-btn {
  background: transparent; border: 1px solid var(--jx-border); border-radius: 8px; color: var(--jx-primary);
  padding: 5px 12px; cursor: pointer; font-size: 12px;
}
.ghost-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.empty-block { color: var(--jx-text-muted); font-size: 13px; padding: 12px 0; }
.error-text { color: var(--jx-danger); font-size: 13px; }
.success-text { color: var(--jx-primary); font-size: 13px; }
</style>
