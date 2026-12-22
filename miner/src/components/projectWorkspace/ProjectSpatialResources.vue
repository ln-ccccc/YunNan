<template>
  <section class="spatial-resources-panel">
    <div class="panel-title-row">
      <div>
        <h2>项目空间资源</h2>
        <p class="muted-text">矿山边界和离线底图只作用于当前项目。</p>
      </div>
      <button class="primary-btn" type="button" :aria-expanded="open" :disabled="!canConfigure" @click="toggleOpen">
        {{ open ? '收起空间资源' : '配置空间资源' }}
      </button>
    </div>

    <Transition name="panel-reveal">
    <div v-if="open" class="resource-reveal"><div class="resource-reveal-inner">
      <div class="wizard-steps" aria-label="空间资源配置步骤">
        <span :class="{ active: wizardStep === 1, done: wizardStep > 1 }">1 基本信息</span>
        <span :class="{ active: wizardStep === 2, done: wizardStep > 2 }">2 导入矿山</span>
        <span :class="{ active: wizardStep === 3, done: wizardStep > 3 }">3 选择底图</span>
        <span :class="{ active: wizardStep === 4 }">4 处理进度</span>
      </div>

      <section v-if="wizardStep === 2" class="wizard-panel">
        <label class="file-input-label">
          选择矿山文件
          <input type="file" accept=".kml,.kmz,.geojson,.json" :disabled="busy || !canConfigure" @change="handleMineFile" />
        </label>
        <p class="muted-text">KML、GeoJSON 上限 50 MiB。KMZ 上限 44 MiB，限一个未加密的单图层 KML，解压后不超过 50 MiB。预览确认后会导入文件中的全部矿山。</p>
        <p v-if="mineFileName" class="selected-file">已选择：{{ mineFileName }}</p>

        <form v-if="minePreview" class="mapping-grid" @submit.prevent="importMine">
          <p>识别到 {{ minePreview.feature_count }} 座矿山，CRS：{{ minePreview.crs || '--' }}</p>
          <label v-for="target in mappingTargets" :key="target.key">
            {{ target.label }}
            <select v-model="mineFieldMapping[target.key]" :required="target.key === 'fid'" :disabled="busy || !canConfigure">
              <option value="">{{ target.key === 'fid' ? '请选择唯一 ID（必填）' : '不映射' }}</option>
              <option v-for="field in minePreview.field_names || []" :key="field" :value="field">
                {{ field }}
              </option>
            </select>
          </label>
          <button
            class="primary-btn"
            type="submit"
            :disabled="busy || !canConfigure || !mineFileContent"
          >
            {{ busy ? '导入中…' : '确认导入全部矿山' }}
          </button>
        </form>
      </section>

      <section v-else-if="wizardStep === 3" class="wizard-panel">
        <div v-if="spatial?.map_ready" class="action-row">
          <span class="muted-text">新底图激活前仍使用当前底图。</span>
          <button type="button" class="link-btn" :disabled="busy" @click="syncWizardStep()">取消更换</button>
        </div>
        <div class="action-row">
          <button class="secondary-btn" type="button" :disabled="busy || !canConfigure" @click="$emit('load-basemap-candidates')">
            刷新导入目录
          </button>
          <!-- 2026-12-01 完整闭环验收时自己踩到：已有矿山后向导停在「选择底图」，选错文件或矿山清单
               更新时界面上没有任何入口能重新导入，只能新建项目重做（底图、影像都要重传） -->
          <button class="secondary-btn" type="button" data-testid="replace-mines" :disabled="busy || !canConfigure" @click="replaceMineBoundary">
            更换矿山边界文件
          </button>
          <span class="muted-text">支持 TIF/TIFF、IMG、JPG/PNG（需同名世界文件+.prj）、ENVI(.dat+.hdr)，请连同同名辅助文件放入项目离线导入目录。</span>
        </div>
        <div class="action-row basemap-upload-row">
          <label class="primary-btn basemap-upload-btn" :class="{ disabled: busy || !canConfigure }">
            {{ uploadProgress ? `上传中 ${uploadProgress}` : '上传底图到导入目录' }}
            <input
              type="file"
              accept=".tif,.tiff,.img,.jpg,.jpeg,.png,.dat"
              :disabled="busy || !canConfigure || Boolean(uploadProgress)"
              @change="handleBasemapUpload"
            />
          </label>
          <span class="muted-text">也可直接把影像文件放入服务器 incoming/ 目录后点"刷新导入目录"。</span>
        </div>
        <p v-if="uploadError" class="error-text">{{ uploadError }}</p>

        <article v-if="latestTerminalJob" class="job-item">
          <p>上次任务：阶段 {{ formatSpatialStage(latestTerminalJob.stage) }} · 状态 {{ formatJobStatus(latestTerminalJob.status) }}</p>
          <p class="error-text">失败原因：{{ latestTerminalJob.error_message || '未提供' }}</p>
          <button
            class="secondary-btn"
            type="button"
            :disabled="busy || !canConfigure"
            @click="$emit('retry-job', latestTerminalJob.id)"
          >重试原任务</button>
        </article>

        <p v-if="!basemapCandidates.length" class="muted-text">暂无可用底图候选</p>
        <label v-for="item in pagedBasemapCandidates" :key="item.candidate" class="candidate-item">
          <input
            type="radio"
            name="basemap-candidate"
            :value="item.candidate"
            :checked="item.candidate === selectedBasemapCandidate"
            :disabled="busy || !canConfigure"
            @change="$emit('update:selected-basemap-candidate', item.candidate)"
          />
          <span>{{ item.filename || '未命名底图' }}（{{ item.type === 'tileset' ? '预切瓦片集' : formatFileSize(item.size_bytes) }}）</span>
          <small v-if="item.type === 'tileset'">XYZ 瓦片 · z{{ item.min_zoom }}-{{ item.max_zoom }} · {{ item.intersects_mines ? '与矿山范围相交' : '不相交' }}</small>
          <small v-else>{{ describeRasterCandidate(item) }}</small>
        </label>
        <div v-if="basemapCandidatePageCount > 1" class="pager-row">
          <button class="link-btn" type="button" :disabled="basemapCandidatePage <= 1" @click="basemapCandidatePage -= 1">上一页</button>
          <span class="muted-text">第 {{ basemapCandidatePage }} 页 / 共 {{ basemapCandidatePageCount }} 页（共 {{ basemapCandidates.length }} 个候选）</span>
          <button class="link-btn" type="button" :disabled="basemapCandidatePage >= basemapCandidatePageCount" @click="basemapCandidatePage += 1">下一页</button>
        </div>
        <button
          v-if="selectedCandidateType === 'tileset'"
          class="primary-btn"
          type="button"
          :disabled="busy || !canConfigure || !selectedBasemapCandidate"
          @click="registerTileset"
        >
          {{ busy ? '提交中…' : '直挂登记（跳过切片）' }}
        </button>
        <button
          v-else
          class="primary-btn"
          type="button"
          :disabled="busy || !canConfigure || !selectedBasemapCandidate"
          @click="registerBasemap"
        >
          {{ busy ? '提交中…' : '启动离线切片' }}
        </button>
      </section>

      <section v-else class="wizard-panel">
        <div v-if="spatial?.map_ready" class="action-row">
          <span class="success-text">矿山和底图均已激活，项目地图可用。</span>
          <button v-if="canConfigure && !runningJobs.length" class="secondary-btn" type="button"
            :disabled="busy" @click="replaceBasemap">更换底图</button>
        </div>
        <template v-if="visibleJobs.length">
          <article v-for="job in visibleJobs" :key="job.id" class="job-item">
            <p>阶段：{{ formatSpatialStage(job.stage) }} · 状态：{{ formatJobStatus(job.status) }}</p>
            <template v-if="isRunningJob(job)">
              <progress :value="progressValue(job.progress)" max="100"></progress>
              <span>{{ progressValue(job.progress).toFixed(1) }}%</span>
            </template>
            <p v-if="job.error_message" class="error-text">失败原因：{{ job.error_message }}</p>
            <div class="action-row">
              <button
                v-if="canRetryJob(job)"
                class="secondary-btn"
                type="button"
                :disabled="busy || !canConfigure"
                @click="$emit('retry-job', job.id)"
              >重试任务</button>
              <button
                v-if="canCancelJob(job)"
                class="ghost-btn"
                type="button"
                :disabled="busy || !canConfigure"
                @click="$emit('cancel-job', job.id)"
              >取消任务</button>
            </div>
          </article>
        </template>
        <p v-else-if="!spatial?.map_ready" class="muted-text">等待空间处理任务。</p>
      </section>

      <p v-if="displayError" class="error-text">{{ displayError }}</p>
    </div></div>
    </Transition>

    <section class="mine-list-panel">
      <div class="panel-title-row">
        <h3>历史底图</h3>
        <button
          class="link-btn"
          type="button"
          :disabled="retainedLoading"
          @click="$emit('load-retained-basemaps')"
        >{{ retainedLoading ? '加载中…' : '刷新历史底图' }}</button>
      </div>
      <p v-if="retainedError" class="error-text" role="alert">{{ retainedError }}</p>
      <p v-else-if="!retainedLoading && !retainedBasemaps.length" class="muted-text">暂无历史底图（更换底图时自动保留最近 2 个）</p>
      <div v-else class="mine-list">
        <article v-for="item in retainedBasemaps" :key="item.id" class="mine-item">
          <div>
            <strong>底图 v{{ item.version }}</strong>
            <small>状态：{{ formatSpatialResourceStatus(item.status) }} · 层级 {{ item.min_zoom }}-{{ item.max_zoom }}</small>
            <!-- 不可重激活的原因由后端判定（切片任务未成功结束 / 某缩放级别缺瓦片）：
                 置灰并说明，不让用户点了才知道不行 -->
            <small v-if="item.reactivatable === false" class="blocked-reason">
              不可重新激活：{{ item.reactivate_blocked_reason || '瓦片不完整' }}
            </small>
          </div>
          <button
            class="link-btn"
            type="button"
            :disabled="busy || !canConfigure || item.reactivatable === false"
            :title="item.reactivatable === false ? (item.reactivate_blocked_reason || '瓦片不完整，无法重激活') : '重新激活此底图'"
            @click="$emit('reactivate-basemap', item.id)"
          >重新激活</button>
        </article>
      </div>
    </section>

    <section v-if="mineOptions.length" class="mine-list-panel">
      <div class="panel-title-row">
        <h3>已绑定矿山</h3>
        <span class="muted-text">共 {{ mineOptions.length }} 座</span>
      </div>
      <div class="mine-list">
        <article v-for="item in pagedMineOptions" :key="item.fid" class="mine-item">
          <div>
            <strong>{{ item.name || `矿山 ${item.fid}` }}</strong>
            <small>{{ item.city || '未标注区域' }}</small>
          </div>
          <button
            class="link-btn"
            type="button"
            :disabled="!spatial?.map_ready"
            @click="$emit('open-map', Number(item.fid))"
          >定位地图</button>
        </article>
      </div>
      <div v-if="mineOptionPageCount > 1" class="pager-row">
        <button class="link-btn" type="button" :disabled="mineOptionPage <= 1" @click="mineOptionPage -= 1">上一页</button>
        <span class="muted-text">第 {{ mineOptionPage }} 页 / 共 {{ mineOptionPageCount }} 页（{{ mineOptions.length }} 座矿山）</span>
        <button class="link-btn" type="button" :disabled="mineOptionPage >= mineOptionPageCount" @click="mineOptionPage += 1">下一页</button>
      </div>
    </section>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue';
