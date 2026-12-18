<template>
  <transition name="fade">
    <div v-if="visible" class="modal-overlay" @click.self="$emit('close')">
      <div class="modal-content glass-panel">
        <div class="modal-header">
          <h3>全矿山变化趋势统计</h3>
          <button type="button" class="close-btn" @click="$emit('close')">×</button>
        </div>

        <div class="toolbar">
          <select v-model="selectedClassName" :disabled="loading" class="select">
            <option v-for="opt in classOptions" :key="opt.key" :value="opt.key">
              {{ opt.label }}
            </option>
          </select>
          <select v-model="selectedDirection" :disabled="loading" class="select">
            <option value="upward">上升</option>
            <option value="downward">下降</option>
            <option value="stable">稳定</option>
            <option value="all">全部</option>
          </select>
          <button type="button" class="btn" :disabled="loading" @click="emitRefresh">
            {{ loading ? '加载中...' : '刷新统计' }}
          </button>
          <button type="button" class="btn primary" :disabled="loading || !report || filtersChanged || Boolean(error)" @click="emitExport">
            导出 CSV
          </button>
        </div>

        <p v-if="filtersChanged">筛选条件已更改，请刷新统计后导出。</p>
        <div v-if="error" class="error-msg">{{ error }}</div>

        <div v-if="report" class="summary-grid">
          <div class="summary-item">
            <div class="label">矿山总数</div>
            <div class="value">{{ report.mine_total || 0 }}</div>
          </div>
          <div class="summary-item">
            <div class="label">可统计矿山数</div>
            <div class="value">{{ report.coverage?.matrix_ready_count || 0 }}</div>
          </div>
          <div class="summary-item">
            <div class="label">缺少两期分类占比</div>
            <div class="value">{{ report.coverage?.matrix_missing_count || 0 }}</div>
          </div>
          <!-- 升降只统计可比矿山：两期解译范围的空间交集（共同有效范围）够大的才算 -->
          <div class="summary-item" data-testid="comparable-card">
            <div class="label">可比矿山数</div>
            <div class="value">{{ report.coverage?.comparable_count || 0 }}</div>
          </div>
          <div class="summary-item" data-testid="incomparable-card">
            <div class="label">不可比矿山数</div>
            <div class="value warn">{{ report.coverage?.incomparable_count || 0 }}</div>
          </div>
          <div class="summary-item" data-testid="unknown-card">
            <div class="label">可比性未判定</div>
            <div class="value">{{ report.coverage?.comparability_unknown_count || 0 }}</div>
          </div>
          <div class="summary-item">
            <div class="label">{{ currentClassLabel }}上升数</div>
            <div class="value">{{ report.class_trends?.selected_class?.upward_count || 0 }}</div>
          </div>
          <div class="summary-item compact">
            <div class="label">{{ currentClassLabel }}下降数</div>
            <div class="value">{{ report.class_trends?.selected_class?.downward_count || 0 }}</div>
          </div>
          <div class="summary-item compact">
            <div class="label">{{ currentClassLabel }}稳定数</div>
            <div class="value">{{ report.class_trends?.selected_class?.stable_count || 0 }}</div>
          </div>
        </div>

        <div class="table-title">{{ tableTitle }}</div>
        <p v-if="selectedRows.length" class="area-note">
          可比性的依据是「两期解译范围的空间交集 ÷ 矿区面积」，即「两期共同有效范围」占矿区的比例；
          低于提醒值 {{ warnPercent }} 的矿山标为「不可比」：两期占比各自描述的是不同范围的地物，相减没有含义，
          因此不计入上面的上升 / 下降 / 稳定，只单独计数。变化分析只在共同有效范围内成立，范围见矿山详情「变化矩阵」。
          解译范围只说明图斑覆盖了矿区多大范围，不代表解译准确率。
          地类占比以当年的解译范围为分母；未修订年份的地类面积按当期分类占比乘矿山面积估算，已修订年份取图斑面积。
        </p>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>FID</th>
                <th>矿山名称</th>
                <th>起始年份</th>
                <th>结束年份</th>
                <th>解译范围占矿区（起 → 止）</th>
                <th>两期共同有效范围</th>
                <th>起始占比(%)</th>
                <th>结束占比(%)</th>
                <th>占比变化(百分点)</th>
                <th>矿山面积(km²)</th>
                <th>起始面积(km²)</th>
                <th>结束面积(km²)</th>
                <th>变化面积(km²)</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in selectedRows" :key="row.fid" :data-comparability="comparability(row)">
                <td>{{ row.fid }}</td>
                <td>{{ row.mine_name || '-' }}</td>
                <td>{{ row.start_year }}</td>
                <td>{{ row.end_year }}</td>
                <td class="coverage-cell" :class="{ 'coverage-warn': comparability(row) === 'incomparable' }">{{ formatCoverageCell(row) }}</td>
                <td class="coverage-cell" :class="{ 'coverage-warn': comparability(row) === 'incomparable' }">{{ formatCommonValidCell(row) }}</td>
                <!-- 不可比的矿山：各年占比只描述当年的解译范围，两期不能相减，不给升降 -->
                <td :class="{ 'muted-cell': comparability(row) !== 'comparable' }" :title="comparability(row) === 'comparable' ? null : '只描述当年的解译范围'">{{ formatNum(row.start_percent, 2) }}</td>
                <td :class="{ 'muted-cell': comparability(row) !== 'comparable' }" :title="comparability(row) === 'comparable' ? null : '只描述当年的解译范围'">{{ formatNum(row.end_percent, 2) }}</td>
                <td :class="comparability(row) === 'comparable' ? deltaClass(row.delta_percent) : 'muted-cell'">
                  {{ formatDeltaCell(row) }}
                  <span v-if="comparability(row) === 'incomparable'" class="tag-incomparable" data-testid="incomparable-tag">共同有效范围不足</span>
                  <span v-else-if="comparability(row) === 'unknown'" class="tag-unknown" data-testid="unknown-tag">可比性未判定</span>
                </td>
                <td>{{ formatAreaKm2(deriveMineAreaKm2(row)) }}</td>
                <td>{{ formatAreaKm2(getStartAreaKm2(row)) }}</td>
                <td>{{ formatAreaKm2(getEndAreaKm2(row)) }}</td>
                <td :class="comparability(row) === 'comparable' ? deltaClass(getDeltaAreaKm2(row)) : 'muted-cell'">{{ formatAreaKm2(getDeltaAreaKm2(row)) }}</td>
              </tr>
              <tr v-if="!selectedRows.length">
                <td colspan="13" class="empty">{{ emptyText }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </transition>
</template>

<script setup>
import { computed, ref, watch } from 'vue';
import { formatRatioClass } from './mineDetailPresentation.js';
import { comparability, formatCommonValidCell, formatCoverageCell, formatDeltaCell, warnPercentText } from './trendCoverage.js';
import { toFiniteOrNull } from '../utils/displayHelpers.js';

const props = defineProps({
  visible: Boolean,
  loading: Boolean,
  error: String,
  report: Object
});

const emit = defineEmits(['close', 'refresh', 'export']);

const selectedClassName = ref('bareground');
const selectedDirection = ref('all');

const classOptions = computed(() => {
  const fromApi = props.report?.available_classes;
  const classes = Array.isArray(fromApi) && fromApi.length
    ? fromApi : ['grassland', 'forest', 'building', 'road', 'bareground', 'water'];
  return classes.map(item => typeof item === 'string' ? { key: item, label: formatRatioClass(item) } : item);
});

watch(
  () => props.report?.filters,
  (filters) => {
    if (!filters) return;
    if (filters.class_name) selectedClassName.value = filters.class_name;
    if (filters.direction) selectedDirection.value = filters.direction;
  },
  { deep: true, immediate: true }
);

const filtersChanged = computed(() => {
  const filters = props.report?.filters;
  return Boolean(filters && (filters.class_name !== selectedClassName.value || filters.direction !== selectedDirection.value));
});

const currentClassLabel = computed(() => {
  const key = props.report?.filters?.class_name || selectedClassName.value;
  const hit = classOptions.value.find(i => i.key === key);
  return hit?.label || key;
});

const selectedRows = computed(() => props.report?.tables?.selected_class_rows || []);
// 共同有效范围低于提醒值（后端按配置下发）的矿山不可比；没配提醒值时后端不判可比性
const warnPercent = computed(() => warnPercentText(props.report?.coverage_warn_ratio));

const directionLabel = computed(() => {
  const direction = props.report?.filters?.direction || selectedDirection.value;
  if (direction === 'upward') return '上升';
  if (direction === 'downward') return '下降';
  if (direction === 'stable') return '稳定';
  return '全部';
});

const tableTitle = computed(() => `${currentClassLabel.value}占比${directionLabel.value}的矿山明细`);

const emptyText = computed(() => {
  if (!props.report) return '暂无统计结果';
  const ready = Number(props.report?.coverage?.matrix_ready_count || 0);
  if (ready === 0) return '暂无可统计的分类比例数据';
  return '暂无符合当前筛选条件的记录';
});

const emitRefresh = () => {
  emit('refresh', {
    class_name: selectedClassName.value,
    direction: selectedDirection.value
  });
};

const emitExport = () => {
  emit('export', {
    class_name: selectedClassName.value,
    direction: selectedDirection.value
  });
};

// null/undefined/'' 表示缺失，Number(null) 会变成 0，须先排除
const toFinite = toFiniteOrNull;

const deltaClass = (v) => {
  const n = toFinite(v);
  if (n === null) return '';
  return n > 0 ? 'upward' : (n < 0 ? 'downward' : '');
};

const formatNum = (v, digits = 2) => {
  const n = toFinite(v);
  return n !== null ? n.toFixed(digits) : '-';
};

const deriveMineAreaKm2 = (row) => {
  const directKm2 = toFinite(row?.mine_area_km2);
  if (directKm2 !== null) return directKm2;
  const m2 = toFinite(row?.mine_area_m2 ?? row?.mine_area);
  if (m2 !== null) return m2 / 1e6;
  return null;
};

const percentToAreaKm2 = (percent, mineAreaKm2) => {
  const p = toFinite(percent);
  if (p === null || mineAreaKm2 === null) return null;
  return (p / 100) * mineAreaKm2;
};

const getStartAreaKm2 = (row) => {
  const direct = toFinite(row?.start_area_km2);
  if (direct !== null) return direct;
  return percentToAreaKm2(row?.start_percent, deriveMineAreaKm2(row));
};

const getEndAreaKm2 = (row) => {
  const direct = toFinite(row?.end_area_km2);
  if (direct !== null) return direct;
  return percentToAreaKm2(row?.end_percent, deriveMineAreaKm2(row));
};

const getDeltaAreaKm2 = (row) => {
  const direct = toFinite(row?.delta_area_km2);
  if (direct !== null) return direct;
  const s = getStartAreaKm2(row);
  const e = getEndAreaKm2(row);
  if (s === null || e === null) return null;
  return e - s;
};

const formatAreaKm2 = (v) => {
  const n = toFinite(v);
  return n !== null ? n.toFixed(4) : '无数据';
};
</script>

<style scoped>
.modal-overlay {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  left: 0;
  background: rgba(0, 0, 0, 0.6);
  z-index: 3200;
  display: flex;
  align-items: center;
  justify-content: center;
}

.modal-content {
  width: min(1000px, 92vw);
  max-height: 86vh;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  background: #0a1929;
  border: 1px solid #4ecdc4;
}

.glass-panel {
  background: rgba(255, 255, 255, 0.03);
  border-radius: 8px;
  padding: 12px;
}

.modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.close-btn {
  background: none;
  border: none;
  color: #fff;
  font-size: 22px;
  cursor: pointer;
}

.toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.btn {
  border: 1px solid rgba(255, 255, 255, 0.2);
  background: rgba(255, 255, 255, 0.06);
  color: #fff;
  border-radius: 6px;
  padding: 6px 12px;
  cursor: pointer;
}

.btn.primary {
  background: rgba(78, 205, 196, 0.2);
  border-color: rgba(78, 205, 196, 0.5);
  color: #4ecdc4;
}

.select {
  border: 1px solid rgba(255, 255, 255, 0.2);
  background: rgba(255, 255, 255, 0.06);
  color: #fff;
  border-radius: 6px;
  padding: 6px 10px;
}

.select option {
  color: #fff;
  background: #0a1929;
}

.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(120px, 1fr));
  gap: 8px;
  margin-bottom: 12px;
}

