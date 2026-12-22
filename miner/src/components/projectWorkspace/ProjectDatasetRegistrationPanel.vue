<template>
  <section class="dataset-panel">
    <div class="panel-title-row">
      <div>
        <h2>登记推理影像</h2>
        <p class="muted-text">上传本项目的遥感影像并填写年份，登记后即可在“智能解译”中使用。</p>
      </div>
    </div>

    <!-- 2026-12-01 使用人视角审视：原先要求用户先把文件拷到服务器目录、再手填 incoming/xxx.tif，
         业务人员不找 IT 走不下去。上传与“从导入目录选择”是主入口，手填路径收进高级选项。 -->
    <div class="imagery-source">
      <label class="primary-btn upload-btn" :class="{ disabled }">
        {{ uploading ? `上传中 ${progressText}` : '上传影像文件' }}
        <input
          type="file"
          accept=".tif,.tiff,.img,.jp2"
          :disabled="disabled"
          @change="handleFile"
        />
      </label>
      <span class="muted-text">TIF/TIFF 影像；大文件自动分片上传，网络中断后重新选择同一文件即可续传。</span>
      <label class="pick-existing">
        <span class="muted-text">或选择服务器导入目录中已有的影像</span>
        <select :value="pickedKey" :disabled="disabled" @change="handlePick">
          <option value="">请选择</option>
          <option v-for="item in pickableFiles" :key="item.candidate" :value="item.candidate">
            {{ item.filename }}
          </option>
        </select>
      </label>
      <button class="ghost-btn" type="button" :disabled="disabled" @click="$emit('load-candidates')">
        刷新列表
      </button>
    </div>

    <div v-if="storageKey && selectedFile" class="file-facts" :data-level="imagery.level">
      <strong>{{ selectedFile.filename }}</strong>
      <span v-if="factsLine">{{ factsLine }}</span>
      <span>{{ imagery.note }}</span>
      <span :class="imagery.coverageOk ? 'ok-text' : 'warn-text'">{{ imagery.coverageText }}</span>
    </div>
    <p v-else-if="storageKey" class="muted-text">
      已选择 {{ storageKey }}（暂未读取到影像信息，可点“刷新列表”）
    </p>

    <form class="dataset-form" @submit.prevent="submit">
      <label>
        显示名称
        <input v-model.trim="form.display_name" required placeholder="例如：2024 年春季影像" />
      </label>
      <label>
        关联矿山
        <select v-model="form.mine_fid">
          <option value="">关联全部矿山／不指定</option>
          <option v-for="mine in mineOptions" :key="mine.fid" :value="String(mine.fid)">
            {{ mine.name || `矿山 ${mine.fid}` }}
          </option>
        </select>
      </label>
      <label>
        开始年份
        <input v-model.number="form.year_start" type="number" min="1900" max="9999" placeholder="开始年份" />
      </label>
      <label>
        结束年份
        <input v-model.number="form.year_end" type="number" min="1900" max="9999" placeholder="结束年份" />
      </label>
      <details class="full-width advanced">
        <summary>高级选项（一般不用填）</summary>
        <label class="full-width">
          存储路径（服务器导入目录下的相对路径）
          <input v-model.trim="form.storage_key" placeholder="incoming/2024-spring.tif" />
        </label>
        <label class="full-width">
          切片参数（JSON，留空使用默认值）
          <textarea v-model.trim="form.slice_config_text" placeholder='例如：{"slice_size":1024,"padding":64}'></textarea>
        </label>
      </details>
      <div class="form-actions full-width">
        <button class="primary-btn" type="submit" :disabled="disabled || !projectId || !storageKey">
          {{ busy ? '登记中…' : '登记影像' }}
        </button>
      </div>
    </form>

    <p v-if="successNotice" class="success-text">{{ successNotice }}</p>
    <p v-if="localError || error" class="error-text">{{ localError || error }}</p>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue';

