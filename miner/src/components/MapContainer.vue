<template>
  <div class="map-container" ref="mapContainer">
    <div id="map" ref="mapElement" :class="{ 'hide-basemap': !basemapVisible }"></div>

    <div class="map-legend glass-panel">
      <label class="legend-item">
        <input type="checkbox" v-model="boundariesVisible">
        矿山边界 · {{ minesData.length }}
      </label>
      <template v-if="boundariesVisible">
        <span v-for="entry in legend" :key="entry.label" class="legend-item">
          <span class="dot" :style="{ backgroundColor: entry.color }"></span>{{ entry.label }} {{ entry.count }}
        </span>
      </template>
    </div>
    <slot />
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, shallowRef, watch, defineProps, defineEmits, defineExpose } from 'vue';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { createTileFallbackState, noteTileError, noteTileLoad } from '../map/tileFallbackPolicy.js';
import { projectBoundsLimit, normalizeProjectBounds } from '../utils/mapBoundsLimit.js';
import { rebaseLoopbackHost } from '../navigation/geoviewNavigation.js';

const props = defineProps({
  minesData: Array,
  selectedFid: [Number, String],
  basemapVisible: { type: Boolean, default: true },
  tileUrl: { type: String, default: '' },
  minZoom: { type: Number, default: 8 },
  maxZoom: { type: Number, default: 15 },
  mapBounds: { type: Array, default: null },
  // 选中矿山的当年原始影像叠层：{ url, coordinates: [[lng, lat] × 4] }，null 表示不显示
  imageOverlay: { type: Object, default: null }
});

const emit = defineEmits(['select-mine', 'offline-fallback']);

// Leaflet 按对象身份关联地图、图层与监听器。
const map = shallowRef(null);
const mineLayer = shallowRef(null);
let mineRenderer = null; // 见 renderMapMarkers：与图斑图层同生命周期重建，不跨渲染复用
const currentLayer = ref('satellite');
const mapContainer = ref(null);
const mapElement = ref(null);
let baseMaps = {};
let resizeObserver = null;
let usingOfflineFallback = false;
let hasFitInitialBounds = false;
let projectTileCoverageBounds = null;
const tileFallbackState = createTileFallbackState();
const mapProvider = (import.meta.env.VITE_MINER_MAP_PROVIDER || 'offline').toLowerCase();
const tdtKey = String(import.meta.env.VITE_TDT_KEY || '').trim();
const localTileUrl = String(import.meta.env.VITE_MINER_LOCAL_TILE_URL || '').trim();
const localTileUrlBase = String(import.meta.env.VITE_MINER_LOCAL_TILE_URL_BASE || '').trim();
const localTileUrlSat = String(import.meta.env.VITE_MINER_LOCAL_TILE_URL_SAT || '').trim();
const localTileUrlTer = String(import.meta.env.VITE_MINER_LOCAL_TILE_URL_TER || '').trim();
const localTileTms = String(import.meta.env.VITE_MINER_LOCAL_TMS || '').trim() === '1';
const rawLocalTileMaxNativeZoom = Number(import.meta.env.VITE_MINER_LOCAL_MAX_NATIVE_ZOOM || 13);
const localTileMaxNativeZoom = Number.isFinite(rawLocalTileMaxNativeZoom) ? rawLocalTileMaxNativeZoom : 13;
const localTileDisplayMaxZoom = Math.max(localTileMaxNativeZoom, 15);

// 2026-12-01 使用人视角审视：
// - 项目瓦片允许在最高原生层级之上再放大几级（至少到 19 级）。底图会被拉大发虚，但矿山边界
//   是矢量，放大后才看得清。原先地图最大缩放钉死在瓦片最高层级（生产 15 级），
//   一座 400 米的矿山在屏幕上只有约 100 像素宽，里面的图斑根本看不清。
// - 打开地图时的初始定位原先最多 12 级，小项目的矿山只是个十几像素的点。
// 2026-12-03 使用人反馈：矿山范围不用固定大小的圆点球表示，放大缩小都直接看多边形本身——
// 圆点球会盖住矿山的真实形状和相对位置（聚集区一片圆互相遮挡）。低缩放下多边形虽只有
// 几个像素，但描边加粗到 2px 后每个矿山仍以真实形状呈现，canvas 命中容差保证点击可达。
const PROJECT_TILE_OVERZOOM = 4;
const MAP_DISPLAY_MAX_ZOOM = 19;
const INITIAL_FIT_MAX_ZOOM = 16;
// 定位到矿山时停在约 17 级（约 1 米/像素）：登记影像的原生分辨率多在 1 米上下，
// 再放大只是把影像拉成马赛克，不会多出细节；矿界与图斑在这个级别已经看得清
const LOCATE_MINE_MAX_ZOOM = 17;
// 选中的矿山用描边高亮、填充近乎透明：52% 的状态色填充会把下面的影像染成一片色罩
const SELECTED_MINE_STYLE = { weight: 3, color: '#16383c', fillColor: '#16383c', fillOpacity: 0.08 };