import { resolveSpatialWizardStep } from '../../projectWorkspace/projectWorkspaceViewModel.js';
import { exceedsChunkedUploadLimit } from '../../utils/basemapChunking.js';
import { formatJobStatus, formatSpatialResourceStatus, formatSpatialStage } from '../../utils/projectStatusLabels.js';

const MAX_MINE_FILE_BYTES = 50 * 1024 * 1024;
const mappingTargets = [
  { key: 'fid', label: '唯一 ID' },
  { key: 'name', label: '矿山名称' },
  { key: 'region', label: '区域' },
  { key: 'status', label: '状态' },
  { key: 'area', label: '面积' },
];

const props = defineProps({
  spatial: {
    type: Object,
    default: null,
  },
  mineOptions: {
    type: Array,
    default: () => [],
  },
  canConfigure: {
    type: Boolean,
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
  minePreview: {
    type: Object,
    default: null,
  },
  retainedBasemaps: {
    type: Array,
    default: () => [],
  },
  retainedError: String,
  retainedLoading: {
    type: Boolean,
    default: false,
  },
  basemapCandidates: {
    type: Array,
    default: () => [],
  },
  selectedBasemapCandidate: {
    type: String,
    default: '',
  },
  open: {
    type: Boolean,
    default: false,
  },
});

const emit = defineEmits([
  'update:open',
  'preview-mine',
  'clear-mine-preview',
  'import-mine',
  'load-basemap-candidates',
  'register-basemap',
  'register-tileset',
  'retry-job',
  'cancel-job',
  'update:selected-basemap-candidate',
  'open-map',
  'load-retained-basemaps',
  'reactivate-basemap',
  'upload-basemap',
]);

const uploadProgress = ref('');
const uploadError = ref('');

// 导入目录里的底图候选与已绑定矿山可能有几百条（全省 KML 一次导入 565 座），
// 整列渲染既长又难找——两个列表都按 7 条一页翻页；列表刷新后回第一页
const LIST_PAGE_SIZE = 7;
const basemapCandidatePage = ref(1);
const mineOptionPage = ref(1);
const basemapCandidatePageCount = computed(() => Math.max(1, Math.ceil((props.basemapCandidates || []).length / LIST_PAGE_SIZE)));
const mineOptionPageCount = computed(() => Math.max(1, Math.ceil((props.mineOptions || []).length / LIST_PAGE_SIZE)));
const pagedBasemapCandidates = computed(() => (props.basemapCandidates || []).slice(
  (basemapCandidatePage.value - 1) * LIST_PAGE_SIZE,
  basemapCandidatePage.value * LIST_PAGE_SIZE,
));
const pagedMineOptions = computed(() => (props.mineOptions || []).slice(
  (mineOptionPage.value - 1) * LIST_PAGE_SIZE,
  mineOptionPage.value * LIST_PAGE_SIZE,
));
watch(
  () => [props.basemapCandidates, props.mineOptions],
  () => {
    basemapCandidatePage.value = 1;
    mineOptionPage.value = 1;
  },
);

watch(
  () => props.selectedBasemapCandidate,
  (candidate) => {
    const index = (props.basemapCandidates || []).findIndex((item) => item.candidate === candidate);
    if (index >= 0) basemapCandidatePage.value = Math.floor(index / LIST_PAGE_SIZE) + 1;
  },
);

// 底图网页上传（2026-10-31）：文件交给父组件（ProjectWorkspace.uploadBasemap
// 按大小自动分流：>64MB 分片续传 / 其余单发流式），均落盘 incoming/；成功后
// 父组件会刷新候选列表并自动选中。
// 入口只拦分片通道总上限（100GB，2026-11-01 后续项①——15GB 单发上限由分流
// 保证：>64MB 全部走分片，单发只可能收到 64MB 以内的文件）
function handleBasemapUpload(event) {
  const file = event.target.files?.[0];
  event.target.value = '';
  if (!file) return;
  uploadError.value = '';
  if (exceedsChunkedUploadLimit(file.size)) {
    uploadError.value = `底图文件 ${(file.size / 1073741824).toFixed(1)}GB 超过分片上传上限 100GB——更大的底图请直接放入服务器 incoming/ 目录，然后点"刷新导入目录"选择（无需上传）。`;
    return;
  }
  uploadProgress.value = '0%';
  emit('upload-basemap', {
    file,
    onProgress: (percent) => { uploadProgress.value = `${percent}%`; },
    onDone: () => { uploadProgress.value = ''; },
  });
}

const wizardStep = ref(2);
let readRevision = 0;
const mineFileName = ref('');
const mineFileContent = ref('');
const localError = ref('');
const mineFieldMapping = ref(createEmptyMapping());

const spatialJobs = computed(() => Array.isArray(props.spatial?.jobs) ? props.spatial.jobs : []);
const runningJobs = computed(() => spatialJobs.value.filter(isRunningJob));
const visibleJobs = computed(() => {
  if (!props.spatial?.map_ready) return spatialJobs.value;
  if (runningJobs.value.length) return runningJobs.value;
  const latest = spatialJobs.value[0];
  return latest && canRetryJob(latest) ? [latest] : [];
});
const latestTerminalJob = computed(() => (
  spatialJobs.value.find((job) => ['failed', 'cancelled'].includes(job?.status)) || null
));
const displayError = computed(() => localError.value || props.error);

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) syncWizardStep({ refreshCandidates: true });
  },
  { immediate: true },
);

