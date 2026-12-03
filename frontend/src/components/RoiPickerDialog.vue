<template>
  <!-- 框选解译区域（2026-12-03）：上传的 GeoTIFF 整幅铺在地图上，拖出一个矩形；交给后端按坐标裁切原始影像再推理 -->
  <el-dialog
    :model-value="modelValue"
    title="框选解译区域"
    width="84%"
    top="4vh"
    :close-on-click-modal="false"
    destroy-on-close
    class="roi-dialog"
    @update:model-value="onVisible"
    @opened="onOpened"
    @closed="onClosed"
  >
    <div class="roi-hint">
      <span>在影像上按住鼠标左键拖出一个矩形，就是要解译的范围；滚轮缩放，拖动平移。</span>
      <span
        v-if="selectionText"
        class="roi-selection"
      >{{ selectionText }}</span>
    </div>
    <div
      v-loading="loading"
      class="roi-map-wrap"
    >
      <div
        ref="mapContainer"
        class="roi-map"
      />
      <div
        v-if="error"
        class="roi-message roi-message--error"
      >
        <p>这张影像没法在地图上预览：{{ error }}</p>
        <p>可以改为整幅解译，或者取消后换一张影像。</p>
      </div>
      <div
        v-else-if="!loading && !selection"
        class="roi-message"
      >
        按住鼠标左键拖拽框选
      </div>
    </div>
    <template #footer>
      <span class="roi-footer-note">「取消」不创建任务；「整幅解译」不限定范围</span>
      <el-button @click="onVisible(false)">
        取消
      </el-button>
      <el-button
        v-if="error"
        type="primary"
        @click="$emit('whole')"
      >
        整幅解译
      </el-button>
      <template v-else>
        <el-button
          :disabled="!selection"
          @click="reset"
        >
          重新框选
        </el-button>
        <el-button
          type="primary"
          :disabled="!selection"
          @click="$emit('confirm', selection)"
        >
          解译所选区域
        </el-button>
      </template>
    </template>
  </el-dialog>
</template>

<script>
import { Map, NavigationControl } from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import global from '@/global';
import { backendAssetUrl } from '@/utils/interpretationContext.mjs';
import {
  bboxFromCorners,
  bboxPolygon,
  clampBbox,
  estimateRoiPixels,
  formatBbox,
  imageBounds,
} from '@/utils/roiGeometry.mjs';

const EMPTY_SELECTION = { type: 'FeatureCollection', features: [] };