const projectDisplayMaxZoom = () => Math.max(Number(props.maxZoom || 0) + PROJECT_TILE_OVERZOOM, MAP_DISPLAY_MAX_ZOOM);

const makeTdtLayer = (kind) => {
  const kindMap = {
    vec: 'vec_w',
    cva: 'cva_w',
    img: 'img_w',
    cia: 'cia_w',
    ter: 'ter_w',
    cta: 'cta_w'
  };
  const layerCode = kindMap[kind];
  if (!layerCode || !tdtKey) return null;
  return L.tileLayer(
    `https://t{s}.tianditu.gov.cn/DataServer?T=${layerCode}&x={x}&y={y}&l={z}&tk=${tdtKey}`,
    { subdomains: ['0', '1', '2', '3', '4', '5', '6', '7'], maxZoom: 18 }
  );
};

const makeGaodeLayer = (kind) => {
  const kindMap = {
    base: 'https://webrd0{s}.is.autonavi.com/appmaptile?style=7&x={x}&y={y}&z={z}',
    satellite: 'https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}',
    terrain: 'https://webrd0{s}.is.autonavi.com/appmaptile?style=7&x={x}&y={y}&z={z}'
  };
  const url = kindMap[kind];
  if (!url) return null;
  return L.tileLayer(url, { subdomains: ['1', '2', '3', '4'], maxZoom: 19 });
};

const makeLocalLayer = (url, minZoom = 0, maxNativeZoom = localTileMaxNativeZoom, layerBounds = null, displayMaxZoom = Math.max(maxNativeZoom, 15)) => {
  // 默认瓦片地址是 localhost:8000，其他电脑访问时要换成服务器主机名（前端审查 FR-01）
  const value = rebaseLoopbackHost(String(url || '').trim(), window.location);
  if (!value) return null;
  // maxNativeZoom 之上由 Leaflet 放大最后一级瓦片（displayMaxZoom > maxNativeZoom 时）
  return L.tileLayer(value, {
    minZoom,
    maxZoom: displayMaxZoom,
    maxNativeZoom,
    bounds: layerBounds || undefined,
    crossOrigin: true,
    tms: localTileTms
  });
};

// Leaflet 从图层实例读取 createTile，不读取同名 options 字段。
const OfflineGrid = L.GridLayer.extend({
  createTile(coords) {
    const tile = document.createElement('canvas');
    tile.width = 256;
    tile.height = 256;
    const ctx = tile.getContext('2d');
    if (ctx) {
      ctx.fillStyle = '#f5f7fb';
      ctx.fillRect(0, 0, 256, 256);

      ctx.strokeStyle = 'rgba(31,45,61,0.10)';
      ctx.lineWidth = 1;
      ctx.strokeRect(0.5, 0.5, 255, 255);

      ctx.fillStyle = 'rgba(31,45,61,0.55)';
      ctx.font = '12px sans-serif';
      ctx.fillText('定位网格 · 无影像', 10, 18);

      ctx.fillStyle = 'rgba(31,45,61,0.35)';
      ctx.font = '11px monospace';
      ctx.fillText(`z:${coords.z} x:${coords.x} y:${coords.y}`, 10, 36);
    }
    return tile;
  }
});

const bindTileErrorFallback = (layer, onTileError) => {
  if (!layer || typeof layer.on !== 'function') return;
  if (layer instanceof L.TileLayer) {
    layer.on('tileload', () => noteTileLoad(tileFallbackState));
    layer.on('tileerror', onTileError);
  }
  if (typeof layer.eachLayer === 'function') {
    layer.eachLayer((child) => bindTileErrorFallback(child, onTileError));
  }
};

