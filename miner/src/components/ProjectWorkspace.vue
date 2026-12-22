<template>
  <div class="workspace-page">
    <header class="workspace-header">
      <h1>项目工作台</h1>
      <div class="workspace-header-actions">
        <button type="button" class="secondary-btn" :aria-expanded="showStats" @click="showStats = !showStats">
          {{ showStats ? '收起统计' : '全部项目统计' }}
        </button>
        <button type="button" class="primary-btn" @click="startCreateProject">新建项目</button>
      </div>
    </header>

    <StatsOverviewPanel v-if="showStats" ref="statsPanelRef" class="workspace-stats" />

    <section class="workspace-layout">
      <ProjectSelector
        :items="projects"
        :selected-id="currentProjectId"
        :filters="filters"
        :loading="listSlice.loading"
        :error="listSlice.error"
        v-model:checked-ids="checkedProjectIds"
        @select="selectProject"
        @update:filters="updateFilters"
        @reset="resetFilters"
        @refresh="loadProjects(currentProjectId)"
        @batch-archive="batchArchiveProjects"
        @batch-delete="batchDeleteProjectsWithConfirm"
        @open-trash="openTrash"
      />

      <main ref="projectMain" class="project-main">
        <ProjectForm
          v-if="showProjectForm"
          :model="projectForm"
          :editing="Boolean(editingProjectId)"
          :busy="savingProject"
          :error="formError"
          @submit="submitProjectForm"
          @cancel="cancelProjectForm"
        />

        <template v-if="currentProjectId">
          <nav class="detail-anchor-nav" aria-label="项目详情">
            <button v-for="anchor in DETAIL_ANCHORS" :key="anchor.id" type="button" :aria-pressed="activePanel === anchor.id" @click="showPanel(anchor.id)">
              {{ anchor.label }}
            </button>
          </nav>
          <ProjectOverviewPanel
            v-show="activePanel === 'project-overview'"
            id="project-overview"
            :overview="overview"
            :loading="slices.overview.loading"
            :busy="projectOperationBusy"
            :error="slices.overview.error"
            @edit="startEditProject"
            @refresh="refreshCurrent(INVALIDATION.project)"
            @archive="archiveProject"
            @restore="restoreProject"
            @delete="deleteProjectWithConfirm"
            @open-map="openMap"
            @start-inference="startInference"
            @run-action="runNextAction"
          />

          <ProjectSpatialResources
            v-show="activePanel === 'spatial-resources'"
            id="spatial-resources"
            :key="`spatial-${currentProjectId}`"
            v-model:open="spatialUi.open"
            v-model:selected-basemap-candidate="spatialUi.selectedBasemapCandidate"
            :spatial="slices.spatial.data"
            :mine-options="mineOptions"
            :can-configure="overview?.capabilities?.can_configure_spatial === true"
            :busy="spatialUi.busy || slices.spatial.loading"
            :error="spatialUi.error || slices.spatial.error"
            :mine-preview="spatialUi.minePreview"
            :retained-basemaps="retainedBasemaps"
            :retained-loading="retainedBasemapsLoading"
            :retained-error="retainedError"
            @load-retained-basemaps="loadRetainedBasemaps"
            @reactivate-basemap="reactivateBasemap"
        :basemap-candidates="spatialUi.basemapCandidates"
            @preview-mine="previewMineVector"
            @clear-mine-preview="clearMinePreview"
            @import-mine="importMineVector"
            @load-basemap-candidates="loadBasemapCandidates"
            @upload-basemap="uploadBasemap"
            @register-basemap="registerBasemap"
            @register-tileset="registerTileset"
            @retry-job="retrySpatialJob"
            @cancel-job="cancelSpatialJob"
            @open-map="openMap"
          />

          <ProjectDatasetRegistrationPanel
            v-if="visited.has('dataset-registration')"
            v-show="activePanel === 'dataset-registration'"
            id="dataset-registration"
            :key="`dataset-${currentProjectId}-${datasetFormResetKey}`"
            :project-id="currentProjectId"
            :mine-options="mineOptions"
            :busy="savingDataset"
            :error="datasetError"
            :incoming-files="incomingFiles"
            :registered-keys="registeredDatasetKeys"
            :success-notice="datasetNotice"
            :upload-imagery="uploadImagery"
            @register-dataset="registerDataset"
            @load-candidates="loadIncomingFiles"
          />

          <ProjectIndexImportPanel
            v-if="visited.has('index-import')"
            v-show="activePanel === 'index-import'"
            id="index-import"
            :key="`indices-${currentProjectId}`"
            :project-id="currentProjectId"
            @imported="refreshCurrent(INVALIDATION.dataset)"
          />

          <ProjectAssetsPanel
            v-show="activePanel === 'project-assets'"
            id="project-assets"
            :items="assetItems"
            :loading="slices.assets.loading"
            :error="slices.assets.error"
            :filters="assetFilters"
            @update:filters="updateAssetFilters"
            @refresh="refreshCurrent(['assets'])"
            @configure-spatial="openSpatialResources"
          />

          <ProjectActivityPanel
            v-show="activePanel === 'project-activity'"
            id="project-activity"
            :items="activityItems"
            :loading="slices.activity.loading"
            :error="slices.activity.error"
            @refresh="refreshCurrent(['activity'])"
          />

          <ProjectExportSnapshotPanel
            v-show="activePanel === 'project-export'"
            id="project-export"
            :exports="exportItems"
            :snapshots="snapshotItems"
            :capabilities="overview?.capabilities || {}"
            :loading="slices.exports.loading || slices.snapshots.loading"
            :busy="projectOperationBusy"
            :error="slices.exports.error || slices.snapshots.error"
            @create-export="createExport"
            @create-snapshot="createSnapshot"
            @restore-snapshot="restoreSnapshot"
            @download-export="downloadExport"
            @download-snapshot="downloadSnapshot"
          />

          <ProjectArchivePanel
            v-show="activePanel === 'project-archive'"
            id="project-archive"
            :project-id="currentProjectId"
            :assets="assetItems"
            :backups="snapshotItems"
            :activities="activityItems"
            :loading="slices.assets.loading || slices.snapshots.loading || slices.activity.loading"
            :error="slices.assets.error || slices.snapshots.error || slices.activity.error"
            :busy="projectOperationBusy"
            @import-snapshot="importSnapshot"
          />

          <ParcelPanel
            v-if="visited.has('parcel-panel')"
            v-show="activePanel === 'parcel-panel'"
            id="parcel-panel"
            :project-id="currentProjectId"
            @locate-mine="locateMine"
          />
        </template>

        <section v-else-if="listSlice.loading" class="panel empty-detail">
          <h2>项目加载中</h2>
          <p>正在读取项目列表。</p>
        </section>
        <section v-else class="panel empty-detail">
          <h2>暂无项目详情</h2>
          <p>先创建项目，或者从左侧选择一个已有项目。</p>
        </section>
      </main>
    </section>

    <ProjectTrashPanel
      v-model:open="trashUi.open"
      :items="trashUi.items"
      :count="trashUi.count"
      :loading="trashUi.loading"
      :error="trashUi.error"
      :busy="trashUi.busyId !== null"
      @refresh="loadTrash"
      @restore="restoreFromTrash"
      @purge="purgeFromTrash"
    />
  </div>