watch(
  () => props.spatial,
  () => {
    if (props.open) syncWizardStep();
  },
);

watch(
  () => props.minePreview,
  (preview) => {
    if (!preview) return;
    mineFieldMapping.value = Object.fromEntries(
      mappingTargets.map(({ key }) => [key, preview.suggested_mapping?.[key] ?? '']),
    );
  },
  { immediate: true },
);

function createEmptyMapping() {
  return { fid: '', name: '', region: '', status: '', area: '' };
}

function toggleOpen() {
  emit('update:open', !props.open);
}

function replaceBasemap() {
  if (props.busy || !props.canConfigure || runningJobs.value.length) return;
  wizardStep.value = 3;
  emit('load-basemap-candidates');
}

function replaceMineBoundary() {
  // 回到「导入矿山」重新导入：导入会替换本项目的全部矿山，所以先说明后果
  const ok = window.confirm(
    '将用新的文件替换本项目的全部矿山。已上传的底图和影像保留；已有解译成果按矿山编号保留，编号对不上的不再出现在项目里。确定更换吗？',
  );
  if (ok) wizardStep.value = 2;
}

function syncWizardStep({ refreshCandidates = false } = {}) {
  const nextStep = resolveSpatialWizardStep(props.spatial);
  const changedStep = wizardStep.value !== nextStep;
  wizardStep.value = nextStep;
  if (nextStep === 3 && (refreshCandidates || changedStep)) {
    emit('load-basemap-candidates');
  }
}