export default {
  name: 'RoiPickerDialog',
  props: {
    modelValue: { type: Boolean, default: false },
    overview: { type: Object, default: null },   // /api/analysis/standalone_overview 返回的 data
    loading: { type: Boolean, default: false },
    error: { type: String, default: '' },
  },
  emits: ['update:model-value', 'confirm', 'whole'],
  data() {
    return {
      selection: null,     // [西, 南, 东, 北]（WGS84），已限制在影像范围内
      drawing: true,       // 框选模式：拖拽画出矩形；选好后退出，拖拽变成平移
    };
  },
  computed: {
    selectionText() {
      if (!this.selection) return '';
      const pixels = estimateRoiPixels(this.selection, this.overview);
      const pixelText = pixels ? `，约 ${pixels.width} × ${pixels.height} 像元` : '';
      return `已选：${formatBbox(this.selection)}${pixelText}`;
    },
  },
  watch: {
    overview() {
      if (this.map?.isStyleLoaded()) this.addImage();
    },
  },
  beforeUnmount() {
    this.unmountMap();
  },
  methods: {
    onVisible(value) {
      this.$emit('update:model-value', value);
    },
    onOpened() {
      this.selection = null;
      this.drawing = true;
      this.mountMap();
    },
    onClosed() {
      this.unmountMap();
    },
    mountMap() {
      if (this.map || !this.$refs.mapContainer) return;
      const backendOrigin = new URL(global.BASEURL).origin;
      this.map = new Map({
        container: this.$refs.mapContainer,
        // 内网没有在线底图：深色背景 + 影像概览，够框选用
        style: {
          version: 8,
          sources: {},
          layers: [{ id: 'roi-background', type: 'background', paint: { 'background-color': '#0b1220' } }],
        },
        center: [0, 0],
        zoom: 0,
        attributionControl: false,
        transformRequest: (url) => ({
          url,
          ...(String(url).startsWith(backendOrigin) ? { credentials: 'include' } : {}),
        }),
      });
      this.map.addControl(new NavigationControl({ showCompass: false }), 'top-left');
      this.map.on('load', () => {
        if (!this.map) return;
        this.map.addSource('roi-selection', { type: 'geojson', data: EMPTY_SELECTION });
        this.map.addLayer({
          id: 'roi-fill', type: 'fill', source: 'roi-selection', paint: { 'fill-color': '#38bdf8', 'fill-opacity': 0.25 },
        });
        this.map.addLayer({
          id: 'roi-line', type: 'line', source: 'roi-selection', paint: { 'line-color': '#e0f2fe', 'line-width': 2 },
        });
        this.map.on('mousedown', this.onMouseDown);
        this.map.on('mousemove', this.onMouseMove);
        this.applyDrawingMode();
        this.addImage();
      });
    },
    addImage() {
      const map = this.map;
      if (!map || !this.overview?.available || map.getSource('roi-overview')) return;
      const url = backendAssetUrl(global.BASEURL, this.overview.image_url);
      const bounds = imageBounds(this.overview.coordinates);
      if (!url || !bounds) return;
      map.addSource('roi-overview', { type: 'image', url, coordinates: this.overview.coordinates });
      map.addLayer({
        id: 'roi-image', type: 'raster', source: 'roi-overview', paint: { 'raster-fade-duration': 0 },
      });
      map.fitBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]], { padding: 32, duration: 0 });
    },
    applyDrawingMode() {
      if (!this.map) return;
      // 框选模式关掉拖拽平移：左键拖出来的是矩形，不是平移
      if (this.drawing) {
        this.map.dragPan.disable();
      } else {
        this.map.dragPan.enable();
      }
      const canvas = this.map.getCanvas();
      if (canvas) canvas.style.cursor = this.drawing ? 'crosshair' : '';
    },
    onMouseDown(event) {
      if (!this.drawing || !this.map?.getSource('roi-overview')) return;
      this.dragStart = [event.lngLat.lng, event.lngLat.lat];
      this.dragLast = null;
      // 在地图外松开鼠标也要收尾
      document.addEventListener('mouseup', this.onDocumentMouseUp, { once: true });
    },
    onMouseMove(event) {
      if (!this.dragStart) return;
      this.dragLast = [event.lngLat.lng, event.lngLat.lat];
      this.applySelection(this.dragStart, this.dragLast);
    },
    onDocumentMouseUp() {
      if (!this.dragStart) return;
      if (this.dragLast) this.applySelection(this.dragStart, this.dragLast);
      this.dragStart = null;
      if (this.selection) {
        this.drawing = false;
        this.applyDrawingMode();
      }
    },
    applySelection(cornerA, cornerB) {
      const picked = bboxFromCorners(cornerA, cornerB);
      const bbox = picked ? clampBbox(picked.bbox, imageBounds(this.overview?.coordinates)) : null;
      if (!bbox) return;
      this.selection = bbox;
      this.map.getSource('roi-selection')?.setData(bboxPolygon(bbox));
    },
    reset() {
      this.selection = null;
      this.drawing = true;
      this.map?.getSource('roi-selection')?.setData(EMPTY_SELECTION);
      this.applyDrawingMode();
    },
    unmountMap() {
      document.removeEventListener('mouseup', this.onDocumentMouseUp);
      this.dragStart = null;
      if (this.map) {
        this.map.remove();
        this.map = null;
      }
    },
  },
};
</script>

<style lang="less" scoped>
.roi-hint {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  margin-bottom: 8px;
  color: #475569;
}

.roi-selection {
  color: #0369a1;
  font-weight: 600;
}

.roi-map-wrap {
  position: relative;
  height: 62vh;
  min-height: 320px;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  overflow: hidden;
}

.roi-map {
  position: absolute;
  inset: 0;
}

.roi-message {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  padding: 10px 18px;
  border-radius: 4px;
  background: rgba(15, 23, 42, 0.72);
  color: #fff;
  font-size: 15px;
  pointer-events: none;
  white-space: nowrap;
}

.roi-message--error {
  background: rgba(127, 29, 29, 0.9);
  white-space: normal;
  max-width: 70%;
  text-align: center;

  p {
    margin: 4px 0;
  }
}

.roi-footer-note {
  margin-right: 12px;
  color: #64748b;
}
</style>