const initMap = () => {
  if (!mapElement.value) return;
  map.value = L.map(mapElement.value, { zoomControl: false, attributionControl: false }).setView([25.6, 100.2], 9);
  L.control.zoom({ position: 'bottomright' }).addTo(map.value);

  const tdtBase = makeTdtLayer('vec');
  const tdtLabel = makeTdtLayer('cva');
  const tdtSat = makeTdtLayer('img');
  const tdtSatLabel = makeTdtLayer('cia');
  const tdtTer = makeTdtLayer('ter');
  const tdtTerLabel = makeTdtLayer('cta');

  const provider = props.tileUrl ? 'project' : (mapProvider || 'offline');
  const useTdt = provider === 'tianditu' && tdtBase && tdtSat && tdtTer;
  const useGaode = provider === 'gaode';
  if (provider === 'local' || provider === 'project') {
    map.value.setMaxZoom(provider === 'project' ? projectDisplayMaxZoom() : localTileDisplayMaxZoom);
    if (provider === 'project') {
      applyProjectViewLimit();
      // 瓦片层用「未外扩的原始底图覆盖」过滤请求（Leaflet bounds=overlaps）：
      // 外扩值只该用于视野夹持；若层也用外扩 bounds，会请求外扩环内不存在的瓦片
      const coverage = normalizeProjectBounds(props.mapBounds);
      if (coverage) {
        projectTileCoverageBounds = L.latLngBounds([coverage.south, coverage.west], [coverage.north, coverage.east]);
      }
    }
  }

  const grid = new OfflineGrid({ tileSize: 256, minZoom: 0, maxZoom: 19 });
  const offlineMaps = { base: grid, satellite: grid, terrain: grid };

  if (useTdt) {
    baseMaps = {
      base: L.layerGroup([tdtBase, tdtLabel].filter(Boolean)),
      satellite: L.layerGroup([tdtSat, tdtSatLabel].filter(Boolean)),
      terrain: L.layerGroup([tdtTer, tdtTerLabel].filter(Boolean))
    };
  } else if (useGaode) {
    const gdBase = makeGaodeLayer('base');
    const gdSat = makeGaodeLayer('satellite');
    const gdTer = makeGaodeLayer('terrain');
    baseMaps = {
      base: gdBase,
      satellite: gdSat,
      terrain: gdTer
    };
  } else if (provider === 'osm') {
    baseMaps = {
      base: L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19 }),
      satellite: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', { maxZoom: 19 }),
      terrain: L.tileLayer('https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png', { maxZoom: 17 })
    };
  } else if (provider === 'project') {
    const displayMaxZoom = projectDisplayMaxZoom();
    baseMaps = {
      base: makeLocalLayer(props.tileUrl, props.minZoom, props.maxZoom, projectTileCoverageBounds, displayMaxZoom),
      satellite: makeLocalLayer(props.tileUrl, props.minZoom, props.maxZoom, projectTileCoverageBounds, displayMaxZoom),
      terrain: makeLocalLayer(props.tileUrl, props.minZoom, props.maxZoom, projectTileCoverageBounds, displayMaxZoom)
    };
  } else if (provider === 'local') {
    const fallback = localTileUrl || '/tiles/{z}/{x}/{y}.png';
    baseMaps = {
      base: makeLocalLayer(localTileUrlBase || fallback),
      satellite: makeLocalLayer(localTileUrlSat || fallback),
      terrain: makeLocalLayer(localTileUrlTer || fallback)
    };
  } else {
    baseMaps = offlineMaps;
  }

  const onTileError = () => {
    if (usingOfflineFallback || provider === 'offline' || !map.value) return;
    if (!noteTileError(tileFallbackState, { initialErrorThreshold: 4 })) return;
    usingOfflineFallback = true;
    emit('offline-fallback');
    Object.values(baseMaps).forEach((layer) => {
      if (layer && map.value.hasLayer(layer)) map.value.removeLayer(layer);
    });
    baseMaps = offlineMaps;
    const next = baseMaps[currentLayer.value] || baseMaps.base;
    if (next) next.addTo(map.value);
  };

  if (provider !== 'offline') {
    Object.values(baseMaps).forEach((layer) => bindTileErrorFallback(layer, onTileError));
  }

  const firstLayer = baseMaps[currentLayer.value] || baseMaps.base;
  if (firstLayer) firstLayer.addTo(map.value);

  // M4 地图工具：比例尺 / 经纬网辅助（默认关，可开关）。
  // 图层切换控件已移除（2026-09-25）：部署中仅影像底图有瓦片，标准/地形切换无意义，
  // 默认图层固定 currentLayer（satellite）
  L.control.scale({ position: 'bottomleft', imperial: false, metric: true }).addTo(map.value);
  initGraticule();
};