// KMZ 通过既有 JSON 接口传输，Base64 后仍须低于 BFF 的 60 MiB 限制。
function readKmz(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(',') + 1));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

async function handleMineFile(event) {
  const file = event?.target?.files?.[0];
  if (!file) return;

  const revision = ++readRevision;
  emit('clear-mine-preview');
  localError.value = '';
  mineFileName.value = '';
  mineFileContent.value = '';

  const kmz = /\.kmz$/i.test(file.name);
  if (file.size > (kmz ? 44 * 1024 * 1024 : MAX_MINE_FILE_BYTES)) {
    localError.value = kmz ? 'KMZ 原包不能超过 44 MiB' : '矿山文件不能超过 50 MiB';
    event.target.value = '';
    return;
  }

  try {
    const content = await (kmz ? readKmz(file) : file.text());
    if (revision !== readRevision) return;
    mineFileName.value = file.name;
    mineFileContent.value = content;
    emit('preview-mine', {
      filename: mineFileName.value,
      content: mineFileContent.value,
    });
  } catch (error) {
    if (revision !== readRevision) return;
    localError.value = error?.message || '矿山文件读取失败，请重新选择文件';
  }
}

function importMine() {
  if (!mineFieldMapping.value.fid || props.busy || !props.canConfigure || !mineFileContent.value) return;
  emit('import-mine', {
    filename: mineFileName.value,
    content: mineFileContent.value,
    field_mapping: { ...mineFieldMapping.value },
  });
}

