<template>
  <transition name="fade">
    <div v-if="visible" class="modal-overlay" @click.self="$emit('close')">
      <div class="modal-content glass-panel" role="dialog" aria-modal="true" :aria-label="mineData.name">
        <div class="modal-header">
          <h3>{{ mineData.name }}</h3>
          <button type="button" class="close-btn" aria-label="关闭矿山详情" @click="$emit('close')">×</button>
        </div>
        <div class="modal-body">
          <div class="info-grid">
            <div class="info-item"><span class="label">矿山ID:</span> <span class="val">{{ mineData.mine_id }}</span></div>
            <div class="info-item"><span class="label">面积:</span> <span class="val">{{ formatAreaKm2(mineData.area) }}</span></div>
            <div class="info-item"><span class="label">状态:</span>
              <span class="status-tag" :class="mineData.status_normalized">
                {{ mineData.status_raw || ({ treated: '已治理', untreated: '未治理' }[mineData.status_normalized] || '未知') }}
              </span>
            </div>
            <div class="info-item"><span class="label">坐标:</span> <span class="val">{{ formatFixedOrDash(mineData.center_lat, 4) }}, {{ formatFixedOrDash(mineData.center_lng, 4) }}</span></div>
          </div>

          <div class="source-badge" v-if="selectedTab === 'Change Matrix' || selectedTab === 'Classification'">
            {{ selectedTab === 'Classification' && traceabilityYears.length ? '项目成果 · 按年份从新到旧' : `数据来源：${getMatrixSourceText()}` }}
          </div>

          <div class="tabs">
            <button type="button" v-for="tab in ['Classification', 'Original', 'Change Matrix', 'NDVI', 'NDBI', 'NDWI', 'NDSI']"
              :key="tab"
              :class="{ active: selectedTab === tab }"
              :aria-pressed="selectedTab === tab"
              @click="$emit('tab-change', tab)">
              {{ tab === 'Change Matrix' ? '变化矩阵' : (tab === 'Classification' ? '地物分类' : (tab === 'Original' ? '原始影像' : tab)) }}
            </button>
          </div>

          <div v-if="loading" class="no-data">数据加载中…</div>

          <template v-else-if="selectedTab === 'Change Matrix'">
            <p v-if="matrixState.note" class="matrix-state-note" :data-state="matrixState.state">{{ matrixState.note }}</p>
            <div v-if="matrixCoverage" class="matrix-coverage" :data-warn="matrixCoverage.warn ? 'true' : 'false'">
              <p class="matrix-coverage-note">{{ matrixCoverage.note }}</p>
              <dl v-if="matrixCoverage.lines.length" class="matrix-coverage-grid">
                <template v-for="line in matrixCoverage.lines" :key="line.label">
                  <dt>{{ line.label }}</dt>
                  <dd>{{ line.value }}</dd>
                </template>
              </dl>
            </div>
            <div v-if="changeMatrixData && changeMatrixData.has_change_matrix" class="matrix-container">
              <table class="confusion-matrix">
                <thead>
                  <tr>
                    <th class="corner-cell">
                      <div class="corner-old">{{ matrixYearLabels.old }}</div>
                      <div class="corner-new">{{ matrixYearLabels.new }}</div>
                    </th>
                    <th v-for="h in changeMatrixData.headers" :key="h">{{ formatLabel(h) }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, rowIndex) in changeMatrixData.matrix" :key="row.label">
                    <td class="row-label">{{ formatLabel(row.label) }}</td>
                    <template v-if="matrixRowHasSamples(changeMatrixData, rowIndex)">
                      <td v-for="(val, idx) in row.values" :key="idx"
                          :style="{ backgroundColor: getHeatmapColor(val) }"
                          class="matrix-cell">
                        {{ formatFixedOrDash(val, 1) }}{{ isMissingNumber(val) ? '' : '%' }}
                      </td>
                    </template>
                    <td v-else :colspan="row.values.length" class="matrix-cell matrix-no-sample">
                      共同有效区内无该类样本
                    </td>
                  </tr>
                </tbody>
              </table>
              <div class="matrix-legend">
                <span>0%</span>
                <div class="legend-bar"></div>
                <span>100%</span>
              </div>
            </div>
            <div v-else class="no-data">暂无变化矩阵数据</div>
          </template>

          <template v-else-if="selectedTab === 'Classification'">
            <template v-if="traceabilityYears.length">
              <div class="trace-container">
                <div v-for="row in traceabilityYears" :key="row.key" class="trace-year-card">
                  <div class="trace-year-head">
                    <strong>{{ row.year ?? '未知年份' }}</strong>
                    <span class="trace-meta">图斑 {{ row.featureCount }} 个 · {{ row.vectorStatusText }}<template v-if="row.revisionCount"> · 修订 {{ row.revisionCount }} 次</template></span>
                  </div>
                  <div v-if="row.coverage" class="trace-coverage" :data-warn="row.coverage.warn ? 'true' : 'false'" title="这一年图斑覆盖的矿区范围占比；只说明解译范围，不代表解译准确率">{{ row.coverage.text }}</div>
                  <div v-if="row.resultImage || row.sourceImage" class="trace-images">
                    <div class="trace-img-box">
                      <img
                        v-if="row.resultImage && !imageFailed(row.resultImage)"
                        :src="row.resultImage"
                        class="trace-img"
                        :alt="`${row.year} 成果`"
                        @error="markImageFailed(row.resultImage)"
                      >
                      <span v-else class="img-missing">{{ row.resultImage ? '成果图片缺失' : '暂无成果预览' }}</span>
                      <span class="trace-img-label">解译成果</span>
                    </div>
                    <div class="trace-img-box">
                      <img
                        v-if="row.sourceImage && !imageFailed(row.sourceImage)"
                        :src="row.sourceImage"
                        class="trace-img"
                        :alt="`${row.year} 原图`"
                        @error="markImageFailed(row.sourceImage)"
                      >
                      <span v-else class="img-missing">{{ row.sourceImage ? '原始影像缺失' : '暂无原始影像预览' }}</span>
                      <span class="trace-img-label">原始影像</span>
                    </div>
                  </div>
                  <div v-if="row.classRatio" class="trace-ratio">
                    <span v-for="(val, name) in row.classRatio" :key="name" class="trace-ratio-chip" :class="{ zero: val < 0.5 }">
                      {{ formatRatioClass(name) }} {{ formatFixedOrDash(val, 1) }}{{ isMissingNumber(val) ? '' : '%' }}
                    </span>
                  </div>
                  <div v-if="row.revisions.length" class="trace-revisions">
                    <span v-for="rev in row.revisions.slice(0, 4)" :key="rev.key" class="trace-rev-chip">
                      {{ rev.label }} · {{ rev.actor }} · {{ rev.action }}
                    </span>
                  </div>
                </div>
              </div>
              <div v-if="ratioSeriesRows.length" class="ratio-series">
                <div class="ratio-series-title">历年地类占比（占当年解译范围，%）</div>
                <table class="ratio-table">
                  <thead>
                    <tr>
                      <th>地类</th>
                      <th v-for="year in traceabilityYears.map((y) => y.year).slice().reverse()" :key="year">{{ year }}</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-if="ratioCoverageRow" class="ratio-coverage-row">
                      <td class="row-label" title="这一年图斑覆盖的矿区范围占比；只说明解译范围，不代表解译准确率">{{ ratioCoverageRow.label }}</td>
                      <td v-for="(cell, i) in ratioCoverageRow.cells" :key="i" class="coverage-cell" :data-warn="ratioCoverageRow.warns[i] ? 'true' : 'false'">{{ cell }}</td>
                    </tr>
                    <tr v-for="row in ratioSeriesRows" :key="row.name">
                      <td class="row-label">{{ row.label }}</td>
                      <td v-for="(val, i) in row.values" :key="i">{{ formatFixedOrDash(val, 1) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>
            <div v-else-if="classificationItems.length" class="classification-container">
              <div v-for="item in classificationItems" :key="item.key" class="class-image-box">
                <div class="class-title">{{ item.title }}（{{ item.year ?? '未知年份' }}）</div>
                <div class="class-image-wrapper">
                  <img
                    v-if="item.url && !imageFailed(item.url)"
                    :src="item.url"
                    :alt="`${item.key} classification`"
                    class="class-image"
                    @error="markImageFailed(item.url)"
                  >
                  <span v-else class="img-missing">成果图片缺失</span>
                  <div class="class-year-label">{{ item.year ?? '未知' }}</div>
                </div>
              </div>
              <div v-if="classificationItems.length === 1" class="no-data">暂无可比较的前期分类结果</div>
            </div>
            <div v-else class="no-data">暂无地物分类结果</div>
          </template>

          <template v-else-if="selectedTab === 'Original'">
            <div v-if="originalImageryItems.length" class="original-imagery-container">
              <div v-for="item in originalImageryItems" :key="item.key" class="imagery-row">
                <div class="imagery-main">
                  <div class="imagery-title">{{ item.title }}</div>
                  <div class="imagery-meta">
                    <span class="imagery-name">{{ item.filename }}</span>
                    <span>{{ item.sizeText }}</span>
                    <span>推理时间: {{ item.timeText }}</span>
                  </div>
                </div>
                <div class="imagery-side">
                  <span class="imagery-status">{{ item.statusText }}</span>
                  <button type="button"
                    v-if="item.previewable"
                    class="imagery-download-btn"
                    @click="previewSrc = item.previewUrl"
                  >预览</button>
                  <button type="button"
                    v-if="item.hdPreviewable"
                    class="imagery-download-btn"
                    :disabled="hdPreviewLoading"
                    @click="openHdPreview(item)"
                  >{{ hdPreviewLoading ? '生成中…' : '高清预览' }}</button>
                  <button type="button"
                    v-if="item.downloadable"
                    class="imagery-download-btn"
                    @click="$emit('download-original', item)"
                  >下载</button>
                </div>
              </div>
            </div>
            <div v-else class="no-data">暂无原始影像记录（该矿山未参与过项目推理）</div>
            <div v-if="previewSrc" class="preview-overlay" @click="previewSrc = null">
              <div class="preview-body" @click.stop>
                <div class="preview-head">
                  <span>原始影像预览（推理 ROI 原图）</span>
                  <button type="button" class="preview-close" aria-label="关闭预览" @click="previewSrc = null">×</button>
                </div>
                <img :src="previewSrc" alt="原始影像预览" class="preview-img" />
              </div>
            </div>
          </template>

          <template v-else>
            <!-- 指数页签（2026-12-02）：说清有没有真实数据、数据从哪来、统计周期是什么；
                 历史导入（多为一期两年的均值）与系统计算（单年）分两条线画，不混成一条 -->
            <div v-if="currentIndexData && currentIndexData.available === false" class="no-data index-no-data">
              <p>{{ indexNoDataText(currentIndexData, selectedTab) }}</p>
              <p class="index-definition">{{ describeIndexDefinition(currentIndexData, selectedTab) }}</p>
            </div>
            <div v-else-if="!currentIndexData" class="no-data index-no-data">
              <p>{{ indexNoDataText(null, selectedTab) }}</p>
            </div>
            <template v-else>
              <div class="source-badge index-source">
                数据来源：<b>{{ indexOriginLabel(currentIndexData) }}</b>
                <span v-if="indexSourceText"> · {{ indexSourceText }}</span>
              </div>
              <p v-if="indexChart.labels.length" class="period-range">
                {{ selectedTab }} · {{ indexChart.labels[0] }}<template v-if="indexChart.labels.length > 1"> 至 {{ indexChart.labels.at(-1) }}</template>
                · {{ indexChart.labels.length }} 个统计周期
              </p>
              <div class="trend-stats">
                <div class="stat-box">
                  <span class="label">均值</span>
                  <span class="val">{{ formatMaybeNumber(currentIndexData?.mean, 3) }}</span>
                </div>
                <div class="stat-box">
                  <span class="label">趋势斜率</span>
                  <span class="val" :class="getTrendClass(currentIndexData?.trend)">
                    {{ formatTrend(currentIndexData?.trend) }}
                  </span>
                </div>
                <div class="stat-box">
                  <span class="label">趋势方向</span>
                  <span class="val">{{ trendDirectionLabel(currentIndexData?.mk_trend) }}</span>
                </div>
              </div>

              <div class="chart-container" ref="trendChartRef"></div>
              <p class="index-definition">{{ describeIndexDefinition(currentIndexData, selectedTab) }}</p>
              <p v-if="indexSharedPeriods" class="index-definition">
                同一周期既有历史导入值又有系统计算值：图上两条线都画，均值与趋势采用系统计算值。
              </p>
            </template>
          </template>
        </div>
      </div>
    </div>
  </transition>
</template>

<script setup>
import { computed, defineProps, defineEmits, ref, watch, onUnmounted } from 'vue';
import * as echarts from 'echarts';
import { formatAreaKm2 } from '../utils/areaDisplay.js';
import { formatFixedOrDash, toFiniteOrNull } from '../utils/displayHelpers.js';
import {
  buildIndexChart,
  describeIndexDefinition,
  hasSharedPeriods,
  indexNoDataText,
  indexOriginLabel,
  indexSourceDetail,
} from './indexDisplay.js';
import {
  buildClassificationItems,
  buildMatrixCoverage,
  buildMatrixYearLabels,
  buildRatioCoverageRow,
  matrixRowHasSamples,
  buildOriginalImageryItems,
  buildRatioSeriesRows,
  buildTraceabilityYears,
  changeMatrixStateNote,
  formatRatioClass,
} from './mineDetailPresentation.js';
import { formatMatrixClassLabel } from '../utils/landClassLabels.js';

const props = defineProps({
  theme: String,
  visible: Boolean,
  loading: Boolean,
  mineData: Object,
  indicesData: Object,
  changeMatrixData: Object,
  originalImageryData: Object,
  traceabilityData: Object,
  selectedTab: String,
  formatMaybeNumber: Function,
  formatTrend: Function,
  getTrendClass: Function
});

const emit = defineEmits(['close', 'tab-change', 'download-original']);

const previewSrc = ref(null);
const hdPreviewLoading = ref(false);
// HD 预览竞态守卫（2026-11-01 审查项）：弹层复用同一实例，切换矿山/关闭再开
// 时在途旧响应回来会把上一矿山的影像写进当前弹层——请求序号使旧响应失效
let hdPreviewRequestId = 0;

// 成果图片取不回来（历史数据的汇总文件还在、图片已被清理）时不显示浏览器的破图图标，改为文字说明
const failedImages = ref(new Set());
const markImageFailed = (url) => {
  if (!url) return;
  failedImages.value = new Set(failedImages.value).add(url);
};
const imageFailed = (url) => failedImages.value.has(url);

// 矿山切换/弹层关闭：清空预览、忘掉上次加载失败的图片（下次打开重新试），并作废在途请求
watch(
  () => [props.visible, props.mineData],
  () => {
    hdPreviewRequestId += 1;
    previewSrc.value = null;
    hdPreviewLoading.value = false;
    failedImages.value = new Set();
  },
);

// 高保真预览（2026-11-01 后续项③方案 b）：imagery preview 端点实时降采样
// tif 原件（长边 2048 PNG）；与 ROI 截图预览共用弹层
async function openHdPreview(item) {
  if (!item.storageKey) return;
  const requestId = ++hdPreviewRequestId;
  hdPreviewLoading.value = true;
  try {
    const projectId = props.traceabilityData?.project_id
      || props.originalImageryData?.project_id;
    const response = await fetch(
      `/api/projects/${projectId}/imagery/preview?source=${encodeURIComponent(item.storageKey)}&max_size=2048`,
      { credentials: 'include' },
    );
    const body = await response.json();
    if (body?.success === false) throw new Error(body.msg || '高清预览失败');
    if (requestId !== hdPreviewRequestId) return;
    previewSrc.value = `data:image/png;base64,${body.data.png_base64}`;
  } catch (error) {
    console.error('[hd-preview]', error.message);
  } finally {
    if (requestId === hdPreviewRequestId) hdPreviewLoading.value = false;
  }
}

const trendChartRef = ref(null);
let trendChartInst = null;
const currentIndexData = computed(() => props.indicesData?.[props.selectedTab?.toLowerCase()] || null);
// 后端 mk_trend 为线性斜率符号（并非 Mann-Kendall 显著性检验），按方向显示中文
const TREND_DIRECTION_LABELS = {
  upward: '上升',
  downward: '下降',
  stable: '平稳',
  insufficient_data: '样本不足（仅一期）',
  no_data: '暂无数据',
};
const trendDirectionLabel = (value) => TREND_DIRECTION_LABELS[value] || value || '暂无数据';
// 指数条目的来源说明（历史导入 / 系统计算 / 两者）与"同周期两种来源都有"的提示，逻辑在 indexDisplay.js
const indexSourceText = computed(() => indexSourceDetail(currentIndexData.value));
const indexSharedPeriods = computed(() => hasSharedPeriods(currentIndexData.value));
const classificationItems = computed(() => buildClassificationItems(props.changeMatrixData));
const matrixYearLabels = computed(() => buildMatrixYearLabels(props.changeMatrixData));
const originalImageryItems = computed(() => buildOriginalImageryItems(props.originalImageryData));
// 提醒阈值随变化矩阵数据一起下发（同一份配置）；各年的解译范围按它标出盖不住矿区的年份
const coverageWarnRatio = computed(() => props.changeMatrixData?.coverage_warn_ratio);
const traceabilityYears = computed(() => buildTraceabilityYears(props.traceabilityData, coverageWarnRatio.value));
const ratioSeriesRows = computed(() => buildRatioSeriesRows(props.traceabilityData));
const ratioCoverageRow = computed(() => buildRatioCoverageRow(props.traceabilityData, coverageWarnRatio.value));
// 变化矩阵相对当前有效成果的状态（2026-11-24）：重算中 / 有一期为空 / 无法计算时给出说明，
// 不再"文件里是什么就显示什么"
const matrixState = computed(() => changeMatrixStateNote(props.traceabilityData, props.changeMatrixData));
const matrixCoverage = computed(() => buildMatrixCoverage(props.changeMatrixData));

// 变化矩阵表头 T1_grassland / T2_forest → 草地 / 林地
const formatLabel = (label) => formatMatrixClassLabel(label);

const getMatrixSourceText = () => {
  const data = props.changeMatrixData || {};
  if (data.data_source === 'historical_output') return '历史输出';
  if (data.data_source === 'pixel_resolution') return '像元分辨率估算';
  if (data.data_source === 'project_inference') {
    // 口径标记（2026-10-31 方案 b）：审校后矢量栅格化重算 vs 推理掩膜原值
    return data.basis === 'revised_vector' ? '项目推理 · 基于审校后矢量（含人工修订）' : '项目推理（基于推理结果，未含人工修订）';
  }
  return '无数据';
};

const isMissingNumber = (val) => toFiniteOrNull(val) === null;

const getHeatmapColor = (val) => {
  const opacity = Math.min((toFiniteOrNull(val) ?? 0) / 100, 1);
  return `rgba(78, 205, 196, ${opacity * 0.8})`;
};

const indexChart = computed(() => buildIndexChart(currentIndexData.value, props.selectedTab?.toLowerCase()));
let chartObserver;
const disposeTrendChart = () => {
  chartObserver?.disconnect();
  trendChartInst?.dispose();
  trendChartInst = null;
};
onUnmounted(disposeTrendChart);

const renderTrendChart = () => {
  disposeTrendChart();
  if (!props.visible || props.loading || !trendChartRef.value || !indexChart.value.series.length) return;
  trendChartInst = echarts.init(trendChartRef.value);
  chartObserver = new ResizeObserver(() => trendChartInst?.resize());
  chartObserver.observe(trendChartRef.value);
  const styles = getComputedStyle(trendChartRef.value);
  const color = name => styles.getPropertyValue('--jx-' + name).trim();
  const chart = indexChart.value;
  const single = chart.series.length === 1;
  const darkColor = { NDVI: 'primary', NDWI: 'info', NDBI: 'warning', NDSI: 'danger' }[props.selectedTab];
  const lineColor = props.theme === 'dark' ? color(darkColor) : chart.series[0].lineStyle.color;

  trendChartInst.setOption({
    backgroundColor: 'transparent',
    animation: !window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    animationDuration: 240,
    animationDurationUpdate: 180,
    legend: single ? { show: false } : { bottom: 0, itemWidth: 18, textStyle: { color: color('text-muted'), fontSize: 12 } },
    tooltip: {
      trigger: 'axis', confine: true, backgroundColor: color('bg-elevated'), borderColor: color('border'), textStyle: { color: color('text') },
      // 横轴是统计周期（"2017–2018" 这样的两年均值，或单个年份）
      formatter: (params) => {
        const lines = [echarts.format.encodeHTML(String(params?.[0]?.axisValue ?? ''))];
        for (const item of params || []) {
          if (item.value === null || item.value === undefined || Number.isNaN(item.value)) continue;
          lines.push(`${item.marker}${item.seriesName}：${Number(item.value).toFixed(3)}`);
        }
        return lines.join('<br>');
      },
    },
    grid: { containLabel: true, top: 20, bottom: chart.series.length > 1 ? 36 : 8, left: 10, right: 12 },
    xAxis: {
      type: 'category', data: chart.labels, boundaryGap: true,
      axisLabel: { color: color('text-muted'), hideOverlap: true }, axisLine: { lineStyle: { color: color('border-strong') } },
    },
    yAxis: { type: 'value', scale: true, axisLabel: { color: color('text-muted'), hideOverlap: true }, splitLine: { lineStyle: { color: color('border') } }, axisLine: { lineStyle: { color: color('border-strong') } } },
    series: chart.series.map((item) => ({
      ...item,
      lineStyle: { ...item.lineStyle, color: lineColor },
      itemStyle: { ...item.itemStyle, color: lineColor },
      connectNulls: false,
      symbolSize: 8,
      areaStyle: single && props.theme !== 'dark' ? {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [{ offset: 0, color: item.lineStyle.color + '60' }, { offset: 1, color: item.lineStyle.color + '00' }])
      } : undefined,
    })),
  });
};

watch([() => props.visible, () => props.loading, () => props.theme, indexChart, trendChartRef], renderTrendChart, { flush: 'post' });
</script>

<style scoped>
.modal-overlay {
  position: fixed;
  top: 0; left: 0; right: 0; bottom: 0;
  background: rgba(0,0,0,0.6);
  z-index: 3000;
  display: flex;
  align-items: center;
  justify-content: center;
}
.modal-content {
  width: min(800px, calc(100vw - 48px));
  font-variant-numeric: tabular-nums;
  box-shadow: var(--jx-shadow-1);
}
.modal-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.modal-header h3 { font-size: 18px; overflow-wrap: anywhere; }
.close-btn, .preview-close { min-width: 32px; min-height: 32px; border-radius: var(--jx-radius); }
.close-btn:hover, .preview-close:hover { background: var(--jx-surface-muted); }
.close-btn { background: none; border: none; color: #fff; font-size: 24px; cursor: pointer; }

.glass-panel {
  background: rgba(255,255,255,0.03);
  border: 1px solid rgba(255,255,255,0.08);
  border-radius: 8px;
  padding: 12px;
}

.info-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 24px; margin-bottom: 16px; }
.info-item { display: flex; justify-content: space-between; border-bottom: 1px dashed rgba(255,255,255,0.1); padding-bottom: 5px; }
.label { color: var(--jx-text-muted); font-size: 13px; }
.val { font-weight: bold; }
.status-tag { padding: 2px 8px; border-radius: 4px; font-size: 12px; }
.status-tag.treated { background: rgba(0, 184, 148, 0.2); color: #00b894; }
.status-tag.untreated { background: rgba(255, 118, 117, 0.2); color: #ff7675; }

.source-badge {
  margin-bottom: 10px;
  color: var(--jx-text-muted);
  font-size: 12px;
}

.matrix-state-note {
  margin: 0 0 10px;
  padding: 8px 12px;
  border: 1px solid rgba(229, 162, 74, 0.4);
  border-radius: 8px;
  background: rgba(229, 162, 74, 0.12);
  color: var(--jx-warning);
  font-size: 12px;
  line-height: 1.6;
}

.matrix-coverage {
  margin: 0 0 10px;
  padding: 8px 12px;
  border: 1px solid rgba(120, 170, 230, 0.35);
  border-radius: 8px;
  background: rgba(120, 170, 230, 0.08);
  font-size: 12px;
  line-height: 1.6;
}
.matrix-coverage[data-warn="true"] {
  border-color: rgba(229, 162, 74, 0.5);
  background: rgba(229, 162, 74, 0.12);
}
.matrix-coverage-note { margin: 0 0 6px; }
.matrix-coverage[data-warn="true"] .matrix-coverage-note { color: var(--jx-warning); }
.matrix-coverage-grid {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 2px 12px;
  margin: 0;
}
.matrix-coverage-grid dt { opacity: 0.75; }
.matrix-coverage-grid dd { margin: 0; overflow-wrap: anywhere; }
.matrix-no-sample { opacity: 0.6; font-style: italic; text-align: center; }

.tabs { display: flex; gap: 10px; margin-bottom: 15px; }
.tabs button {
  flex: 1;
  background: rgba(255,255,255,0.05);
  border: 1px solid rgba(255,255,255,0.1);
  color: #fff;
  padding: 8px;
  cursor: pointer;
}
.tabs button.active { background: #4ecdc4; color: #000; border-color: #4ecdc4; }

.index-no-data p { margin: 0 0 8px; }
.index-no-data p:first-child { color: var(--jx-text); }
.index-definition { margin: 8px 0 0; font-size: 12px; line-height: 1.6; color: var(--jx-text-muted); }
.index-source { display: block; line-height: 1.6; }
.index-source b { color: var(--jx-text); }
.trend-stats { display: flex; justify-content: space-around; margin-bottom: 15px; background: rgba(0,0,0,0.2); padding: 10px; border-radius: 6px; }
.stat-box { display: flex; flex-direction: column; align-items: center; }
.stat-box .val { font-size: 16px; margin-top: 5px; }
.text-red { color: #ff7675; }
.text-green { color: #00b894; }

.period-range { color: var(--jx-text); font-weight: 600; margin: 8px 0; font-size: 13px; }
.chart-container { height: clamp(185px, 29vh, 340px); width: 100%; }

.matrix-container {
  margin-top: 10px;
  background: rgba(0, 0, 0, 0.2);
  padding: 15px;
  border-radius: 8px;
  overflow-x: auto;
}

.confusion-matrix {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  table-layout: fixed;
}

.confusion-matrix th, .confusion-matrix td {
  padding: 8px 4px;
  text-align: center;
  border: 1px solid rgba(255, 255, 255, 0.05);
}

.confusion-matrix th {
  color: var(--jx-text-muted);
  font-weight: normal;
  background: rgba(255, 255, 255, 0.03);
}

.corner-cell {
  position: relative;
  min-width: 80px;
  height: 56px;
  background: rgba(255, 255, 255, 0.03);
  overflow: hidden;
}

.corner-cell::before {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(135deg, transparent 48%, rgba(255, 255, 255, 0.35) 50%, transparent 52%);
  pointer-events: none;
}

.corner-old,
.corner-new {
  position: absolute;
  font-size: 11px;
  color: var(--jx-text-muted);
}

.corner-old {
  top: 4px;
  left: 6px;
  text-align: left;
}

.corner-new {
  bottom: 4px;
  right: 6px;
  text-align: right;
}

.row-label {
  color: var(--jx-text-muted);
  text-align: left !important;
  width: 60px;
}

.matrix-cell {
  transition: transform 0.2s;
  cursor: default;
  color: #fff;
  text-shadow: 0 1px 2px rgba(0,0,0,0.5);
}

.matrix-cell:hover {
  transform: scale(1.05);
  z-index: 1;
}

.matrix-legend {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 15px;
  font-size: 12px;
  color: var(--jx-text-muted);
  justify-content: center;
}

.legend-bar {
  width: 200px;
  height: 10px;
  background: linear-gradient(to right, rgba(78, 205, 196, 0), rgba(78, 205, 196, 0.8));
  border-radius: 5px;
}

.no-data {
  text-align: center;
  padding: 40px;
  color: var(--jx-text-muted);
}

.classification-container {
  margin-top: 10px;
  display: flex;
  gap: 16px;
  justify-content: space-between;
}

.class-image-box {
  flex: 1;
  display: flex;
  flex-direction: column;
  background: rgba(0, 0, 0, 0.2);
  border-radius: 8px;
  padding: 10px;
}

.class-title {
  font-size: 13px;
  margin-bottom: 6px;
  color: var(--jx-text-muted);
}

.class-image-wrapper {
  position: relative;
  width: 100%;
}

.class-image {
  width: 100%;
  border-radius: 6px;
  object-fit: cover;
}

.img-missing {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  min-height: 96px;
  border-radius: 6px;
  background: var(--jx-surface-muted);
  color: var(--jx-text-muted);
  font-size: 12px;
}

.class-year-label {
  position: absolute;
  left: 10px;
  bottom: 10px;
  padding: 2px 8px;
  font-size: 12px;
  color: var(--jx-text);
  background: var(--jx-bg-elevated);
  border-radius: 4px;
}

.trace-container {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 420px;
  overflow-y: auto;
}

.trace-year-card {
  background: rgba(0, 0, 0, 0.2);
  border: 1px solid rgba(255, 255, 255, 0.06);
  border-radius: 8px;
  padding: 10px 12px;
}

.trace-year-head { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px; }
.trace-meta { font-size: 12px; color: var(--jx-text-muted); }

/* 这一年图斑盖住矿区的比例；盖不住时提醒——地类占比只描述盖住的那一部分 */
.trace-coverage {
  margin: -2px 0 8px;
  font-size: 12px;
  color: var(--jx-text-muted);
}
.trace-coverage[data-warn="true"] {
  color: var(--jx-warning);
  font-weight: 600;
}

.trace-images { display: flex; gap: 10px; }
.trace-img-box { display: flex; flex-direction: column-reverse; gap: 6px; justify-content: flex-end; flex: 1; min-width: 0; }
.trace-img { width: 100%; border-radius: 6px; display: block; }
.trace-img-label { color: var(--jx-text-muted); font-size: 12px; }

.trace-ratio { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.trace-ratio-chip {
  font-size: 11px; padding: 2px 8px; border-radius: 10px;
  background: rgba(78, 205, 196, 0.15); color: #4ecdc4;
}
.trace-ratio-chip.zero { color: #5a7d75; background: rgba(255, 255, 255, 0.05); }

.trace-revisions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.trace-rev-chip { font-size: 11px; color: var(--jx-text-muted); background: rgba(255, 255, 255, 0.05); border-radius: 4px; padding: 2px 6px; }

.ratio-series { margin-top: 14px; overflow-x: auto; }
.ratio-series-title { font-size: 13px; color: var(--jx-primary); margin-bottom: 6px; }
.ratio-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.ratio-table th, .ratio-table td { border: 1px solid rgba(255, 255, 255, 0.06); padding: 4px 8px; text-align: center; color: var(--jx-text); }
.ratio-table .row-label { color: var(--jx-text-muted); text-align: left; white-space: nowrap; }
.ratio-table .ratio-coverage-row td { background: rgba(255, 255, 255, 0.04); }
.ratio-table .coverage-cell[data-warn="true"] { color: var(--jx-warning); font-weight: 600; }

.original-imagery-container {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 360px;
  overflow-y: auto;
}

.imagery-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  background: rgba(0, 0, 0, 0.2);
  border: 1px solid rgba(255, 255, 255, 0.06);
  border-radius: 8px;
  padding: 10px 12px;
}

.imagery-main { flex: 1; min-width: 0; }
.imagery-title { font-size: 14px; margin-bottom: 4px; }
.imagery-meta { display: flex; flex-wrap: wrap; gap: 10px; font-size: 12px; color: var(--jx-text-muted); }
.imagery-name { word-break: break-all; }

.imagery-side { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
.imagery-status { font-size: 12px; color: var(--jx-text-muted); }
.imagery-download-btn {
  background: rgba(78, 205, 196, 0.15);
  border: 1px solid #4ecdc4;
  color: #4ecdc4;
  border-radius: 4px;
  padding: 4px 14px;
  cursor: pointer;
  font-size: 12px;
}
.imagery-download-btn:hover { background: #4ecdc4; color: #000; }

.preview-overlay {
  position: fixed;
  inset: 0;
  background: rgba(10, 25, 30, 0.72);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 2200;
}
.preview-body {
  background: var(--jx-bg-elevated);
  border: 1px solid var(--jx-border);
  border-radius: var(--jx-radius-large);
  padding: 14px;
  max-width: min(920px, 92vw);
  max-height: 88vh;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 14px;
  color: var(--jx-text);
}
.preview-close {
  border: none;
  background: transparent;
  font-size: 20px;
  cursor: pointer;
  color: var(--jx-text-muted);
  line-height: 1;
}
.preview-img {
  max-width: 100%;
  max-height: 74vh;
  object-fit: contain;
  border: 1px solid var(--jx-border);
  border-radius: 6px;
  background: var(--jx-bg);
}

.fade-enter-active, .fade-leave-active { transition: opacity 0.3s; }
.fade-enter-from, .fade-leave-to { opacity: 0; }
</style>
