<template>
  <div ref="dashboard" class="dashboard" :class="{ 'window-map': windowMap }">
    <TheHeader
      v-show="!expanded"
      :projects="projects"
      :project-id="projectId"
      :disabled="switchBlocked || inferenceRunning"
      @switch-project="emit('switch-project', $event)"
      :secondaryActionLabel="headerActionLabel"
      @secondary-action="emit('back-to-projects')"
    />

    <main class="main-container">
      <LeftSidebar
        v-show="!focusMap"
        :theme="theme"
        :matches="matches"
        :search-error="searchError"
        @locate="locateMine"
        v-model:filterCity="filterCity"
        v-model:filterStatus="filterStatus"
        v-model:filterMethod="filterMethod"
        v-model:searchMineId="searchMineId"
        :search-pending="Boolean(pendingSearch)"
        :mineTotal="mineTotal"
        :overviewArea="overviewArea"
        :treatedCount="treatedCount"
        :untreatedCount="untreatedCount"
        :restorationMethodList="restorationMethodList"
        :miningMethodList="miningMethodList"
        :cityOptions="cityOptions"
        :miningMethodOptions="miningMethodOptions"
        :dataLoadError="dataLoadError"
        :can-start-inference="canStartInference && !inferenceRunning"
        :inference-unavailable-reason="inferenceUnavailableReason"
        @apply-filters="applyFilters"
        @reset-filters="pendingSearch = ''; resetFilters()"
        @search="locateMine(searchMineId)"
        @open-inference="openInferenceModal"
        @open-trend-report="openTrendReport"
      />

      <MapContainer
        v-if="mapManifest?.tile_url"
        ref="mapContainerRef"
        :minesData="filteredMinesData"
        :selected-fid="selectedMine.mine_id"
        :basemap-visible="basemapVisible"
        @offline-fallback="offlineFallback = true"
        :tile-url="mapManifest?.tile_url || ''"
        :min-zoom="mapManifest?.min_zoom"
        :max-zoom="mapManifest?.max_zoom"
        :map-bounds="mapManifest?.bounds || null"
        :image-overlay="selectedVisible && showSourceImagery ? mineSourceImagery : null"
        @select-mine="handleSelectMine"
      >
        <div class="map-tools">
          <button type="button" class="map-tool-btn" :aria-pressed="expanded" @click="toggleFullscreen">
            {{ expanded ? (windowMap ? '退出铺满' : '退出全屏') : '全屏地图' }}
          </button>
          <button type="button" class="map-tool-btn" :aria-pressed="focusMap" @click="focusMap = !focusMap">
            {{ focusMap ? '恢复面板' : '收起面板' }}
          </button>
          <button type="button" class="map-tool-btn" :disabled="!filteredMinesData.length"
            @click="mapContainerRef?.fitMineLayerBounds()">全览矿区</button>
          <button
            class="map-tool-btn"
            :class="{ active: graticuleOn }"
            type="button"
            title="经纬网辅助线（开关）"
            @click="toggleGraticule"
            :aria-pressed="graticuleOn">经纬网</button>
          <!-- 选中矿山后叠加该矿山成果当年的原始影像（编辑器用的同一张），核查时底图才清晰 -->
          <button
            v-if="selectedVisible && mineSourceImagery"
            class="map-tool-btn"
            :class="{ active: showSourceImagery }"
            type="button"
            :title="sourceImageryTitle"
            @click="showSourceImagery = !showSourceImagery"
            :aria-pressed="showSourceImagery">{{ mineSourceImagery.year }} 影像</button>
        </div>
        <!-- 当前项目激活的底图来源：底图按项目隔离，多项目选了同一张导入影像时
             角标写明，不再误会"切换项目底图没变"（2026-12-03 使用人反馈） -->
        <label class="map-basemap-badge" :title="basemapLabel">
          <input type="checkbox" v-model="basemapVisible" aria-label="显示底图">
          项目 {{ projectId }} · {{ basemapLabel }}
        </label>
        <button v-if="selectedVisible" type="button" class="selected-mine" @click="showMineDetail = true">
          {{ selectedMine.name }} · ID {{ selectedMine.mine_id }} ›
        </button>
      </MapContainer>
      <div v-else class="map-unavailable">
        {{ mapUnavailableText }}
        <button v-if="expanded" class="map-tool-btn" type="button" @click="toggleFullscreen">退出放大</button>
      </div>
      <small v-if="windowMap" role="status" class="window-hint">浏览器未允许全屏，已铺满窗口 · Esc 退出</small>

      <RightSidebar
        v-show="!focusMap"
        :theme="theme"
        :treatedCount="treatedCount"
        :untreatedCount="untreatedCount"
        :landTypeList="landTypeList"
        :ndviStats="ndviStats"
        :mineTotal="mineTotal"
        :changeAreaStats="changeAreaStats"
        :collapsed="rightSidebarCollapsed"
        @toggle="rightSidebarCollapsed = !rightSidebarCollapsed"
      />
    </main>

    <MineDetailModal
      :visible="showMineDetail"
      :theme="theme"
      :loading="mineDetailLoading"
      :mineData="selectedMine"
      :indicesData="mineIndices"
      :changeMatrixData="mineChangeMatrix"
      :originalImageryData="mineOriginalImagery"
      :traceabilityData="mineTraceability"
      :selectedTab="selectedTab"
      :formatMaybeNumber="formatMaybeNumber"
      :formatTrend="formatTrend"
      :getTrendClass="getTrendClass"
      @close="showMineDetail = false"
      @tab-change="selectedTab = $event"
      @download-original="downloadOriginalImagery"
    />

    <InferenceModal
      :visible="showInferenceModal"
      :running="inferenceRunning"
      :error="imageryAssetsError || inferenceError"
      :result="inferenceResult"
      :imagery-assets="imageryAssets"
      :assets-loading="imageryAssetsLoading"
      @close="showInferenceModal = false"
      @load-imagery="loadInferenceImagery"
      @submit="handleInferenceSubmit"
    />

    <TrendReportModal
      :visible="showTrendReportModal"
      :loading="trendReportLoading"
      :error="trendReportError"
      :report="trendReport"
      @close="showTrendReportModal = false"
      @refresh="refreshTrendReport"
      @export="handleExportTrendReport"
    />
  </div>