function registerBasemap() {
  // 切片层级不在这里指定：由服务端按影像原生分辨率切到够用为止
  //（2026-12-01 前这里写死切到 15 级，高清底图的清晰度被直接丢掉）
  emit('register-basemap', {
    candidate: props.selectedBasemapCandidate,
  });
}

// 底图候选给用户看的说明：分辨率比坐标系名称更能说明“这张图清不清楚”
function describeRasterCandidate(item) {
  const parts = [item.intersects_mines ? '与矿山范围相交' : '与矿山范围不相交'];
  if (item.ground_resolution_m) {
    const resolution = item.ground_resolution_m >= 10 ? Math.round(item.ground_resolution_m) : item.ground_resolution_m;
    parts.push(`约 ${resolution} 米/像素`);
    if (item.ground_resolution_m > 3) parts.push('分辨率偏粗，地图放大后会发虚');
  } else if (item.crs) {
    parts.push(item.crs);
  }
  return parts.join(' · ');
}

// 瓦片集直挂（2026-11-01 后续项③）：预切瓦片包跳过切片直接激活
function registerTileset() {
  emit('register-tileset', { candidate: props.selectedBasemapCandidate });
}

// 选中候选的类型：tileset（直挂）或 raster（切片）——驱动按钮文案切换
const selectedCandidateType = computed(() => {
  const selected = props.basemapCandidates?.find(
    (item) => item.candidate === props.selectedBasemapCandidate,
  );
  return selected?.type || 'raster';
});

function isRunningJob(job) {
  return ['queued', 'running'].includes(job?.status);
}

function canRetryJob(job) {
  return ['failed', 'cancelled'].includes(job?.status);
}

function canCancelJob(job) {
  return isRunningJob(job);
}

