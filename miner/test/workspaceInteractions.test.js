import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { compile } from '@vue/compiler-dom';
import { compileScript, parse } from '@vue/compiler-sfc';
import * as Vue from 'vue';

import { createProjectWorkspaceApi } from '../src/projectWorkspace/projectWorkspaceApi.js';
import * as viewModel from '../src/projectWorkspace/projectWorkspaceViewModel.js';
import {
  exportOutcomePendingMessage,
  isExportOutcomeUncertain,
} from '../src/projectWorkspace/exportRequestFeedback.js';
import { formatJobStatus, formatSpatialResourceStatus, formatSpatialStage } from '../src/utils/projectStatusLabels.js';
import { exceedsChunkedUploadLimit, shouldUseChunkedUpload } from '../src/utils/basemapChunking.js';
import { formatAreaKm2 } from '../src/utils/areaDisplay.js';
import { formatLandClass } from '../src/utils/landClassLabels.js';
import { saveBlobAsFile } from '../src/utils/blobDownload.js';
import { sortInterpretationRecords } from '../src/utils/interpretationOrdering.js';
import { rememberInterpretationReturn, takeInterpretationReturn } from '../src/utils/interpretationReturnState.js';
import { workspaceErrorMessage } from '../src/projectWorkspace/requestErrorMessage.js';
import { basemapUploadFailureMessage } from '../src/projectWorkspace/spatialUploadFeedback.js';