</template>

<script setup>
import axios from 'axios';
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';

import StatsOverviewPanel from './StatsOverviewPanel.vue';
import ProjectActivityPanel from './projectWorkspace/ProjectActivityPanel.vue';
import ProjectAssetsPanel from './projectWorkspace/ProjectAssetsPanel.vue';
import ProjectDatasetRegistrationPanel from './projectWorkspace/ProjectDatasetRegistrationPanel.vue';
import ProjectExportSnapshotPanel from './projectWorkspace/ProjectExportSnapshotPanel.vue';
import ProjectIndexImportPanel from './projectWorkspace/ProjectIndexImportPanel.vue';
import ProjectArchivePanel from './projectWorkspace/ProjectArchivePanel.vue';
import ParcelPanel from './projectWorkspace/ParcelPanel.vue';
import ProjectForm from './projectWorkspace/ProjectForm.vue';
import ProjectOverviewPanel from './projectWorkspace/ProjectOverviewPanel.vue';
import ProjectSelector from './projectWorkspace/ProjectSelector.vue';
import ProjectSpatialResources from './projectWorkspace/ProjectSpatialResources.vue';
import ProjectTrashPanel from './projectWorkspace/ProjectTrashPanel.vue';
import { createProjectWorkspaceApi } from '../projectWorkspace/projectWorkspaceApi.js';
import { exportOutcomePendingMessage, isExportOutcomeUncertain } from '../projectWorkspace/exportRequestFeedback.js';
import { workspaceErrorMessage } from '../projectWorkspace/requestErrorMessage.js';
import { basemapUploadFailureMessage } from '../projectWorkspace/spatialUploadFeedback.js';
import { shouldUseChunkedUpload } from '../utils/basemapChunking.js';
import { saveBlobAsFile } from '../utils/blobDownload.js';
import { actionTarget, createSelectionGate, createSlice, INVALIDATION } from '../projectWorkspace/projectWorkspaceViewModel.js';
import { getSelectedProjectId, setSelectedProjectId } from '../services/projectSelectionStore.js';

const props = defineProps({ requestedProjectId: Number });
const emit = defineEmits(['open-map']);
const rawMinerApiBase = import.meta.env.VITE_MINER_API_BASE_URL;
const minerApiBase = rawMinerApiBase ? String(rawMinerApiBase).replace(/\/$/, '') : '';
const api = createProjectWorkspaceApi({
  baseUrl: minerApiBase,
});
const selectionGate = createSelectionGate();
const listGate = createSelectionGate();
const minePreviewGate = createSelectionGate();
const spatialMutationGate = createSelectionGate();
const datasetMutationGate = createSelectionGate();
const projectOperationGate = createSelectionGate();
const projectFormGate = createSelectionGate();

const filters = ref({ name: '', region: '', status: '', monitorYear: '' });
const statsPanelRef = ref(null);
const showStats = ref(false);
const checkedProjectIds = ref([]);
const assetFilters = ref({ type: '', status: '' });
const currentProjectId = ref(null);
const listSlice = reactive(createSlice());
const slices = reactive({
  overview: createSlice(),
  assets: createSlice(),
  spatial: createSlice(),
  activity: createSlice(),
  exports: createSlice(),
  snapshots: createSlice(),
  mineOptions: createSlice(),
});
const spatialUi = reactive({
  open: false,
  busy: false,
  error: '',
  minePreview: null,
  basemapCandidates: [],
  selectedBasemapCandidate: '',
});
const showProjectForm = ref(false);
const editingProjectId = ref(null);
const savingProject = ref(false);
const savingDataset = ref(false);
const datasetFormResetKey = ref(0);
const projectOperationBusy = ref(false);
const formError = ref('');
const datasetError = ref('');
// 影像登记成功后的反馈（2026-12-01：此前登记成功后表单直接清空，用户不知道成没成）
const datasetNotice = ref('');
// 服务器导入目录里的文件清单（登记表单的“从导入目录选择”与上传后的影像说明用）
const incomingFiles = ref([]);
const incomingFilesGate = createSelectionGate();
// 回收站面板状态（项目删除后进回收站，可恢复或彻底删除；2026-12-03）
const trashUi = reactive({ open: false, loading: false, error: '', busyId: null, items: [], count: 0 });
const projectForm = ref(defaultProjectForm());
let spatialPollTimer = null;