import { isSafeIncomingTiffStorageKey } from '../../projectWorkspace/projectWorkspaceHelpers.js';
import {
  describeIncomingImagery,
  fileExtension,
  isImageryCandidate,
  yearFromFilename,
} from '../../projectWorkspace/incomingImagery.js';

const props = defineProps({
  projectId: {
    type: [Number, String],
    default: null,
  },
  mineOptions: {
    type: Array,
    default: () => [],
  },
  busy: {
    type: Boolean,
    default: false,
  },
  error: {
    type: String,
    default: '',
  },
  // 服务器导入目录里的文件（与底图候选同一接口）；已登记的不再出现在下拉里
  incomingFiles: {
    type: Array,
    default: () => [],
  },
  registeredKeys: {
    type: Array,
    default: () => [],
  },
  successNotice: {
    type: String,
    default: '',
  },
  // 由工作台提供：把文件传到服务器导入目录，返回 { candidate, filename }；失败时抛出带中文原因的 Error
  uploadImagery: {
    type: Function,
    default: null,
  },
});

const emit = defineEmits(['register-dataset', 'load-candidates']);

const form = reactive(createEmptyForm());
const localError = ref('');
const pickedKey = ref('');
const uploading = ref(false);
const progressText = ref('');

const storageKey = computed(() => normalizeStorageKey(form.storage_key));
const disabled = computed(() => props.busy || uploading.value);
const pickableFiles = computed(() => (props.incomingFiles || [])
  .filter(isImageryCandidate)
  .filter((item) => !(props.registeredKeys || []).includes(item.candidate)));
const selectedFile = computed(() => (props.incomingFiles || [])
  .find((item) => item.candidate === storageKey.value) || null);
const imagery = computed(() => describeIncomingImagery(selectedFile.value));
const factsLine = computed(() => [
  imagery.value.sizeText,
  imagery.value.pixelText,
  imagery.value.resolutionM ? `约 ${imagery.value.resolutionM} 米/像素` : '',
].filter(Boolean).join(' · '));

watch(
  () => props.projectId,
  () => {
    resetForm();
    localError.value = '';
    emit('load-candidates');
  },
);

onMounted(() => emit('load-candidates'));

function createEmptyForm() {
  return {
    display_name: '',
    storage_key: '',
    source_format: 'tif',
    mine_fid: '',
    year_start: '',
    year_end: '',
    slice_config_text: '',
  };
}

function resetForm() {
  Object.assign(form, createEmptyForm());
  pickedKey.value = '';
  progressText.value = '';
}

async function handleFile(event) {
  const file = event?.target?.files?.[0];
  event.target.value = '';
  if (!file) return;
  if (typeof props.uploadImagery !== 'function') {
    localError.value = '当前环境不支持网页上传，请从导入目录选择或联系管理员放入服务器目录';
    return;
  }
  localError.value = '';
  uploading.value = true;
  progressText.value = '0%';
  try {
    const uploaded = await props.uploadImagery(file, (percent) => {
      progressText.value = `${percent}%`;
    });
    applySource(`incoming/${uploaded?.filename || file.name}`, file.name);
    emit('load-candidates');
  } catch (error) {
    localError.value = error?.message || '影像上传失败，请稍后重试';
  } finally {
    uploading.value = false;
  }
}

function handlePick(event) {
  const key = event.target.value;
  pickedKey.value = key;
  localError.value = '';
  if (!key) return;
  applySource(key, key.split('/').pop());
}

// 选定一个文件后自动填名称、格式，文件名里有唯一年份时顺带填年份
function applySource(key, filename) {
  form.storage_key = key;
  form.source_format = fileExtension(filename) || 'tif';
  if (!form.display_name) {
    form.display_name = filename.replace(/\.[a-z0-9]+$/i, '');
  }
  const year = yearFromFilename(filename);
  if (year && !form.year_start && !form.year_end) {
    form.year_start = year;
    form.year_end = year;
  }
}