function setupComponent(filename, axios, extras = {}, props = {}) {
  const source = fs.readFileSync(new URL(`../src/components/${filename}`, import.meta.url), 'utf8');
  const { descriptor } = parse(source);
  const dependencies = {
    ...Vue,
    ...viewModel,
    axios,
    createProjectWorkspaceApi,
    shouldUseChunkedUpload,
    exceedsChunkedUploadLimit,
    formatJobStatus,
    formatSpatialResourceStatus,
    formatSpatialStage,
    saveBlobAsFile,
    formatAreaKm2,
    formatLandClass,
    workspaceErrorMessage,
    basemapUploadFailureMessage,
    // 组件 import 的绑定都要在这里注入：下方 script 会剥掉 import、靠 with (dependencies) 解析
    isExportOutcomeUncertain,
    exportOutcomePendingMessage,
    getSelectedProjectId: () => null,
    setSelectedProjectId: () => {},
    rememberInterpretationReturn,
    takeInterpretationReturn,
    formatLifecycleStatus: (status) => status,
    sortInterpretationRecords,
    buildGeoViewEditorUrl: () => '',
    useProjectInference: () => ({
      inferenceRunning: Vue.ref(false), inferenceResult: Vue.ref(null), inferenceError: Vue.ref(''),
      imageryAssets: Vue.ref([]), imageryAssetsLoading: Vue.ref(false), imageryAssetsError: Vue.ref(''),
      loadImageryAssets: () => {}, runProjectInference: () => {},
      canStartInference: Vue.ref(false), inferenceUnavailableReason: Vue.ref(''),
      refreshInferenceAvailability: async () => false,
    }),
    onMounted: () => {},
    onUnmounted: () => {},
    auditEnv: {},
    window: { location: { protocol: 'http:', hostname: 'localhost' } },
    ...extras,
  };
  for (const match of source.matchAll(/^import (\w+) from ['"].*\.vue['"];$/gm)) {
    dependencies[match[1]] = match[1];
  }
  const script = compileScript(descriptor, { id: filename }).content
    .replace(/^import[\s\S]*?;\s*/gm, '')
    .replaceAll('import.meta.env', 'auditEnv')
    .replace('export default', 'return');
  const component = new Function('dependencies', `with (dependencies) { ${script} }`)(dependencies);
  const emissions = [];
  const emit = (...args) => emissions.push(args);
  const bindings = component.setup(props, { expose: () => {}, emit });
  const context = Vue.proxyRefs({ ...bindings, $emit: emit });
  const render = new Function('Vue', compile(descriptor.template.content, {
    mode: 'function', prefixIdentifiers: true,
  }).code)({ ...Vue, resolveComponent: (name) => name, withDirectives: (node) => node });
  return { bindings, emissions, render: () => render(context, []) };
}

function findNode(node, predicate) {
  if (!node || typeof node !== 'object') return null;
  if (predicate(node)) return node;
  for (const child of Array.isArray(node.children) ? node.children : []) {
    const found = findNode(child, predicate);
    if (found) return found;
  }
  return null;
}

const flushRequests = () => new Promise((resolve) => setImmediate(resolve));

test('interpretation keeps editor targets current after paging then switching projects', async () => {
  const axios = { get: async (path) => {
    if (path === '/api/projects') return { data: { data: { items: [] } } };
    if (path.endsWith('/classification-results')) {
      const projectId = Number(path.split('/')[3]);
      return { data: { data: { items: [
        { result_id: projectId * 10, mine_fid: projectId, year: 2026, vector_status: 'ready' },
      ] } } };
    }
    return { data: { data: [], count: 40 } };
  } };
  const { bindings } = setupComponent('SmartInterpretationView.vue', axios);
  bindings.selectedProjectId.value = 1;
  bindings.resetAndLoad();
  await flushRequests();
  assert.equal(bindings.editorTargets.value.get('1:2026')?.resultId, 10);
  bindings.changePage(2);
  await flushRequests();
  bindings.selectedProjectId.value = 2;
  bindings.resetAndLoad();
  await flushRequests();
  assert.equal(bindings.editorTargets.value.get('2:2026')?.resultId, 20);
  assert.equal(bindings.editorTargets.value.has('1:2026'), false);
});

test('interpretation rows say when their own result has been superseded (2026-11-24)', async () => {
  // 概览、台账、变化矩阵、溯源只认"同矿山同年 id 最大"的那条成果。解译记录行各指向自己
  // 那一次推理的成果，之后又推理过就已被取代——生产 3036 条可编辑成果里 2387 条如此，
  // 此前行上看不出来：改完、保存成功，却哪里都不体现
  const axios = { get: async (path) => {
    if (path === '/api/projects') return { data: { data: { items: [] } } };
    if (path.endsWith('/classification-results')) {
      return { data: { data: { items: [
        { result_id: 11, mine_fid: 1, year: 2026, vector_status: 'ready', effective: true },
        { result_id: 10, mine_fid: 1, year: 2026, vector_status: 'ready', effective: false },
        // 旧后端没有 effective 字段
        { result_id: 12, mine_fid: 2, year: 2025, vector_status: 'ready' },
      ] } } };
    }
    return { data: { data: [], count: 0 } };
  } };
  const harness = setupComponent('SmartInterpretationView.vue', axios);
  const { bindings } = harness;
  bindings.selectedProjectId.value = 1;
  bindings.resetAndLoad();
  await flushRequests();

  const rowFor = (resultId, fid = 1, year = 2026) => ({ data: { fid, year, result_id: resultId, vector_status: 'ready' } });
  assert.equal(bindings.resolveRowTarget(rowFor(11)).effective, true);
  assert.equal(bindings.resolveRowTarget(rowFor(10)).effective, false, '行内 result_id 已被取代时必须识别出来');
  assert.equal(bindings.resolveRowTarget(rowFor(12, 2, 2025)).effective, null, '后端没给 effective 时不臆断');
  assert.equal(bindings.resolveRowTarget({ data: { fid: 1, year: 2026 } }).effective, true, '缺行内 id 时回退到有效成果');

  // 标记只落在被取代的那一行；两条记录的可编辑性不受影响
  bindings.records.value = [
    { record_id: 'newer', type: '解译', data: { fid: 1, year: 2026, result_id: 11, vector_status: 'ready' } },
    { record_id: 'older', type: '解译', data: { fid: 1, year: 2026, result_id: 10, vector_status: 'ready' } },
  ];
  const tagged = [];
  const editButtons = [];
  const walk = (node) => {
    if (!node || typeof node !== 'object') return;
    if (node.props?.class === 'superseded-tag') tagged.push(node);
    if (node.props?.class === 'edit-btn' && node.children === '编辑矢量') editButtons.push(node);
    for (const child of Array.isArray(node.children) ? node.children : []) walk(child);
  };
  walk(harness.render());
  assert.equal(tagged.length, 1, '只有被取代的那一行带标记');
  assert.equal(editButtons.length, 2, '被取代的成果仍然可以编辑（契约允许保存任意 ready 成果）');
  assert.match(editButtons[1].props.title, /已被同矿山同年更新的成果取代/, '按钮提示要说清修订不会体现在哪里');
  assert.equal(editButtons[0].props.title, '在 GeoView 编辑器中打开');
});

test('interpretation disables the archived inference entry and guards submit', async () => {
  let runCalls = 0;
  const canStartInference = Vue.ref(false);
  const inferenceUnavailableReason = Vue.ref('项目已归档，请恢复项目后再启动推理');
  const harness = setupComponent('SmartInterpretationView.vue', {
    get: async () => ({ data: { data: { items: [] } } }),
  }, {
    useProjectInference: () => ({
      inferenceRunning: Vue.ref(false), inferenceResult: Vue.ref(null), inferenceError: Vue.ref(''),
      imageryAssets: Vue.ref([]), imageryAssetsLoading: Vue.ref(false), imageryAssetsError: Vue.ref(''),
      canStartInference, inferenceUnavailableReason, refreshInferenceAvailability: async () => canStartInference.value,
      loadImageryAssets: () => {}, runProjectInference: () => { runCalls += 1; },
    }),
  });
  const { bindings } = harness;
  bindings.selectedProjectId.value = 1;
  bindings.resetAndLoad();
  await flushRequests();
  const launchButton = () => findNode(harness.render(), (node) => node.type === 'button'
    && typeof node.children === 'string' && node.children.trim() === '发起新解译');
  assert.equal(launchButton().props.disabled, true);
  assert.match(launchButton().props.title, /已归档/);
  await launchButton().props.onClick();
  assert.equal(bindings.showInferenceModal.value, false);
  await bindings.handleInferenceSubmit({ datasetId: 3 });
  assert.equal(runCalls, 0);

  canStartInference.value = true;
  assert.equal(launchButton().props.disabled, false);
  await launchButton().props.onClick();
  assert.equal(bindings.showInferenceModal.value, true);
  bindings.selectedProjectId.value = 2;
  bindings.resetAndLoad();
  assert.equal(bindings.showInferenceModal.value, false);
});

test('interpretation map button emits the selected project id', () => {
  const harness = setupComponent('SmartInterpretationView.vue', {
    get: async () => ({ data: { data: { items: [] } } }),
  });
  harness.bindings.selectedProjectId.value = 7;
  const button = findNode(harness.render(), (node) => node.type === 'button'
    && node.children === '打开地图工作台');
  assert.ok(button);
  button.props.onClick();
  assert.deepEqual(harness.emissions, [['go-map', 7]]);
});

// 工作台下载经 saveBlobAsFile 触发。它只认浏览器全局（URL / document / setTimeout），且在
// 自己的模块作用域里解析，所以替身要装到 globalThis 上，不能走 setupComponent 的 extras；
// 真实定时器会把测试进程拖满 60 秒，一并替身掉。
function installDownloadFakes() {
  const downloads = [];
  const revoked = [];
  const timers = [];
  const originals = {
    createObjectURL: URL.createObjectURL,
    revokeObjectURL: URL.revokeObjectURL,
    document: globalThis.document,
    setTimeout: globalThis.setTimeout,
  };
  URL.createObjectURL = () => 'blob:audit';
  URL.revokeObjectURL = (url) => revoked.push(url);
  globalThis.document = {
    createElement: () => ({ click() { downloads.push(this.download); }, remove() {} }),
    body: { appendChild() {} },
  };
  globalThis.setTimeout = (callback, delay) => {
    timers.push({ callback, delay });
    return timers.length;
  };
  return {
    downloads,
    revoked,
    timers,
    restore: () => {
      URL.createObjectURL = originals.createObjectURL;
      URL.revokeObjectURL = originals.revokeObjectURL;
      globalThis.document = originals.document;
      globalThis.setTimeout = originals.setTimeout;
    },
  };
}

for (const kind of ['export', 'snapshot']) {
  test(`workspace ${kind} download event fetches and saves the project artifact`, async () => {
    const fakes = installDownloadFakes();
    try {
      const requests = [];
      const axios = { get: async (path, options) => {
        requests.push({ path, options });
        return { data: new Blob(['test artifact']) };
      } };
      const harness = setupComponent('ProjectWorkspace.vue', axios);
      harness.bindings.currentProjectId.value = 7;
      harness.bindings.slices.overview.data = { project_id: 7, summary: { id: 7 }, capabilities: {} };
      const panel = findNode(harness.render(), (node) => node.type === 'ProjectExportSnapshotPanel');
      assert.ok(panel);
      const listener = panel.props[kind === 'export' ? 'onDownloadExport' : 'onDownloadSnapshot'];
      assert.equal(typeof listener, 'function', '工作台必须处理子组件下载事件');
      await listener({ id: 4, artifact_name: 'project-export.geojson' });
      assert.deepEqual(requests, [{
        path: kind === 'export' ? '/api/projects/7/exports/4/artifact' : '/api/projects/7/backups/4/manifest',
        options: { responseType: 'blob' },
      }]);
      assert.deepEqual(fakes.downloads, [kind === 'export' ? 'project-export.geojson' : 'snapshot-4-manifest.json']);
      // object URL 延迟释放：下载刚发起时不能释放，60 秒后才释放
      // （同步释放会截断尚未开始的下载，导出成果下载此前就是这么写的）
      assert.deepEqual(fakes.revoked, [], '下载发起后不得立刻释放 object URL');
      assert.equal(fakes.timers.length, 1);
      assert.equal(fakes.timers[0].delay, 60000);
      fakes.timers[0].callback();
      assert.deepEqual(fakes.revoked, ['blob:audit'], '到点释放本次下载的 object URL');
    } finally {
      fakes.restore();
    }
  });
}

test('workspace clears a failed download message when retry succeeds', async () => {
  const fakes = installDownloadFakes();
  try {
    let fails = true;
    const harness = setupComponent('ProjectWorkspace.vue', {
      get: async () => {
        if (fails) throw new Error('下载暂不可用');
        return { data: new Blob(['retry artifact']) };
      },
    });
    harness.bindings.currentProjectId.value = 7;
    await harness.bindings.downloadExport({ id: 4 });
    assert.equal(harness.bindings.slices.exports.error, '下载暂不可用');
    assert.equal(harness.bindings.projectOperationBusy.value, false);
    assert.deepEqual(fakes.timers, [], '失败的下载没有创建 object URL，也就没有待释放的定时器');
    fails = false;
    await harness.bindings.downloadExport({ id: 4 });
    assert.equal(harness.bindings.slices.exports.error, '');
    assert.equal(harness.bindings.projectOperationBusy.value, false);
  } finally {
    fakes.restore();
  }
});

// ---- 看板概览：同一时刻只发一个请求（2026-11-24）----
// 后端概览在缓存过期时要重算（2026-11-24 修复时约 9 秒，随后后端降到约 0.5 秒），重算期间
// 同一 worker 上的其它接口会被拖慢。工作台首屏此前同一刻发两个相同请求（看板组件 onMounted +
// 工作台 loadProjects 各一次），等于让两个 worker 同时重算。真实浏览器实测：同一毫秒发出两个
// 请求各约 8.8 秒，其间其它接口最慢约 670ms（平时约 27ms）。
test('stats panel keeps a single overview request in flight and refetches once for calls that arrived meanwhile', async () => {
  const pending = [];
  const harness = setupComponent('StatsOverviewPanel.vue', {
    get: () => new Promise((resolve) => pending.push(resolve)),
  });
  const first = harness.bindings.fetchOverview();
  const second = harness.bindings.fetchOverview();   // 在途期间又被调了一次
  await flushRequests();
  assert.equal(pending.length, 1, '在途请求未回来前不得再发第二个');
  assert.equal(harness.bindings.loading.value, true);
  pending[0]({ data: { data: { project_total: 5 } } });
  await flushRequests();
  assert.equal(pending.length, 2, '在途期间到达的调用（新建/归档后的刷新）不能被吞掉：补发一次');
  pending[1]({ data: { data: { project_total: 6 } } });
  await Promise.all([first, second]);
  await flushRequests();
  assert.equal(harness.bindings.overview.value.project_total, 6, '最终展示的是补发那次的数据');
  assert.equal(harness.bindings.loading.value, false);
  assert.equal(pending.length, 2, '补发一次即可，不得连锁再发');
});

test('stats panel sends a real request again once the previous one has returned', async () => {
  const responses = [{ data: { data: { project_total: 1 } } }, { data: { data: { project_total: 2 } } }];
  let calls = 0;
  const harness = setupComponent('StatsOverviewPanel.vue', {
    get: async () => { calls += 1; return responses[calls - 1]; },
  });
  await harness.bindings.fetchOverview();
  assert.equal(harness.bindings.overview.value.project_total, 1);
  await harness.bindings.fetchOverview();
  assert.equal(calls, 2, '上一个请求已回来，新的刷新必须真的发出去');
  assert.equal(harness.bindings.overview.value.project_total, 2);
});

test('stats panel shows the failure and recovers on the next call', async () => {
  let failing = true;
  const harness = setupComponent('StatsOverviewPanel.vue', {
    get: async () => {
      if (failing) throw new Error('502');
      return { data: { data: { project_total: 3 } } };
    },
  });
  await harness.bindings.fetchOverview();
  assert.equal(harness.bindings.error.value, '统计读取失败，请稍后刷新');
  assert.equal(harness.bindings.loading.value, false, '失败后加载态必须复位');
  failing = false;
  await harness.bindings.fetchOverview();
  assert.equal(harness.bindings.error.value, '');
  assert.equal(harness.bindings.overview.value.project_total, 3);
});

test('workspace first screen leaves the overview request to the stats panel', () => {
  const source = fs.readFileSync(new URL('../src/components/ProjectWorkspace.vue', import.meta.url), 'utf8');
  assert.match(source, /onMounted\(\(\) => loadProjects\(null, \{ refreshStats: false \}\)\)/, '首屏由看板组件自己拉，工作台不得再调一次');
  assert.match(source, /if \(refreshStats\) statsPanelRef\.value\?\.fetchOverview\?\.\(\)/, '新建/归档/手动刷新后的看板刷新必须保留');
});
test('interpretation editor entry uses an ordinary same-tab link', async () => {
  const axios = { get: async (path) => path === '/api/projects'
    ? { data: { data: { items: [] } } }
    : path.endsWith('/classification-results')
      ? { data: { data: { items: [{ result_id: 11, mine_fid: 1, year: 2026, vector_status: 'ready', effective: true }] } } }
      : { data: { data: [], count: 0 } } };
  const h = setupComponent('SmartInterpretationView.vue', axios, { buildGeoViewEditorUrl: () => 'http://localhost:3000/classification-results/editor?project_id=1&result_id=11' });
  h.bindings.selectedProjectId.value = 1;
  h.bindings.resetAndLoad(); await flushRequests();
  h.bindings.records.value = [{ record_id: 'r', data: { fid: 1, year: 2026, result_id: 11, vector_status: 'ready' } }];
  const link = findNode(h.render(), node => node.type === 'a' && node.children === '编辑矢量');
  assert.ok(link); assert.match(link.props.href, /result_id=11/); assert.match(link.props.href, /[?&]source=interpretation(?:&|$)/); assert.equal(link.props.target, undefined);
  h.bindings.openReview(h.bindings.records.value[0]);
  const modal = findNode(h.render(), node => node.type === 'QualityReviewModal');
  assert.equal(modal.props['editor-url'], link.props.href, '复核入口使用同一个成果地址');
  assert.doesNotMatch(modal.props['editor-url'], /feature_index|revision|return_to/, '缺少同版本证据时不猜测图斑');
});

// ---- 底图上传后选中新底图（2026-12-05 最终综合验收）----
// 上传成功后要刷新候选列表并选中新底图。刷新此前另起了一次变更（新的 revision），列表回来时
// 把选中项重置成第一个候选，而上传流程手里的那一次已不再「当前」，选中新底图的一步被跳过——
// 列表里仍是旧底图被选中，新底图可能在后面的分页里。真实隔离环境上传真实底图样本时发现。
test('basemap upload refreshes the candidate list and keeps the uploaded one selected', async () => {
  const candidate = (name) => ({ candidate: `incoming/${name}`, filename: name, intersects_mines: true, type: 'raster', size_bytes: 100 });
  let uploaded = false;
  let candidateRequests = 0;
  // 工作台的 api.* 走 createProjectWorkspaceApi（内部用真实 axios），这里换成假的实现
  const api = {
    listBasemapCandidates: async () => {
      candidateRequests += 1;
      const items = [candidate('old-0.tif'), candidate('old-1.tif')];
      if (uploaded) items.push(candidate('new.tif'));
      return { items };
    },
    uploadBasemap: async (projectId, file) => {
      assert.equal(projectId, 7);
      assert.equal(file.name, 'new.tif');
      uploaded = true;
      return candidate('new.tif');
    },
  };
  const harness = setupComponent('ProjectWorkspace.vue', {}, { createProjectWorkspaceApi: () => api });
  const { spatialUi } = harness.bindings;
  harness.bindings.currentProjectId.value = 7;
  await harness.bindings.loadBasemapCandidates();
  assert.equal(spatialUi.basemapCandidates.length, 2);
  assert.equal(spatialUi.selectedBasemapCandidate, 'incoming/old-0.tif', '读取候选后默认选中第一个与矿山相交的');

  let done = 0;
  await harness.bindings.uploadBasemap({ file: { name: 'new.tif', size: 100 }, onDone: () => { done += 1; } });
  assert.equal(candidateRequests, 2, '上传成功后必须重新读取候选列表');
  assert.equal(spatialUi.basemapCandidates.length, 3);
  assert.equal(spatialUi.selectedBasemapCandidate, 'incoming/new.tif', '上传后选中的必须是新上传的底图');
  assert.equal(spatialUi.error, '');
  assert.equal(spatialUi.busy, false);
  assert.equal(done, 1);

  // 上传失败（同名重传被 409 拒绝）：说明原因，选中项与候选列表都不变
  api.uploadBasemap = async () => {
    throw Object.assign(new Error('Request failed with status code 409'), {
      response: { status: 409, data: { success: false, code: 1, msg: 'incoming/ 已存在同名底图，请重命名后重试' } },
    });
  };
  const requestsBeforeFailure = candidateRequests;
  await harness.bindings.uploadBasemap({ file: { name: 'dup.tif', size: 100 }, onDone: () => { done += 1; } });
  assert.equal(candidateRequests, requestsBeforeFailure, '上传失败不重新读取候选列表');
  assert.equal(spatialUi.basemapCandidates.length, 3);
  assert.equal(spatialUi.selectedBasemapCandidate, 'incoming/new.tif', '上传失败不得改变选中项');
  assert.match(spatialUi.error, /同名/);
  assert.equal(spatialUi.busy, false);
  assert.equal(done, 2, '无论成败都要结束上传进度');
});

test('切换项目后旧历史底图不能覆盖当前列表，读取失败可见', async () => {
  let resolveOld;
  const pending = new Promise((resolve) => { resolveOld = resolve; });
  const axios = { get: async (path) => path.includes('/1/') ? pending : { data: { data: { items: [{ id: 22 }] } } } };
  const vm = setupComponent('ProjectWorkspace.vue', axios).bindings;
  vm.currentProjectId.value = 1;
  const old = vm.loadRetainedBasemaps();
  vm.resetSpatialUiForProjectChange();
  vm.currentProjectId.value = 2;
  await vm.loadRetainedBasemaps();
  resolveOld({ data: { data: { items: [{ id: 11 }] } } });
  await old;
  assert.equal(vm.retainedBasemaps.value[0].id, 22);
  axios.get = async () => { throw new Error('Network Error'); };
  await vm.loadRetainedBasemaps();
  assert.match(vm.retainedError.value, /历史底图/);
  assert.equal(vm.retainedBasemaps.value.length, 0);
});

test('空项目跳过矿界请求，导入后重新读取', async () => {
  let missing = true;
  let loads = 0;
  const api = {
    loadSpatial: async () => ({ missing_resources: missing ? ['mine_vector'] : [] }),
    loadMineOptions: async () => { loads++; return { features: [] }; },
  };
  const vm = setupComponent('ProjectWorkspace.vue', { get: async () => ({}) }, {
    createProjectWorkspaceApi: () => api,
  }).bindings;
  vm.currentProjectId.value = 7;
  await vm.refreshCurrent(['spatial', 'mineOptions']);
  assert.equal(loads, 0);
  missing = false;
  await vm.refreshCurrent(['spatial', 'mineOptions']);
  assert.equal(loads, 1);
});

test('底图已激活时可以重新选图，切片期间仍可查看进度且不能重复更换', async () => {
  const props = Vue.reactive({ open: true, canConfigure: true, spatial: { map_ready: true, jobs: [] } });
  const { bindings, emissions } = setupComponent('projectWorkspace/ProjectSpatialResources.vue', null, {}, props);
  assert.equal(bindings.wizardStep.value, 4);
  bindings.replaceBasemap();
  assert.equal(bindings.wizardStep.value, 3);
  assert.deepEqual(emissions, [['load-basemap-candidates']]);
  const job = { id: 1, status: 'running', progress: 33 };
  props.spatial = { map_ready: true, jobs: [job] };
  await Vue.nextTick();
  bindings.replaceBasemap();
  assert.equal(bindings.wizardStep.value, 4);
  assert.deepEqual(bindings.visibleJobs.value, [job]);
  assert.equal(emissions.length, 1);
});

test('矿界预览选择唯一 ID 后立即提交使用最新字段，未选择或忙碌时不提交', () => {
  const props = Vue.reactive({ canConfigure: true, minePreview: { suggested_mapping: { fid: null } } });
  const { bindings, emissions } = setupComponent('projectWorkspace/ProjectSpatialResources.vue', null, {}, props);
  bindings.mineFileName.value = '示例.kmz';
  bindings.mineFileContent.value = 'c2FtcGxl';
  bindings.importMine();
  assert.equal(emissions.length, 0);
  bindings.mineFieldMapping.value.fid = 'Name';
  bindings.importMine();
  props.busy = true;
  bindings.importMine();
  assert.equal(emissions.length, 1);
  assert.equal(emissions[0][0], 'import-mine');
  assert.equal(emissions[0][1].field_mapping.fid, 'Name');
});