const projects = computed(() => listSlice.data?.items || []);
const overview = computed(() => slices.overview.data);
const assetItems = computed(() => slices.assets.data?.items || []);
const activityItems = computed(() => slices.activity.data?.items || []);
const exportItems = computed(() => slices.exports.data?.items || []);
const snapshotItems = computed(() => slices.snapshots.data?.items || []);
// 已登记影像的存储路径：这些文件不再出现在“从导入目录选择”的下拉里（随导入目录清单一并更新）
const registeredDatasetKeys = ref([]);
const mineOptions = computed(() => (slices.mineOptions.data?.features || []).map((feature) => {
  const properties = feature?.properties || {};
  return {
    fid: String(properties.FID_1),
    name: properties.mine_name || properties.name || `矿山 ${properties.FID_1}`,
    city: properties.SHI || '',
    area: properties.area || properties.TBTYMJ || null,
    status: properties.status_normalized || '',
  };
}));

function defaultProjectForm() {
  return {
    name: '', region: '', manager: '', remark: '', status: 'draft', monitor_start_year: '', monitor_end_year: '',
  };
}

// 后端 msg → 请求层错误的中文原因 → 本地抛出的说明 → 回退文案（见 requestErrorMessage.js）。
// 2026-12-01 验收：原先把 axios 的 error.message 排在回退文案前，断网时用户看到英文 “Network Error”。
function messageFrom(error, fallback) {
  return workspaceErrorMessage(error, fallback);
}

function resetSelectedSlices() {
  Object.values(slices).forEach((slice) => Object.assign(slice, createSlice()));
}

function beginProjectRequest({ reset = false } = {}) {
  const revision = selectionGate.next();
  if (reset) {
    resetSelectedSlices();
  } else {
    Object.values(slices).forEach((slice) => {
      slice.loading = false;
    });
  }
  return revision;
}

function resetSpatialUiForProjectChange() {
  retainedGate.next();
  retainedBasemaps.value = [];
  retainedError.value = '';
  retainedBasemapsLoading.value = false;
  minePreviewGate.next();
  spatialMutationGate.next();
  Object.assign(spatialUi, {
    open: false,
    busy: false,
    error: '',
    minePreview: null,
    basemapCandidates: [],
    selectedBasemapCandidate: '',
  });
}

function resetDatasetUiForProjectChange() {
  datasetMutationGate.next();
  savingDataset.value = false;
  datasetError.value = '';
  datasetNotice.value = '';
  incomingFilesGate.next();
  incomingFiles.value = [];
  registeredDatasetKeys.value = [];
}

function resetProjectOperationForProjectChange() {
  projectOperationGate.next();
  projectOperationBusy.value = false;
}

function startProjectOperation() {
  const projectId = currentProjectId.value;
  if (!projectId || projectOperationBusy.value) return null;
  projectOperationBusy.value = true;
  return { projectId, revision: projectOperationGate.next() };
}

function isCurrentProjectOperation(operation) {
  return Boolean(
    operation
    && currentProjectId.value === operation.projectId
    && projectOperationGate.isCurrent(operation.revision),
  );
}

function startSpatialMutation() {
  const projectId = currentProjectId.value;
  if (!projectId) return null;
  return { projectId, revision: spatialMutationGate.next() };
}

function isCurrentSpatialMutation(mutation) {
  return Boolean(
    mutation
    && currentProjectId.value === mutation.projectId
    && spatialMutationGate.isCurrent(mutation.revision),
  );
}

async function loadProjectList(revision = listGate.next()) {
  listSlice.loading = true;
  listSlice.error = '';
  try {
    const data = await api.loadProjects();
    if (!listGate.isCurrent(revision)) return false;
    listSlice.data = data;
    return true;
  } catch (error) {
    if (listGate.isCurrent(revision)) {
      listSlice.error = messageFrom(error, '项目列表加载失败');
    }
    return false;
  } finally {
    if (listGate.isCurrent(revision)) listSlice.loading = false;
  }
}

async function loadSlice(name, request, revision) {
  if (!selectionGate.isCurrent(revision)) return;
  const slice = slices[name];
  slice.loading = true;
  slice.error = '';
  try {
    const data = await request();
    if (selectionGate.isCurrent(revision)) slice.data = data;
  } catch (error) {
    if (selectionGate.isCurrent(revision)) slice.error = messageFrom(error, '项目数据加载失败');
  } finally {
    if (selectionGate.isCurrent(revision)) slice.loading = false;
  }
}

async function loadSelectedProject(projectId, revision, requestedSlices = Object.keys(slices)) {
  if (!selectionGate.isCurrent(revision) || currentProjectId.value !== projectId) return;
  const loaders = {
    overview: () => api.loadOverview(projectId),
    assets: () => api.loadAssets(projectId, assetFilters.value),
    activity: () => api.loadActivity(projectId),
    exports: () => api.loadExports(projectId),
    snapshots: () => api.loadSnapshots(projectId),
  };
  async function loadSpatialData() {
    if (requestedSlices.includes('spatial')) {
      await loadSlice('spatial', () => api.loadSpatial(projectId), revision);
    }
    if (!requestedSlices.includes('mineOptions') || !selectionGate.isCurrent(revision)) return;
    // 新项目无矿界时请求 GeoJSON 会返回 404。
    if (slices.spatial.data?.missing_resources?.includes('mine_vector')) {
      Object.assign(slices.mineOptions, createSlice());
      return;
    }
    await loadSlice('mineOptions', () => api.loadMineOptions(projectId), revision);
  }
  await Promise.all([
    loadSpatialData(),
    ...requestedSlices.filter((name) => Object.hasOwn(loaders, name))
      .map((name) => loadSlice(name, loaders[name], revision)),
  ]);
  if (selectionGate.isCurrent(revision)) {
    scheduleSpatialPoll();
    if (requestedSlices.includes('spatial')) loadRetainedBasemaps();
  }
}

async function loadProjects(preferredProjectId = null, { refreshStats = true } = {}) {
  const revision = listGate.next();
  if (refreshStats) statsPanelRef.value?.fetchOverview?.();
  if (!await loadProjectList(revision) || listSlice.error) return;
  const items = listSlice.data?.items || [];
  const requested = preferredProjectId || currentProjectId.value || props.requestedProjectId || getSelectedProjectId();
  const preferred = items.find((item) => Number(item.id) === Number(requested))?.id ?? items[0]?.id;
  if (preferred) await selectProject(preferred);
  else {
    currentProjectId.value = null;
    beginProjectRequest({ reset: true });
    resetSpatialUiForProjectChange();
    resetDatasetUiForProjectChange();
    resetProjectOperationForProjectChange();
  }
}