.summary-item {
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 6px;
  padding: 8px;
  background: rgba(0, 0, 0, 0.2);
}

.summary-item.compact .value {
  font-size: 16px;
}

.summary-item .value.warn {
  color: #e5a24a;
}

.label {
  color: #8da3b6;
  font-size: 12px;
}

.value {
  margin-top: 4px;
  font-size: 18px;
  color: #4ecdc4;
  font-weight: 600;
}

.area-note {
  margin: 4px 0 8px;
  font-size: 13px;
  line-height: 1.5;
}

.table-title {
  margin-bottom: 8px;
  font-size: 14px;
  color: #fff;
}

.table-wrap {
  overflow: auto;
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 6px;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  min-width: 1400px;
}

/* 某一期影像只盖住矿区一部分：这一行的升降不可比 */
.data-table .coverage-cell {
  white-space: nowrap;
}

/* 不可比 / 未判定的矿山：占比只描述当年的解译范围，弱化显示，不给升降 */
.data-table .muted-cell {
  opacity: 0.5;
}

.data-table .coverage-warn,
.tag-incomparable {
  color: #e5a24a;
  font-weight: 600;
}

.tag-unknown,
.tag-incomparable {
  margin-left: 6px;
  white-space: nowrap;
  padding: 1px 6px;
  border: 1px solid rgba(229, 162, 74, 0.6);
  border-radius: 4px;
  font-size: 11px;
}

.tag-unknown {
  color: #8da3b6;
  font-weight: 500;
  border-color: rgba(141, 163, 182, 0.6);
}

.data-table th,
.data-table td {
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  padding: 8px;
  text-align: left;
  font-size: 12px;
}

.data-table th {
  background: rgba(255, 255, 255, 0.04);
  color: #8da3b6;
}

.downward {
  color: #ff7675;
  font-weight: 600;
}

.upward {
  color: #00b894;
  font-weight: 600;
}

.empty {
  text-align: center;
  color: #8da3b6;
}

.error-msg {
  color: #ff7675;
  margin-bottom: 8px;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s;
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>