</template>

<script setup>
import { computed, defineEmits, defineExpose, defineProps, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import 'leaflet/dist/leaflet.css';

import TheHeader from './TheHeader.vue';
import LeftSidebar from './LeftSidebar.vue';
import RightSidebar from './RightSidebar.vue';
import MapContainer from './MapContainer.vue';
import MineDetailModal from './MineDetailModal.vue';
import InferenceModal from './InferenceModal.vue';
import TrendReportModal from './TrendReportModal.vue';

import { rememberMapView } from './mapViewMemory.js';
import { useMineData } from '../composables/useMineData';
import { createWindowResizeListener } from '../composables/windowResizeListener.js';
import { useProjectInference } from '../composables/useProjectInference.js';

const props = defineProps({
  projectId: {
    type: Number,
    required: true,
  },
  projects: { type: Array, default: () => [] },
  switchBlocked: Boolean,
  viewMemory: Map,
  headerActionLabel: {
    type: String,
    default: '',
  },
});

const emit = defineEmits(['back-to-projects', 'switch-project']);


const showMineDetail = ref(false);
const showInferenceModal = ref(false);
const showTrendReportModal = ref(false);
// 窄屏（≤1024px）初始收起右栏，避免地图被双栏挤到不可用（GUI 自适应检查 2026-09-23）
const rightSidebarCollapsed = ref(
  typeof window !== 'undefined' && document.documentElement.clientWidth <= 1024,
);
const basemapVisible = ref(true);
const offlineFallback = ref(false);
const basemapLabel = computed(() => {
  if (offlineFallback.value) return '瓦片加载失败，仅显示定位网格';
  const manifest = mapManifest.value;
  const version = manifest?.basemap_version;
  return (manifest?.basemap_name || '项目底图') + (version ? ` · v${version}` : '');
});
const focusMap = ref(false);
const dashboard = ref(null);
const nativeFullscreen = ref(false);
const windowMap = ref(false);
const expanded = computed(() => nativeFullscreen.value || windowMap.value);
let previousFocus = false;

watch(expanded, (active) => {
  if (active) previousFocus = focusMap.value;
  focusMap.value = active || previousFocus;
  nextTick(() => mapContainerRef.value?.invalidateSize());
});

function syncFullscreen() {
  nativeFullscreen.value = Boolean(dashboard.value && document.fullscreenElement === dashboard.value);
}

async function toggleFullscreen() {
  if (windowMap.value) {
    windowMap.value = false;
  } else if (document.fullscreenElement === dashboard.value) {
    try {
      await document.exitFullscreen();
    } catch (error) {
      syncFullscreen();
      console.warn('退出地图全屏失败，请按 Esc 退出', error.name);
    }
  } else {
    try {
      if (document.fullscreenEnabled && dashboard.value.requestFullscreen) {
        await dashboard.value.requestFullscreen();
        return;
      }
    } catch (error) {
      console.warn('浏览器拒绝地图全屏，改用窗口模式', error.name);
    }
    windowMap.value = true;
  }
}

function onEscape(event) {
  if (expanded.value && event.key === 'Escape' && !event.defaultPrevented) toggleFullscreen();
}
const graticuleOn = ref(false);

const toggleGraticule = () => {
  mapContainerRef.value?.toggleGraticule?.();
  graticuleOn.value = !graticuleOn.value;
};
const selectedMine = ref({});
// 默认停在“地物分类”（2026-12-01 使用人视角审视：原先默认 NDVI，没有光谱数据的项目
// 点开矿山第一眼是“暂无项目数据”，用户以为这座矿山什么数据都没有）
const DEFAULT_DETAIL_TAB = 'Classification';
const selectedTab = ref(DEFAULT_DETAIL_TAB);
// 选中矿山的当年原始影像叠层默认显示；地图工具栏的“影”按钮可开关
const showSourceImagery = ref(true);
const sourceImageryTitle = computed(() => {
  const imagery = mineSourceImagery.value;
  if (!imagery) return '';
  const percent = Number.isFinite(imagery.coverageRatio) ? `${Math.round(imagery.coverageRatio * 100)}%` : '一部分';
  return imagery.partial
    ? `高清影像（${imagery.year} 年原始影像，仅覆盖矿区约 ${percent}，开关）`
    : `高清影像（${imagery.year} 年原始影像，开关）`;
});
const mapContainerRef = ref(null);
const resizeListener = createWindowResizeListener(() => {
  mapContainerRef.value?.invalidateSize?.();
});
// 地图占位文案分三种情况：加载错误 / 项目根本没激活底图（给出行动指引，不再
// 永远停在"加载中…"）/ 真加载中
const mapUnavailableText = computed(() => {
  if (dataLoadError.value) return dataLoadError.value;
  if (mapManifest.value && !mapManifest.value.tile_url) {
    return '该项目尚未激活离线底图：请在项目工作台「配置空间资源 → 选择底图」中激活后回到本页。';
  }
  return '项目离线地图加载中…';
});
const {
  imageryAssets, imageryAssetsLoading, imageryAssetsError,
  inferenceRunning, inferenceResult, inferenceError, runProjectInference,
  canStartInference, inferenceUnavailableReason, refreshInferenceAvailability,
  loadImageryAssets: loadInferenceImagery,
} = useProjectInference(() => props.projectId);

const {
  allMinesData,
  filteredMinesData,
  filterCity,
  filterStatus,
  filterMethod,
  searchMineId,
  cityOptions,
  miningMethodOptions,
  mineTotal,
  overviewArea,
  treatedCount,
  untreatedCount,
  restorationMethodList,
  miningMethodList,
  landTypeList,
  ndviStats,
  changeAreaStats,
  dataLoadError,
  mineIndices,
  mineChangeMatrix,
  mineOriginalImagery,
  mineTraceability,
  mineSourceImagery,
  mineDetailLoading,
  downloadOriginalImagery,
  loadData,
  applyFilters,
  resetFilters,
  fetchIndices,
  formatMaybeNumber,
  formatTrend,
  getTrendClass,
  trendReportLoading,
  trendReportError,
  trendReport,
  fetchTrendReport,
  exportTrendReport,
  mapManifest,
  stopMatrixStateRefresh,
} = useMineData(() => props.projectId);

let mapLoading = true;
const pendingSearch = ref('');
const searchError = ref('');
watch(searchMineId, () => {
  pendingSearch.value = '';
  searchError.value = '';
}, { flush: 'sync' });

const selectedVisible = computed(() => selectedMine.value.mine_id != null &&
  filteredMinesData.value.some(item => item.properties.FID_1 === selectedMine.value.mine_id));

let explicitLocation = false;
rememberMapView(props.viewMemory, props.projectId, {
  filterCity, filterMethod, filterStatus, searchMineId, selectedMine, selectedTab, selectedVisible,
  cityOptions, miningMethodOptions, mapManifest, applyFilters,
}, (fid, tab) => {
  if (!explicitLocation && !unmounted) mapContainerRef.value?.flyToMine(fid, { restoreTab: tab });
});

// ID 精确命中优先于名称包含，长列表只渲染前八个候选。
const matches = computed(() => {
  const query = searchMineId.value.trim().toLowerCase();
  const results = [];
  for (const { properties: p } of filteredMinesData.value) {
    const name = p.mine_name || p.name || '';
    if (String(p.FID_1).toLowerCase() === query) results.unshift({ id: p.FID_1, name });
    else if (results.length < 8 && String(name).toLowerCase().includes(query)) results.push({ id: p.FID_1, name });
    if (!query && results.length === 8) break;
  }
  return results.slice(0, 8);
});

const locateMine = (query) => {
  const term = String(query ?? '').trim();
  if (!term) {
    searchError.value = '请输入矿山名称或 ID';
    return;
  }
  // 工作台带入的定位优先于本项目上次选择，即使加载与定位在同一帧完成。
  explicitLocation = true;
  if (mapLoading) {
    pendingSearch.value = term;
    return;
  }
  if (!mapManifest.value?.tile_url) return;
  searchMineId.value = term;
  searchError.value = '';
  const keyword = term.toLowerCase();
  const firstMatch = matches.value[0];
  const target = allMinesData.value.find(item => String(item.properties.FID_1).toLowerCase() === keyword)
    || (firstMatch && filteredMinesData.value.find(item => item.properties.FID_1 === firstMatch.id))
    || allMinesData.value.find(({ properties: p }) => String(p.mine_name || p.name || '').toLowerCase().includes(keyword));

  if (!target) {
    searchError.value = '未找到对应矿山，请检查名称或 ID';
    return;
  }

  if (!filteredMinesData.value.find((item) => item.properties.FID_1 === target.properties.FID_1)) {
    resetFilters();
    searchMineId.value = term;
  }

  nextTick(() => {
    mapContainerRef.value?.flyToMine?.(target.properties.FID_1);
  });
};

const handleSelectMine = async ({ feature, center, restoreTab }) => {
  const properties = feature.properties || {};
  selectedMine.value = {
    mine_id: properties.FID_1,
    name: properties.mine_name || properties.name || `矿山 ${properties.FID_1}`,
    area: properties.area ?? properties.TBTYMJ,
    status_raw: properties.HFZLQK,
    status_normalized: properties.status_normalized,
    center_lat: center.lat,
    center_lng: center.lng,
  };

  showMineDetail.value = !restoreTab;
  selectedTab.value = restoreTab || DEFAULT_DETAIL_TAB;

  await fetchIndices(properties.FID_1);
};

const loadSearchableMap = async () => {
  mapLoading = true;
  offlineFallback.value = false;
  await loadData();
  if (unmounted) return;
  mapLoading = false;
  const submitted = pendingSearch.value;
  pendingSearch.value = '';
  if (submitted) locateMine(submitted);
};

const handleInferenceSubmit = async (formData) => {
  if (!canStartInference.value || !showInferenceModal.value || !Number.isSafeInteger(formData?.datasetId) || formData.datasetId <= 0) return;
  try {
    const result = await runProjectInference(formData);
    const writtenFids = Array.isArray(result?.result?.written_fid_list)
      ? result.result.written_fid_list
      : [];
    if (['succeeded', 'succeeded_with_fallback', 'partial_failed'].includes(result?.status)) {
      await loadSearchableMap();
      showInferenceModal.value = false;
      if (writtenFids.length > 0) locateMine(writtenFids[0]);
    }
  } catch (_) {
    // 错误文案通过 useMineData 暴露给弹窗
  }
};

const openInferenceModal = async () => {
  if (!inferenceRunning.value && (canStartInference.value || await refreshInferenceAvailability())) {
    showInferenceModal.value = true;
  }
};

const openTrendReport = async () => {
  showTrendReportModal.value = true;
  if (!trendReport.value && !trendReportLoading.value) {
    try {
      await fetchTrendReport({ class_name: 'bareground', direction: 'all' });
    } catch (_) {}
  }
};

const refreshTrendReport = async (filters = {}) => {
  try {
    await fetchTrendReport(filters);
  } catch (_) {}
};

const handleExportTrendReport = async (filters = {}) => {
  try {
    await exportTrendReport(filters);
  } catch (_) {
    alert('导出失败，请稍后重试');
  }
};

// Canvas 不继承 CSS 变量。切换主题只刷新统计图，不重建 Leaflet。
const theme = ref(document.documentElement.dataset.theme);
const themeObserver = new MutationObserver(() => { theme.value = document.documentElement.dataset.theme; });
let unmounted = false;
onMounted(async () => {
  document.addEventListener('fullscreenchange', syncFullscreen);
  document.addEventListener('keydown', onEscape);
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  resizeListener.attach();
  void refreshInferenceAvailability();
  await loadSearchableMap();
});

onUnmounted(() => {
  unmounted = true;
  document.removeEventListener('fullscreenchange', syncFullscreen);
  document.removeEventListener('keydown', onEscape);
  themeObserver.disconnect();
  resizeListener.detach();
  // 清掉"变化矩阵待重算"的自动刷新定时器，卸载后不再发请求
  stopMatrixStateRefresh();
});

defineExpose({
  focusByFid: locateMine,
  openInferenceModal,
});
</script>

<style scoped>
:root {
  --bg-dark: #0a1929;
  --panel-bg: rgba(13, 27, 42, 0.75);
  --border-color: rgba(78, 205, 196, 0.3);
  --text-primary: #e0f7ff;
  --text-secondary: #8da3b6;
  --accent-cyan: #4ecdc4;
  --accent-blue: #24c1ff;
}

.dashboard {
  /* 嵌套于 AppShell content-area 内：用 100% 撑满父容器。
     100vw/100vh 是旧全屏版残留，会溢出到应用侧栏之下 */
  width: 100%;
  height: 100%;
  background:
    radial-gradient(circle at 50% 44%, rgba(36, 193, 255, 0.12), transparent 46%),
    #0a1929;
  color: #e0f7ff;
  overflow: hidden;
  font-family: 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
  display: flex;
  flex-direction: column;
}

.dashboard.window-map {
  position: fixed;
  inset: 0;
  z-index: 2000;
}
.window-hint {
  position: absolute;
  top: 16px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 950;
  background: var(--jx-bg-elevated);
  padding: 6px 12px;
  border-radius: var(--jx-radius);
  pointer-events: none;
}

.main-container {
  flex: 1;
  position: relative;
  display: flex;
  overflow: hidden;
  min-width: 0;
  gap: 0;
}
/* 地图未就绪（加载中/失败）时的占位：必须以 flex:1 占满中段，
   否则收缩为文字宽度，左右两栏直接贴合（2026-09-22 实测缺陷） */
.map-unavailable {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  color: #7dd3fc;
  font-size: 15px;
  text-align: center;
}
.map-tools {
  position: absolute;
  right: 16px;
  top: 16px;
  z-index: 900;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.map-basemap-badge input { vertical-align: middle; accent-color: var(--jx-primary); }
.map-basemap-badge {
  cursor: pointer;
  position: absolute;
  left: 16px;
  top: 16px;
  z-index: 900;
  max-width: calc(100% - 140px);
  padding: 6px 12px;
  border-radius: 8px;
  background: rgba(10, 25, 41, 0.72);
  border: 1px solid rgba(78, 205, 196, 0.3);
  color: #cfe8ff;
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.map-tool-btn {
  min-width: 78px;
  height: 34px;
  border: 1px solid var(--jx-border);
  cursor: pointer;
  font-size: 13px;
}

.selected-mine {
  position: absolute;
  z-index: 10;
  top: 56px;
  left: 16px;
  max-width: calc(100% - 140px);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: var(--jx-primary);
  background: var(--jx-bg-elevated);
  border: 1px solid var(--jx-border-strong);
  padding: 7px 12px;
  border-radius: var(--jx-radius);
  cursor: pointer;
}
</style>