// 轻量经纬网：按当前视口整数度画线，moveend 重绘（无第三方插件依赖）
const graticuleLayer = ref(null);
const graticuleEnabled = ref(false);

const drawGraticule = () => {
  if (!map.value || !graticuleEnabled.value) return;
  if (graticuleLayer.value) map.value.removeLayer(graticuleLayer.value);
  const bounds = map.value.getBounds();
  const south = Math.floor(bounds.getSouth());
  const north = Math.ceil(bounds.getNorth());
  const west = Math.floor(bounds.getWest());
  const east = Math.ceil(bounds.getEast());
  const lines = [];
  for (let lon = west; lon <= east; lon++) {
    lines.push([[bounds.getSouth(), lon], [bounds.getNorth(), lon]]);
  }
  for (let lat = south; lat <= north; lat++) {
    lines.push([[lat, bounds.getWest()], [lat, bounds.getEast()]]);
  }
  graticuleLayer.value = L.layerGroup(
    lines.map((coords) => L.polyline(coords, {
      color: '#4ecdc4', weight: 0.6, opacity: 0.5, dashArray: '4,6', interactive: false,
    }))
  ).addTo(map.value);
};

const initGraticule = () => {
  map.value.on('moveend', drawGraticule);
};

const toggleGraticule = () => {
  graticuleEnabled.value = !graticuleEnabled.value;
  if (!graticuleEnabled.value) {
    if (graticuleLayer.value) map.value.removeLayer(graticuleLayer.value);
    graticuleLayer.value = null;
  } else {
    drawGraticule();
  }
};

const boundariesVisible = ref(true);
const legend = shallowRef([]);
const mineStyles = [
  { label: '已治理', color: '#00b894' },
  { label: '未治理', color: '#ff7675' },
  { label: '未知/其他', color: '#d2a23e' },
];
const mineCategory = (feature) => {
  const status = feature.properties.status_normalized;
  return status === 'treated' ? 0 : status === 'untreated' ? 1 : 2;
};
const layersByFid = new Map();

watch(boundariesVisible, (visible) => {
  if (!map.value || !mineLayer.value) return;
  if (visible) mineLayer.value.addTo(map.value);
  else map.value.removeLayer(mineLayer.value);
}, { flush: 'sync' });

// 矿山悬浮名称（多边形层）
// 仅在首次悬停、点选或定位时创建提示，避免每次筛选都为全部矿界分配 DOM 与监听器。
const ensureMineTooltip = (layer) => {
  if (layer.getTooltip()) return;
  const feature = layer.feature;
  const name = feature.properties.mine_name || feature.properties.name || `ID: ${feature.properties.FID_1}`;
  // 矿山名来自第三方 KML/GeoJSON 导入，Leaflet 对字符串按 HTML 渲染；
  // 传 DOM 元素走 textContent，恶意名称不会进入 HTML 解析（2026-10-24 审查 P1-5）
  const tooltipEl = document.createElement('span');
  tooltipEl.textContent = name;
  layer.bindTooltip(tooltipEl, { direction: 'top', className: 'map-tooltip' });
  layer.openTooltip();
};

// 选中的矿山：描边高亮，上一座的样式还原
let selectedMineLayer = null;
const selectMineLayer = (layer) => {
  if (!mineLayer.value) return;
  if (selectedMineLayer && selectedMineLayer !== layer) mineLayer.value.resetStyle(selectedMineLayer);
  selectedMineLayer = layer || null;
  if (selectedMineLayer) selectedMineLayer.setStyle(SELECTED_MINE_STYLE);
};