function progressValue(value) {
  const normalized = Number(value || 0);
  return Math.min(100, Math.max(0, Number.isFinite(normalized) ? normalized : 0));
}

function formatFileSize(value) {
  const bytes = Number(value || 0);
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(2)} MB`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}
</script>

<style scoped>
.spatial-resources-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px;
  border: 1px solid var(--jx-border);
  border-radius: 18px;
  background: var(--jx-surface);
  box-shadow: 0 12px 30px rgba(31, 66, 61, 0.08);
}

.basemap-upload-row {
  margin-top: 10px;
  align-items: center;
}

.basemap-upload-btn {
  display: inline-flex;
  align-items: center;
  padding: 8px 16px;
  cursor: pointer;
}

.basemap-upload-btn input[type='file'] {
  display: none;
}

.basemap-upload-btn.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.panel-title-row,
.action-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.action-row {
  flex-wrap: wrap;
}

.panel-title-row {
  justify-content: space-between;
}

.panel-title-row h2,
.panel-title-row h3,
.panel-title-row p {
  margin: 0;
}

.blocked-reason {
  color: var(--jx-warning);
}

.muted-text {
  color: var(--jx-text-muted);
}

.wizard-steps {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.wizard-steps span {
  padding: 10px;
  border-radius: 10px;
  background: var(--jx-surface-muted);
  color: var(--jx-text-muted);
  text-align: center;
}

.wizard-steps span.active,
.wizard-steps span.done {
  background: var(--jx-selected);
  color: var(--jx-primary);
}

.wizard-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--jx-border);
  border-radius: 14px;
  background: var(--jx-surface);
}

.file-input-label {
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-weight: 600;
}

.selected-file {
  margin: 0;
  color: var(--jx-primary);
}

.mapping-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.mapping-grid > p,
.mapping-grid > button {
  grid-column: 1 / -1;
}

.mapping-grid label {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.candidate-item {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
  padding: 10px;
  border-radius: 10px;
  background: var(--jx-surface);
}

.candidate-item input {
  width: auto;
}

.job-item {
  padding: 12px;
  border-radius: 12px;
  border: 1px solid var(--jx-border);
  background: var(--jx-surface);
}

.job-item p {
  margin: 0 0 8px;
}

progress {
  width: 100%;
}

.mine-list-panel {
  padding-top: 14px;
  border-top: 1px solid var(--jx-border);
}

.mine-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: min(60vh, 640px);
  margin-top: 12px;
  overflow-y: auto;
  padding-right: 6px;
  scrollbar-gutter: stable;
}

.mine-item {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  align-items: center;
  padding: 12px;
  border: 1px solid var(--jx-border);
  border-radius: 12px;
  background: var(--jx-surface);
}

.mine-item div {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.pager-row {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
}

input,
select,
button {
  font: inherit;
}

input,
select {
  box-sizing: border-box;
  border: 1px solid var(--jx-border);
  border-radius: 12px;
  padding: 10px 12px;
  background: var(--jx-surface);
  color: var(--jx-text);
}

button {
  padding: 10px 14px;
  border-radius: 12px;
  cursor: pointer;
}

.primary-btn {
  border: none;
  background: var(--jx-primary);
  color: var(--jx-primary-ink);
}

.primary-btn:disabled,
.secondary-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.secondary-btn {
  border: 1px solid var(--jx-border);
  background: var(--jx-selected);
  color: var(--jx-primary);
}

.ghost-btn,
.link-btn {
  border: none;
  background: transparent;
  color: var(--jx-primary);
}

/* 禁用态要看得出来（2026-11-24 浏览器验收）：全局对 button:disabled 只设了鼠标指针，
   文字链接按钮禁用后与可用态同色——"不可重新激活"的底图、"地图未就绪"时的定位等
   只能靠点不动来发现 */
.link-btn:disabled,
.ghost-btn:disabled {
  color: #9fb3ae;
  cursor: not-allowed;
}

.success-text {
  color: var(--jx-primary);
  font-weight: 600;
}

.error-text {
  color: var(--jx-danger);
  margin: 0;
}

@media (max-width: 700px) {
  .panel-title-row,
  .action-row,
  .mine-item {
    align-items: flex-start;
    flex-direction: column;
  }

  .wizard-steps,
  .mapping-grid,
  .candidate-item {
    grid-template-columns: 1fr;
  }
}
</style>