function submit() {
  localError.value = '';
  if (!storageKey.value) {
    localError.value = '请先上传影像文件，或从导入目录选择一个';
    return;
  }
  if (!isSafeIncomingTiffStorageKey(storageKey.value)) {
    localError.value = '影像必须位于服务器导入目录（incoming）下，格式为 tif/tiff/img/jp2';
    return;
  }
  if (!String(form.display_name || '').trim()) {
    localError.value = '请填写显示名称';
    return;
  }
  if (!normalizeInteger(form.year_start)) {
    localError.value = '请填写影像的开始年份（两期对比按年份匹配）';
    return;
  }
  const sliceConfig = parseSliceConfig(form.slice_config_text);
  if (sliceConfig === null) return;

  emit('register-dataset', {
    display_name: String(form.display_name || '').trim(),
    dataset_kind: 'imagery',
    storage_key: storageKey.value,
    source_format: String(form.source_format || '').trim() || null,
    mine_fid: normalizeInteger(form.mine_fid),
    year_start: normalizeInteger(form.year_start),
    year_end: normalizeInteger(form.year_end),
    slice_config_json: sliceConfig,
  });
}

function normalizeStorageKey(value) {
  return String(value || '').trim().replaceAll('\\', '/');
}

function parseSliceConfig(value) {
  if (!value) return {};
  try {
    const parsed = JSON.parse(value);
    if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
      throw new Error('not an object');
    }
    return parsed;
  } catch (_) {
    localError.value = '切片参数必须是 JSON 对象。';
    return null;
  }
}

function normalizeInteger(value) {
  if (value === '' || value === null || value === undefined) return null;
  const parsed = Number(value);
  return Number.isInteger(parsed) ? parsed : null;
}
</script>

<style scoped>
.dataset-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.panel-title-row h2,
.panel-title-row p,
.error-text,
.success-text {
  margin: 0;
}

.imagery-source {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
}

.upload-btn {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
}

.upload-btn.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.upload-btn input[type="file"] {
  display: none;
}

.pick-existing {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
}

.pick-existing select {
  width: auto;
  min-width: 260px;
}

.ghost-btn {
  border: 1px solid var(--jx-border);
  border-radius: 10px;
  padding: 7px 11px;
  background: transparent;
  color: var(--jx-primary);
  cursor: pointer;
}

.ghost-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

/* 文件说明：清晰度分档用左侧色条区分，粗分辨率的影像在登记前就提醒 */
.file-facts {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-left: 4px solid #2f7a68;
  border-radius: 8px;
  background: rgba(47, 122, 104, 0.07);
  font-size: 13px;
}

.file-facts[data-level="medium"] { border-left-color: #b8860b; background: rgba(184, 134, 11, 0.08); }
.file-facts[data-level="coarse"],
.file-facts[data-level="unknown"] { border-left-color: #b43c2f; background: rgba(180, 60, 47, 0.07); }

.ok-text { color: var(--jx-primary); }
.warn-text { color: var(--jx-danger); }

.dataset-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.dataset-form label {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.advanced {
  padding: 8px 12px;
  border: 1px dashed rgba(35, 86, 78, 0.25);
  border-radius: 10px;
}

.advanced[open] {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.advanced[open] summary {
  grid-column: 1 / -1;
}

.advanced label {
  grid-column: 1 / -1;
}

.advanced summary {
  cursor: pointer;
  color: var(--jx-text-muted);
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
  min-height: 70px;
  resize: vertical;
}

.form-actions {
  display: flex;
}

.primary-btn {
  border: none;
  border-radius: 10px;
  padding: 8px 12px;
  background: var(--jx-primary);
  color: var(--jx-primary-ink);
  cursor: pointer;
}

.primary-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.muted-text {
  color: var(--jx-text-muted);
}

.error-text {
  color: var(--jx-danger);
}

.success-text {
  color: var(--jx-primary);
}

@media (max-width: 720px) {
  .pick-existing select {
    min-width: 0;
    width: 100%;
  }

  .dataset-form,
  .advanced[open] {
    grid-template-columns: 1fr;
  }
}
</style>