const fitMineLayerBounds = () => {
  if (!map.value || !mineLayer.value) return;
  const bounds = mineLayer.value.getBounds();
  if (!bounds || !bounds.isValid()) return;
  map.value.fitBounds(bounds, {
    // 首次挂载后可能立即从工作台或项目记忆定位，避免过渡动画吞掉第二次定位。
    animate: hasFitInitialBounds,
    paddingTopLeft: [24, 30],
    paddingBottomRight: [24, 30],
    maxZoom: Math.min(INITIAL_FIT_MAX_ZOOM, map.value.getMaxZoom())
  });
};

// 选中矿山的当年原始影像：叠在项目底图之上、矿山边界之下（2026-12-01 使用人视角审视）。
// 项目底图放大后发虚，核查时需要这层清晰影像；与编辑器用的是同一张图
let imageOverlayLayer = null;

const applyImageOverlay = () => {
  if (!map.value) return;
  if (imageOverlayLayer) {
    map.value.removeLayer(imageOverlayLayer);
    imageOverlayLayer = null;
  }
  const spec = props.imageOverlay;
  if (!spec?.url || !Array.isArray(spec.coordinates) || spec.coordinates.length !== 4) return;
  if (!map.value.getPane('mine-imagery')) {
    map.value.createPane('mine-imagery').style.zIndex = 350;
  }
  const corners = spec.coordinates.map(([lng, lat]) => [Number(lat), Number(lng)]);
  imageOverlayLayer = L.imageOverlay(spec.url, L.latLngBounds(corners), {
    pane: 'mine-imagery',
    interactive: false,
    opacity: 1,
  }).addTo(map.value);
};

watch(() => props.imageOverlay, applyImageOverlay);

// 项目瓦片视野硬夹持：底图 bounds ∪ 矿山 bounds（矿山可局部越出底图），
// 拖出覆盖区即被弹回，消除边缘瓦片整屏 404；矿山层首次渲染后再并集一次
const applyProjectViewLimit = () => {
  if (!map.value || !props.tileUrl) return;
  const mineBounds = mineLayer.value && mineLayer.value.getBounds
    ? mineLayer.value.getBounds()
    : null;
  const limit = projectBoundsLimit(
    props.mapBounds,
    mineBounds && mineBounds.isValid()
      ? {
          west: mineBounds.getWest(),
          south: mineBounds.getSouth(),
          east: mineBounds.getEast(),
          north: mineBounds.getNorth()
        }
      : null
  );
  if (!limit) return;
  map.value.setMaxBounds(L.latLngBounds([limit.south, limit.west], [limit.north, limit.east]));
  map.value.options.maxBoundsViscosity = 1.0;
};

const renderMapMarkers = () => {
  if (!map.value) return;
  if (mineLayer.value) map.value.removeLayer(mineLayer.value);

  selectedMineLayer = null;
  layersByFid.clear();
  const entries = mineStyles.map(style => ({ ...style, count: 0 }));
  const geoJsonData = { type: 'FeatureCollection', features: props.minesData };

  // canvas 渲染器 + 命中容差：矿山多边形是真实尺度（约百米），省级视野下仅 ~2px，
  // SVG 精确命中几乎点不中；tolerance 给点击/悬停各方向 10px 的判定外扩。
  // renderer 与图层同生命周期：先显式 removeLayer 回收旧 canvas 位图（防叠加
  // 空画布累积，原 P2-1），再新建干净实例。跨渲染复用同一 renderer 时，筛选/
  // 刷新与缩放动画交错会损坏其内部绘制链表，此后所有图斑不再绘制且无法自愈
  //（2026-10-26 用户实测"图斑消失无法复原"）
  if (mineRenderer) {
    map.value.removeLayer(mineRenderer);
    mineRenderer = null;
  }
  mineRenderer = L.canvas({ padding: 0.5, tolerance: 10 });

  mineLayer.value = L.geoJSON(geoJsonData, {
    renderer: mineRenderer,
    style: (feature) => {
      const color = mineStyles[mineCategory(feature)].color;
      return {
        color,
        // 描边 2px：低缩放下多边形仅几个像素，稍粗的描边让它以真实形状可见
        //（不再叠加固定大小的圆点，2026-12-03 使用人反馈）
        weight: 2,
        opacity: 0.95,
        fillColor: color,
        fillOpacity: 0.52
      };
    },
    onEachFeature: (feature, layer) => {
      entries[mineCategory(feature)].count++;
      layersByFid.set(feature.properties.FID_1, layer);

      layer.on('click', () => {
        ensureMineTooltip(layer);
        const bounds = layer.getBounds();
        const center = bounds.getCenter();
        selectMineLayer(layer);
        emit('select-mine', { feature, center, bounds });
      });

      layer.on('mouseover', (event) => {
        ensureMineTooltip(layer);
        event.target.setStyle({ weight: 3, fillOpacity: 0.7 });
      });
      layer.on('mouseout', (event) => {
        if (event.target === selectedMineLayer) {
          event.target.setStyle(SELECTED_MINE_STYLE);
        } else {
          mineLayer.value.resetStyle(event.target);
        }
      });
    }
  });
  legend.value = entries.filter(entry => entry.count);
  if (boundariesVisible.value) mineLayer.value.addTo(map.value);
  if (props.selectedFid != null) selectMineLayer(layersByFid.get(props.selectedFid));

  if (!hasFitInitialBounds && props.minesData.length > 0) {
    fitMineLayerBounds();
    applyProjectViewLimit();
    hasFitInitialBounds = true;
  }
};