async function refreshProjectListForForm(preferredProjectId, revision) {
  await loadProjectList();
  if (!projectFormGate.isCurrent(revision)) return false;
  await selectProject(preferredProjectId);
  return currentProjectId.value === Number(preferredProjectId);
}

const mapProjectId = computed(() => overview.value?.capabilities?.can_open_map ? currentProjectId.value : null);
const switchBlocked = computed(() => showProjectForm.value || savingDataset.value || spatialUi.busy || projectOperationBusy.value);
defineExpose({ projects, currentProjectId, mapProjectId, switchBlocked, selectProject });

watch(() => props.requestedProjectId, (id) => {
  if (!id || id === currentProjectId.value || switchBlocked.value) return;
  if (projects.value.some(item => Number(item.id) === id)) selectProject(id);
});

const projectMain = ref(null);
const activePanel = ref('project-overview');
// 首次访问再请求数据，之后保留未提交的表单和筛选。
const visited = reactive(new Set());
const DETAIL_ANCHORS = [
  { id: 'project-overview', label: '概览' },
  { id: 'spatial-resources', label: '空间资源' },
  { id: 'dataset-registration', label: '影像登记' },
  { id: 'index-import', label: '指数数据' },
  { id: 'project-assets', label: '资产' },
  { id: 'project-activity', label: '活动' },
  { id: 'project-export', label: '导出与快照' },
  { id: 'project-archive', label: '档案' },
  { id: 'parcel-panel', label: '图斑清单' },
];
watch([currentProjectId, activePanel, showProjectForm], () => {
  if (projectMain.value) projectMain.value.scrollTop = 0;
}, { flush: 'post' });

function showPanel(id) {
  activePanel.value = id;
  visited.add(id);
  if (id === 'spatial-resources' && overview.value?.capabilities?.can_configure_spatial) {
    spatialUi.open = true;
  }
}

async function selectProject(projectId) {
  if (!projectId) return;
  const nextProjectId = Number(projectId);
  const changed = currentProjectId.value !== nextProjectId;
  currentProjectId.value = nextProjectId;
  setSelectedProjectId(nextProjectId); // 共享给影像/解译/编辑/数据模块页自动回选（gui-audit #5）
  if (changed) {
    activePanel.value = 'project-overview';
    visited.clear();
    listGate.next();
    listSlice.loading = false;
    cancelProjectForm();
    resetSpatialUiForProjectChange();
    resetDatasetUiForProjectChange();
    resetProjectOperationForProjectChange();
  }
  await loadSelectedProject(nextProjectId, beginProjectRequest({ reset: changed }));
}

async function refreshCurrent(requestedSlices) {
  if (!currentProjectId.value) return;
  const names = requestedSlices || Object.keys(slices);
  const projectId = currentProjectId.value;
  const revision = beginProjectRequest();
  if (names.includes('list')) await loadProjectList();
  if (!selectionGate.isCurrent(revision) || currentProjectId.value !== projectId) return;
  await loadSelectedProject(projectId, revision, names.filter((name) => name !== 'list'));
}

function updateFilters(nextFilters) {
  filters.value = { ...filters.value, ...(nextFilters || {}) };
}

function resetFilters() {
  filters.value = { name: '', region: '', status: '', monitorYear: '' };
}

async function updateAssetFilters(nextFilters) {
  assetFilters.value = { ...assetFilters.value, ...(nextFilters || {}) };
  await refreshCurrent(['assets']);
}

function startCreateProject() {
  if (savingProject.value) return;
  editingProjectId.value = null;
  projectForm.value = defaultProjectForm();
  formError.value = '';
  showProjectForm.value = true;
}

function startEditProject() {
  if (savingProject.value) return;
  const summary = overview.value?.summary;
  if (!summary) return;
  editingProjectId.value = overview.value?.project_id || summary.id;
  projectForm.value = {
    name: summary.name || '', region: summary.region || '', manager: summary.manager || '', remark: summary.remark || '',
    status: summary.status || overview.value?.lifecycle_status || 'draft',
    monitor_start_year: summary.monitor_start_year || '', monitor_end_year: summary.monitor_end_year || '',
  };
  formError.value = '';
  showProjectForm.value = true;
}

function cancelProjectForm() {
  projectFormGate.next();
  savingProject.value = false;
  showProjectForm.value = false;
  editingProjectId.value = null;
  formError.value = '';
}

async function submitProjectForm(payload) {
  if (savingProject.value) return;
  const revision = projectFormGate.next();
  const targetProjectId = editingProjectId.value;
  savingProject.value = true;
  formError.value = '';
  try {
    const form = payload || projectForm.value;
    const normalized = { ...form, monitor_start_year: form.monitor_start_year || null, monitor_end_year: form.monitor_end_year || null };
    const created = !targetProjectId;
    const project = targetProjectId
      ? await api.updateProject(targetProjectId, normalized)
      : await api.createProject(normalized);
    if (!projectFormGate.isCurrent(revision)) return;
    showProjectForm.value = false;
    const selected = await refreshProjectListForForm(project?.id || targetProjectId, revision);
    if (created && selected) openSpatialResources();
  } catch (error) {
    if (projectFormGate.isCurrent(revision)) {
      formError.value = messageFrom(error, '项目保存失败');
    }
  } finally {
    if (projectFormGate.isCurrent(revision)) savingProject.value = false;
  }
}

function openSpatialResources() {
  showPanel('spatial-resources');
}

function runNextAction(action) {
  const actionCode = typeof action === 'string' ? action : action?.action_code;
  const target = actionTarget(actionCode);
  if (!target) return;
  showPanel(target);
}

function openMap(mineFid = null) {
  if (!currentProjectId.value || !overview.value?.capabilities?.can_open_map) return;
  emit('open-map', currentProjectId.value, mineFid === null ? null : Number(mineFid));
}