const flyToMine = (fid, { restoreTab } = {}) => {
  if (!map.value || !mineLayer.value) return;
  const targetLayer = layersByFid.get(fid);
  if (targetLayer) {
    boundariesVisible.value = true;
    selectMineLayer(targetLayer);
    // 定位到能看清矿界和图斑：原先最多 15 级，400 米的矿山只占约 100 像素宽
    map.value.fitBounds(targetLayer.getBounds(), {
      animate: !restoreTab,
      padding: [48, 48],
      maxZoom: Math.min(LOCATE_MINE_MAX_ZOOM, map.value.getMaxZoom()),
    });
    if (!restoreTab) {
      if (targetLayer.getTooltip()) targetLayer.openTooltip();
      else ensureMineTooltip(targetLayer);
    }
    const bounds = targetLayer.getBounds();
    const center = bounds.getCenter();
    emit('select-mine', { feature: targetLayer.feature, center, bounds, restoreTab });
  }
};

const invalidateSize = () => {
  if (map.value) map.value.invalidateSize();
};

// 必须位于全部被引用函数的 const 声明之后：defineExpose 的对象字面量会立即
// 求值，早于此处引用 flyToMine 等会在 setup 期抛 TDZ ReferenceError，
// MapContainer 整体不挂载（地图区塌成 <!---->，2026-09-22 实测 P0）
defineExpose({ flyToMine, fitMineLayerBounds, invalidateSize, toggleGraticule });

// filteredMinesData 是 computed，每次求值返回新数组引用：浅比较必触发；
// deep 只会放大筛选高频期的重渲染窗口
watch(() => props.minesData, () => {
  renderMapMarkers();
});

onMounted(() => {
  initMap();
  renderMapMarkers();

  if (mapContainer.value) {
    resizeObserver = new ResizeObserver(() => {
      invalidateSize();
    });
    resizeObserver.observe(mapContainer.value);
  }
});

onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  const activeMap = map.value;
  map.value = null;
  if (!activeMap) return;
  // Leaflet 1.9 的缩放结束计时器可能在 DOM 动画中断后触发。
  // 在窗格和渲染器仍有效时先完成缩放。
  if (activeMap._animatingZoom) activeMap._onZoomTransitionEnd();
  activeMap.remove();
  mineLayer.value = null;
  mineRenderer = null;
});
</script>

<style scoped>
.map-container {
  flex: 1;
  position: relative;
  background: radial-gradient(circle at center, #17334d 0%, #071827 78%);
  width: 100%;
  height: 100%;
  overflow: hidden;
}

#map {
  width: 100%;
  height: 100%;
  z-index: 1;
  background: transparent;
}

/* 仅隐藏瓦片，保留矿界、选中原始影像以及 Leaflet 既有缩放范围。 */
.hide-basemap :deep(.leaflet-tile-pane) { visibility: hidden; }

#app .dashboard .map-legend {
  position: absolute;
  bottom: 34px;
  z-index: 10;
  display: flex;
  max-width: calc(100% - 100px);
  padding: 9px 12px;
  background: var(--jx-bg-elevated);
  font-variant-numeric: tabular-nums;
}

.legend-item input { accent-color: var(--jx-primary); }
label.legend-item { cursor: pointer; font-weight: 600; }

.legend-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
}

</style>