function locateMine(fid) {
  emit('open-map', currentProjectId.value, fid);
}

function startInference() {
  if (!currentProjectId.value || !overview.value?.capabilities?.can_start_inference) return;
  emit('open-map', currentProjectId.value, null, { openInference: true });
}

async function archiveProject() {
  const operation = startProjectOperation();
  if (!operation) return;
  try {
    await api.archiveProject(operation.projectId);
    if (!isCurrentProjectOperation(operation)) return;
    await refreshCurrent(INVALIDATION.project);
  } catch (error) {
    if (isCurrentProjectOperation(operation)) {
      slices.overview.error = messageFrom(error, '项目归档失败');
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

async function batchArchiveProjects(projectIds) {
  if (!Array.isArray(projectIds) || !projectIds.length) return;
  if (!window.confirm(`确认归档选中的 ${projectIds.length} 个项目？`)) return;
  try {
    const result = await api.batchArchiveProjects(projectIds);
    const { succeeded, failed } = result || {};
    window.alert(`批量归档完成：成功 ${succeeded ?? 0} 项，失败 ${failed ?? 0} 项`);
    checkedProjectIds.value = [];
    await loadProjects(currentProjectId.value);
  } catch (error) {
    window.alert(messageFrom(error, '批量归档失败，请稍后重试'));
    // 上游可能 502 而后端已部分成功——强制刷列表避免滞留旧状态
    checkedProjectIds.value = [];
    await loadProjects(currentProjectId.value);
  }
}

async function batchDeleteProjectsWithConfirm(projectIds) {
  if (!Array.isArray(projectIds) || !projectIds.length) return;
  const message = [
    `确认删除选中的 ${projectIds.length} 个项目？`,
    '',
    '· 活动/归档项目都会移入回收站；有进行中任务（推理/切片）的项目会逐项说明原因',
    '· 存储目录一并移入回收站，可在「回收站」恢复或彻底删除',
  ].join('\n');
  if (!window.confirm(message)) return;
  try {
    const result = await api.batchDeleteProjects(projectIds);
    const lines = (result?.results || [])
      .map((r) => (r.ok ? `✓ ${r.project_id} 已移入回收站` : `✗ ${r.project_id}：${r.msg}`));
    window.alert([`批量删除：成功 ${result?.succeeded ?? 0}，失败 ${result?.failed ?? 0}`, ...lines].join('\n'));
    checkedProjectIds.value = [];
    await loadProjects(null);
  } catch (error) {
    window.alert(messageFrom(error, '批量删除失败，请稍后重试'));
    checkedProjectIds.value = [];
    await loadProjects(null);
  }
}

async function deleteProjectWithConfirm() {
  const summary = overview.value?.summary || {};
  const message = [
    `确认删除项目「${summary.name || currentProjectId.value}」？`,
    '',
    '· 项目将从列表移除并进入回收站（活动项目不必先归档）',
    '· 存储目录一并移入回收站，可在项目工作台「回收站」恢复或彻底删除',
    '· 有进行中的推理/切片任务时不能删除',
  ].join('\n');
  if (!window.confirm(message)) return;
  const operation = startProjectOperation();
  if (!operation) return;
  try {
    await api.deleteProject(operation.projectId);
    if (!isCurrentProjectOperation(operation)) return;
    // 项目已删：清当前选中，刷新列表与看板
    currentProjectId.value = null;
    beginProjectRequest({ reset: true });
    await loadProjects(null);
  } catch (error) {
    // 被拒（如有进行中任务）时用提示框说明原因：写进 overview.error 会让整个详情面板被一行
    // 错误顶替，连「刷新详情」按钮都没了（r02 真实浏览器实测）
    if (isCurrentProjectOperation(operation)) {
      window.alert(messageFrom(error, '项目删除失败'));
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

// ===== 回收站（2026-12-03：此前删除只能靠管理员进 trash 目录人工恢复，界面没有入口）=====
function openTrash() {
  trashUi.open = true;
  return loadTrash();
}

async function loadTrash() {
  trashUi.loading = true;
  trashUi.error = '';
  try {
    const result = await api.listTrashProjects();
    trashUi.items = Array.isArray(result?.items) ? result.items : [];
    trashUi.count = Number.isFinite(Number(result?.count)) ? Number(result.count) : trashUi.items.length;
  } catch (error) {
    trashUi.error = messageFrom(error, '回收站加载失败');
  } finally {
    trashUi.loading = false;
  }
}

function forgetTrashItem(projectId) {
  trashUi.items = trashUi.items.filter((entry) => entry.id !== projectId);
  trashUi.count = Math.max(0, trashUi.count - 1);
}

async function restoreFromTrash(item) {
  if (!item?.id || trashUi.busyId !== null) return;
  if (!window.confirm(`确认恢复项目「${item.name || item.id}」？恢复后回到删除前的状态。`)) return;
  trashUi.busyId = item.id;
  trashUi.error = '';
  try {
    await api.undeleteProject(item.id);
    forgetTrashItem(item.id);
    // 当前选中不变；列表与看板同步（恢复的项目重新出现在列表里）
    await loadProjects(null);
  } catch (error) {
    trashUi.error = messageFrom(error, '项目恢复失败');
  } finally {
    trashUi.busyId = null;
  }
}

async function purgeFromTrash(item) {
  if (!item?.id || trashUi.busyId !== null) return;
  const message = [
    `确认彻底删除项目「${item.name || item.id}」？`,
    '',
    '· 项目的解译成果、影像登记、空间资源、导出与快照记录都会被清除',
    '· 回收站里的存储目录一并删除',
    '· 此操作不可恢复',
  ].join('\n');
  if (!window.confirm(message)) return;
  trashUi.busyId = item.id;
  trashUi.error = '';
  try {
    await api.purgeProject(item.id);
    forgetTrashItem(item.id);
    statsPanelRef.value?.fetchOverview?.();
  } catch (error) {
    trashUi.error = messageFrom(error, '项目彻底删除失败');
  } finally {
    trashUi.busyId = null;
  }
}

async function restoreProject() {
  const operation = startProjectOperation();
  if (!operation) return;
  try {
    await api.restoreProject(operation.projectId);
    if (!isCurrentProjectOperation(operation)) return;
    await refreshCurrent(INVALIDATION.project);
  } catch (error) {
    if (isCurrentProjectOperation(operation)) {
      slices.overview.error = messageFrom(error, '项目恢复失败');
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

async function registerDataset(payload) {
  const projectId = currentProjectId.value;
  if (!projectId) return;
  const revision = datasetMutationGate.next();
  savingDataset.value = true;
  datasetError.value = '';
  datasetNotice.value = '';
  try {
    await api.registerDataset(projectId, payload);
    if (currentProjectId.value !== projectId || !datasetMutationGate.isCurrent(revision)) return;
    datasetNotice.value = `已登记「${payload.display_name}」。影像准备完成后即可在“智能解译”中使用`;
    datasetFormResetKey.value += 1;
    await refreshCurrent(INVALIDATION.dataset);
    await loadIncomingFiles();
  } catch (error) {
    if (currentProjectId.value === projectId && datasetMutationGate.isCurrent(revision)) {
      datasetError.value = messageFrom(error, '影像登记失败');
    }
  } finally {
    if (datasetMutationGate.isCurrent(revision)) savingDataset.value = false;
  }
}

// M5.4：历史底图（retained）加载与重新激活
const retainedGate = createSelectionGate();
const retainedError = ref('');
const retainedBasemaps = ref([]);
const retainedBasemapsLoading = ref(false);

async function loadRetainedBasemaps() {
  const projectId = currentProjectId.value;
  if (!projectId) return;
  const revision = retainedGate.next();
  retainedBasemapsLoading.value = true;
  retainedError.value = '';
  try {
    const res = await axios.get(`/api/projects/${projectId}/spatial/basemaps/retained`);
    if (retainedGate.isCurrent(revision)) retainedBasemaps.value = res.data?.data?.items || [];
  } catch (error) {
    if (!retainedGate.isCurrent(revision)) return;
    retainedBasemaps.value = [];
    retainedError.value = messageFrom(error, '历史底图读取失败，请刷新重试');
  } finally {
    if (retainedGate.isCurrent(revision)) retainedBasemapsLoading.value = false;
  }
}

async function reactivateBasemap(resourceId) {
  if (!currentProjectId.value || !window.confirm('确认重新激活此历史底图吗？当前激活底图将转为 retained。')) return;
  const operation = startProjectOperation();
  if (!operation) return;
  try {
    await axios.post(
      `/api/projects/${currentProjectId.value}/spatial/basemaps/${resourceId}/reactivate`,
      {},
    );
    if (!isCurrentProjectOperation(operation)) return;
    await refreshCurrent(INVALIDATION.spatial);
  } catch (error) {
    if (isCurrentProjectOperation(operation)) {
      slices.spatial.error = messageFrom(error, '底图重新激活失败');
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

async function createExport(format) {
  const operation = startProjectOperation();
  if (!operation) return;
  try {
    await api.createExport(operation.projectId, { format });
    if (!isCurrentProjectOperation(operation)) return;
    await refreshCurrent(INVALIDATION.export);
  } catch (error) {
    if (!isCurrentProjectOperation(operation)) return;
    if (!isExportOutcomeUncertain(error)) {
      slices.exports.error = messageFrom(error, '导出创建失败');
      return;
    }
    // 导出由后端同步生成：502/超时/网络错误时后端可能已建档（2026-11-23 D1）。先刷新
    // 列表让已生成的记录现身，再给不诱导重复提交的提示。loadSlice 开始时会清空
    // exports.error，所以提示必须在刷新完成之后写入；刷新期间切了项目同样不写入。
    await refreshCurrent(INVALIDATION.export);
    if (!isCurrentProjectOperation(operation)) return;
    slices.exports.error = exportOutcomePendingMessage(!slices.exports.error);
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

async function createSnapshot() {
  const operation = startProjectOperation();
  if (!operation) return;
  try {
    await api.createSnapshot(operation.projectId);
    if (!isCurrentProjectOperation(operation)) return;
    await refreshCurrent(INVALIDATION.snapshot);
  } catch (error) {
    if (isCurrentProjectOperation(operation)) {
      slices.snapshots.error = messageFrom(error, '项目配置快照创建失败');
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

async function downloadFile(path, filename, sliceName) {
  const operation = startProjectOperation();
  if (!operation) return;
  slices[sliceName].error = '';
  try {
    const response = await axios.get(`${minerApiBase}${path}`, { responseType: 'blob' });
    saveBlobAsFile(response.data, filename);
  } catch (error) {
    if (isCurrentProjectOperation(operation)) {
      slices[sliceName].error = messageFrom(error, '下载失败，请稍后重试');
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

function downloadExport(item) {
  if (!currentProjectId.value || !item?.id) return;
  return downloadFile(
    `/api/projects/${currentProjectId.value}/exports/${item.id}/artifact`,
    // download_name = 项目名_成果格式_时间.扩展名；落盘名 artifact.* 只在系统内部使用
    item.download_name || item.artifact_name || `export-${item.id}`,
    'exports',
  );
}

function downloadSnapshot(item) {
  if (!currentProjectId.value || !item?.id) return;
  return downloadFile(
    `/api/projects/${currentProjectId.value}/backups/${item.id}/manifest`,
    `snapshot-${item.id}-manifest.json`,
    'snapshots',
  );
}

async function restoreSnapshot(snapshotId) {
  if (!snapshotId || !window.confirm(`确认从项目配置快照 ${snapshotId} 恢复项目索引吗？`)) return;
  const operation = startProjectOperation();
  if (!operation) return;
  try {
    await api.restoreSnapshot(operation.projectId, snapshotId);
    if (!isCurrentProjectOperation(operation)) return;
    await refreshCurrent(INVALIDATION.restoreSnapshot);
  } catch (error) {
    if (isCurrentProjectOperation(operation)) {
      slices.snapshots.error = messageFrom(error, '项目配置快照恢复失败');
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

async function importSnapshot({ projectId, manifest } = {}) {
  // 载荷携带子组件操作开始时锁定的项目 ID；与当前项目不一致说明期间已切换，必须丢弃
  if (!projectId || !manifest || projectId !== currentProjectId.value) return;
  const operation = startProjectOperation();
  if (!operation) {
    slices.snapshots.error = '有其他项目操作进行中，快照导入未执行，请稍后重试';
    return;
  }
  try {
    await api.importBackupManifest(operation.projectId, manifest);
    if (!isCurrentProjectOperation(operation)) return;
    window.alert('快照导入成功：项目基础信息与矿山/数据集清单已应用');
    await refreshCurrent(INVALIDATION.restoreSnapshot);
  } catch (error) {
    if (isCurrentProjectOperation(operation)) {
      slices.snapshots.error = messageFrom(error, '快照导入失败，请检查文件格式');
    }
  } finally {
    if (projectOperationGate.isCurrent(operation.revision)) projectOperationBusy.value = false;
  }
}

async function previewMineVector(payload) {
  const projectId = currentProjectId.value;
  if (!projectId) return;
  const revision = minePreviewGate.next();
  spatialUi.busy = true;
  spatialUi.error = '';
  try {
    const preview = await api.previewMineVector(projectId, payload);
    if (currentProjectId.value === projectId && minePreviewGate.isCurrent(revision)) {
      spatialUi.minePreview = preview;
    }
  } catch (error) {
    if (currentProjectId.value === projectId && minePreviewGate.isCurrent(revision)) {
      spatialUi.error = messageFrom(error, '矿山文件预览失败');
    }
  } finally {
    if (currentProjectId.value === projectId && minePreviewGate.isCurrent(revision)) {
      spatialUi.busy = false;
    }
  }
}

function clearMinePreview() {
  minePreviewGate.next();
  spatialUi.minePreview = null;
  spatialUi.error = '';
}

async function importMineVector(payload) {
  const mutation = startSpatialMutation();
  if (!mutation) return;
  spatialUi.busy = true;
  spatialUi.error = '';
  try {
    await api.importMineVector(mutation.projectId, payload);
    if (!isCurrentSpatialMutation(mutation)) return;
    spatialUi.minePreview = null;
    await refreshCurrent(['list', ...INVALIDATION.spatial]);
    if (!isCurrentSpatialMutation(mutation)) return;
    await loadBasemapCandidates();
  } catch (error) {
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.error = messageFrom(error, '矿山导入失败');
    }
  } finally {
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

async function loadBasemapCandidates(existingMutation = null) {
  const mutation = existingMutation || startSpatialMutation();
  if (!mutation) return;
  spatialUi.busy = true;
  spatialUi.error = '';
  try {
    const candidates = await api.listBasemapCandidates(mutation.projectId);
    if (!isCurrentSpatialMutation(mutation)) return;
    spatialUi.basemapCandidates = candidates?.items || [];
    spatialUi.selectedBasemapCandidate = spatialUi.basemapCandidates.find((item) => item.intersects_mines)?.candidate || '';
  } catch (error) {
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.basemapCandidates = [];
      spatialUi.error = messageFrom(error, '底图候选读取失败');
    }
  } finally {
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

// 底图网页上传（2026-10-31）：>64MB 自动走分片通道（断点续传），否则单发
// 流式直传；两者均落盘 incoming/，成功后刷新候选并自动选中
async function uploadBasemap({ file, onProgress, onDone }) {
  const mutation = startSpatialMutation();
  if (!mutation) return;
  spatialUi.busy = true;
  spatialUi.error = '';
  try {
    const uploaded = await uploadToIncoming(mutation.projectId, file, onProgress);
    if (!isCurrentSpatialMutation(mutation)) return;
    await loadBasemapCandidates(mutation);
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.selectedBasemapCandidate = uploaded?.candidate
        || spatialUi.basemapCandidates.find((item) => item.filename === uploaded?.filename)?.candidate
        || spatialUi.selectedBasemapCandidate;
    }
  } catch (error) {
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.error = basemapUploadFailureMessage(error, file.size);
    }
  } finally {
    if (typeof onDone === 'function') onDone();
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

// 把文件传到服务器导入目录：>64MB 自动走分片通道（断点续传），否则单发流式直传。
// onProgress 统一透传 0-100 纯数字——% 由展示层拼接（2026-11-01 审查项：此前拼出 45%%）
async function uploadToIncoming(projectId, file, onProgress) {
  if (shouldUseChunkedUpload(file.size)) {
    return api.uploadBasemapResumable(projectId, file, { onProgress });
  }
  return api.uploadBasemap(projectId, file, onProgress);
}

// 推理影像网页上传（2026-12-01 使用人视角审视）：登记影像原先只能手填服务器目录路径。
// 与底图共用落盘 incoming/ 的上传通道，登记表单拿到返回的文件名后自动填表。
async function uploadImagery(file, onProgress) {
  const mutation = startSpatialMutation();
  if (!mutation) throw new Error('有其他空间资源操作正在进行，请稍后再上传');
  spatialUi.busy = true;
  spatialUi.error = '';
  try {
    const uploaded = await uploadToIncoming(mutation.projectId, file, onProgress);
    if (!isCurrentSpatialMutation(mutation)) throw new Error('项目已切换，请在当前项目重新上传');
    await loadIncomingFiles();
    return uploaded;
  } catch (error) {
    throw new Error(basemapUploadFailureMessage(error, file.size));
  } finally {
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

// 导入目录文件清单：登记表单的“从导入目录选择”与上传后的影像说明（分辨率、是否盖住矿山）用。
// 与底图候选同一接口，但不动空间资源面板的忙碌/选中状态。
async function loadIncomingFiles() {
  const projectId = currentProjectId.value;
  if (!projectId) return;
  const revision = incomingFilesGate.next();
  try {
    const [candidates, detail] = await Promise.all([
      api.listBasemapCandidates(projectId),
      api.loadProjectDetail(projectId).catch(() => null),
    ]);
    if (currentProjectId.value !== projectId || !incomingFilesGate.isCurrent(revision)) return;
    incomingFiles.value = candidates?.items || [];
    registeredDatasetKeys.value = ((detail && detail.datasets) || [])
      .filter((item) => item?.dataset_kind === 'imagery')
      .map((item) => item.file_path);
  } catch (error) {
    // 清单读不到不影响上传与登记：表单会提示“暂未读取到影像信息”
    if (currentProjectId.value === projectId && incomingFilesGate.isCurrent(revision)) incomingFiles.value = [];
  }
}

async function registerBasemap(payload) {
  const mutation = startSpatialMutation();
  if (!mutation) return;
  spatialUi.busy = true;
  spatialUi.error = '';
  try {
    await api.registerBasemap(mutation.projectId, payload);
    if (!isCurrentSpatialMutation(mutation)) return;
    await refreshCurrent(INVALIDATION.spatial);
  } catch (error) {
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.error = messageFrom(error, '底图处理启动失败');
    }
  } finally {
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

// 瓦片集直挂（2026-11-01 后续项③）：预切瓦片包跳过切片直接激活
async function registerTileset(payload) {
  const mutation = startSpatialMutation();
  if (!mutation) return;
  spatialUi.busy = true;
  spatialUi.error = '';
  try {
    await api.registerBasemapTileset(mutation.projectId, payload);
    if (!isCurrentSpatialMutation(mutation)) return;
    await refreshCurrent(INVALIDATION.spatial);
  } catch (error) {
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.error = messageFrom(error, '瓦片集登记失败');
    }
  } finally {
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

async function retrySpatialJob(jobId) {
  const mutation = startSpatialMutation();
  if (!mutation) return;
  spatialUi.busy = true;
  try {
    await api.retrySpatialJob(mutation.projectId, jobId);
    if (!isCurrentSpatialMutation(mutation)) return;
    await refreshCurrent(INVALIDATION.spatial);
  } catch (error) {
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.error = messageFrom(error, '空间任务重试失败');
    }
  } finally {
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

async function cancelSpatialJob(jobId) {
  const mutation = startSpatialMutation();
  if (!mutation) return;
  spatialUi.busy = true;
  try {
    await api.cancelSpatialJob(mutation.projectId, jobId);
    if (!isCurrentSpatialMutation(mutation)) return;
    await refreshCurrent(INVALIDATION.spatial);
  } catch (error) {
    if (isCurrentSpatialMutation(mutation)) {
      spatialUi.error = messageFrom(error, '空间任务取消失败');
    }
  } finally {
    if (isCurrentSpatialMutation(mutation)) spatialUi.busy = false;
  }
}

function scheduleSpatialPoll() {
  if (spatialPollTimer) window.clearTimeout(spatialPollTimer);
  const activeJob = (slices.spatial.data?.jobs || []).find((job) => ['queued', 'running'].includes(job.status));
  const projectId = currentProjectId.value;
  if (!projectId || !activeJob) return;
  spatialPollTimer = window.setTimeout(async () => {
    if (currentProjectId.value === projectId) await refreshCurrent(INVALIDATION.spatial);
  }, 2000);
}

onMounted(() => loadProjects(null, { refreshStats: false }));
onUnmounted(() => {
  listGate.next();
  selectionGate.next();
  retainedGate.next();
  if (spatialPollTimer) window.clearTimeout(spatialPollTimer);
});
</script>

<style scoped>
.workspace-page { min-height: 100vh; box-sizing: border-box; padding: 24px; color: var(--jx-text); background: radial-gradient(circle at top left, rgba(18, 125, 110, 0.18), transparent 30%), #f7faf8; }
.workspace-header, .workspace-header-actions, .workspace-layout { display: flex; gap: 16px; }
.workspace-header { justify-content: space-between; align-items: flex-start; margin-bottom: 20px; }
.workspace-header-actions { align-items: center; }
.workspace-kicker { margin: 0 0 8px; color: var(--jx-primary); font-size: 13px; letter-spacing: 0.08em; }
.workspace-header h1, .workspace-subtitle { margin: 0; }
.workspace-subtitle { margin-top: 8px; color: var(--jx-text-muted); }
.workspace-layout { align-items: flex-start; }
.project-main { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 16px; }

.detail-anchor-nav {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--jx-surface);
  box-shadow: 0 1px 6px rgba(31, 92, 77, 0.12);
}

.detail-anchor-nav button {
  border: 1px solid #d7e4df;
  border-radius: 999px;
  background: #f4faf8;
  color: var(--jx-primary);
  font-size: 12px;
  padding: 4px 10px;
  cursor: pointer;
}

.detail-anchor-nav button:hover { background: #e3f2ed; border-color: #9dc8bb; }
.panel { box-sizing: border-box; padding: 18px; border: 1px solid var(--jx-border); border-radius: 18px; background: var(--jx-surface); box-shadow: 0 12px 30px rgba(31, 66, 61, 0.08); }
.empty-detail { min-height: 300px; display: flex; flex-direction: column; justify-content: center; }
button { padding: 10px 14px; border-radius: 12px; font: inherit; cursor: pointer; }
.primary-btn { border: 0; color: var(--jx-primary-ink); background: var(--jx-primary); }
.secondary-btn { border: 1px solid var(--jx-border); color: var(--jx-primary); background: var(--jx-selected); }
.ghost-btn { border: 0; color: var(--jx-primary); background: transparent; }
button:disabled { cursor: not-allowed; opacity: 0.55; }
@media (max-width: 1100px) { .workspace-header, .workspace-layout { flex-direction: column; } .workspace-header-actions { flex-wrap: wrap; } }

@media (min-width: 1101px) and (min-height: 650px) {
  .workspace-page { display: flex; flex-direction: column; }
  .workspace-header, .workspace-stats { flex: none; }
  .workspace-layout { flex: 1; min-height: 510px; align-items: stretch; }
  .project-main { overflow-y: auto; padding: 1px 5px 8px 1px; }
  .project-main > * { flex-shrink: 0; }
}
</style>
