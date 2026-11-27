import { formatDateTime } from '../utils/formatDate.js';

export function buildClassificationItems(changeMatrixData) {
  const images = changeMatrixData?.images || {};
  const items = [];
  if (images.old) {
    items.push({
      key: 'old',
      title: '前期地物分类',
      year: changeMatrixData?.old_year ?? null,
      url: images.old,
    });
  }
  if (images.new) {
    items.push({
      key: 'new',
      title: '当前地物分类',
      year: changeMatrixData?.new_year ?? null,
      url: images.new,
    });
  }
  return items;
}

export function buildMatrixYearLabels(changeMatrixData) {
  return {
    old: changeMatrixData?.old_year ?? '前期',
    new: changeMatrixData?.new_year ?? '当前',
  };
}


const JOB_STATUS_TEXT = {
  succeeded: '成功',
  succeeded_with_fallback: '成功(CPU回退)',
  partial_failed: '部分失败',
  failed: '失败',
  cancelled: '已取消',
  running: '运行中',
  queued: '排队中',
};

export function formatImagerySize(bytes) {
  // Number(null) 是 0 而非 NaN：null/undefined/空串先挡掉再数值化
  if (bytes === null || bytes === undefined || bytes === '') return '未知大小';
  const size = Number(bytes);
  if (!Number.isFinite(size) || size < 0) return '未知大小';
  if (size >= 1024 * 1024 * 1024) return `${(size / (1024 * 1024 * 1024)).toFixed(2)}GB`;
  if (size >= 1024 * 1024) return `${(size / (1024 * 1024)).toFixed(1)}MB`;
  if (size >= 1024) return `${(size / 1024).toFixed(1)}KB`;
  return `${size}B`;
}

export function formatImageryTime(iso) {
  if (!iso) return '时间未知';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '时间未知';
  return formatDateTime(date);
}

/**
 * 原始影像溯源列表行（MineDetailModal 原始影像标签页）：
 * 文件缺失的行保留但标记不可下载（溯源要能看到"曾用过哪个输入"）。
 */
export function buildOriginalImageryItems(originalImageryData) {
  const rawItems = originalImageryData?.items;
  if (!Array.isArray(rawItems)) return [];
  return rawItems.map((item) => ({
    key: `${item.job_id}-${item.year ?? 'na'}`,
    jobId: item.job_id,
    title: item.year ? `原始影像（${item.year}）` : '原始影像（未知年份）',
    filename: item.filename || '未知文件名',
    sizeText: item.file_exists ? formatImagerySize(item.size_bytes) : '文件缺失',
    timeText: formatImageryTime(item.created_at),
    statusText: JOB_STATUS_TEXT[item.job_status] || item.job_status || '未知状态',
    downloadable: Boolean(item.file_exists && item.job_id),
    previewable: Boolean(item.has_preview && item.preview_url),
    previewUrl: item.preview_url || null,
    // 高保真预览（2026-11-01 后续项③）：imagery preview 端点实时降采样 tif 原件
    hdPreviewable: Boolean(item.file_exists && item.storage_key),
    storageKey: item.storage_key || null,
    year: item.year ?? null,
  }));
}

/**
 * 溯源面板构建（M3）：traceability 聚合 → 渲染行。
 * 历年成果行（图 URL + 占比 + 图斑数）按年倒序；占比序列与修订行随年份挂接。
 */
export function buildTraceabilityYears(traceability) {
  const years = traceability?.years;
  if (!Array.isArray(years)) return [];
  return [...years]
    .sort((a, b) => (b.year ?? 0) - (a.year ?? 0))
    .map((entry) => ({
      key: `${entry.year}-${entry.result_id}`,
      year: entry.year ?? null,
      resultId: entry.result_id ?? null,
      vectorStatus: entry.vector_status ?? null,
      featureCount: entry.feature_count ?? 0,
      resultImage: entry.result_image_url || null,
      sourceImage: entry.source_image_url || null,
      classRatio: entry.class_ratio_percent || null,
      topClass: entry.class_ratio_percent
        ? Object.entries(entry.class_ratio_percent).sort((a, b) => b[1] - a[1])[0]?.[0] || null
        : null,
      revisionCount: Array.isArray(entry.revisions) ? entry.revisions.length : 0,
      revisions: (entry.revisions || []).map((r) => ({
        key: `${entry.year}-${r.revision_no}-${r.created_at || ''}`,
        label: `v${r.revision_no}`,
        action: r.action || '',
        actor: r.actor || '',
        time: r.created_at || '',
      })),
    }));
}

const RATIO_CLASS_LABELS = {
  grassland: '草地', forest: '林地', building: '建筑', road: '道路', bareground: '裸地', water: '水体',
};

export function formatRatioClass(name) {
  return RATIO_CLASS_LABELS[name] || name || '';
}

/**
 * 变化矩阵相对"当前有效成果"的状态说明（2026-11-24）。
 * 溯源接口的 change_matrix_state：revised（已按人工修订重算）/ inference（没有人工修订，
 * 推理矩阵即正确口径）/ revised_empty（有一期图斑为空）/ unavailable（结构性无法计算）/
 * pending（后台重算中）。前两者不需要提示；其余三类把后端给的 change_matrix_note 原样
 * 显示。pending 而页面上还挂着一张旧矩阵时，明确说明下表是重算前的内容——此前矩阵
 * 文件里是什么就显示什么，用户无从知道它是否反映了人工修订。
 * 返回 { state, note }，note 为空串表示不提示。
 */
export function changeMatrixStateNote(traceability, changeMatrixData) {
  const state = traceability?.change_matrix_state || null;
  const note = String(traceability?.change_matrix_note || '').trim();
  if (!note) return { state, note: '' };
  const showsStaleMatrix = state === 'pending' && Boolean(changeMatrixData?.has_change_matrix);
  return { state, note: showsStaleMatrix ? `${note}。下表是重算前的内容，仅供参考。` : note };
}

const finiteOrNull = (value) => {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
};

export function formatAreaM2(value) {
  const num = finiteOrNull(value);
  if (num === null) return '未知';
  if (num >= 10000) return `${(num / 10000).toFixed(2)} 公顷`;
  return `${num.toFixed(0)} m²`;
}

const formatRatio = (value) => {
  const num = finiteOrNull(value);
  return num === null ? '无法计算（缺矿区边界）' : `${(num * 100).toFixed(1)}%`;
};

/**
 * 变化矩阵覆盖范围说明（2026-11-28）：矩阵只统计两期共同有效且在矿区内的区域。
 * 返回 { lines, note, warn, legacy }；没有 coverage 的旧矩阵标记 legacy（两期未对齐）。
 */
export function buildMatrixCoverage(changeMatrixData) {
  if (!changeMatrixData?.has_change_matrix) return null;
  const coverage = changeMatrixData.coverage;
  if (!coverage) {
    return {
      legacy: true,
      lines: [],
      note: '该矩阵为旧版结果：两期影像未做空间对齐，数值不可靠，请重新计算变化矩阵后再使用。',
      warn: true,
    };
  }
  const oldYear = coverage.old_year ?? changeMatrixData.old_year ?? '前期';
  const newYear = coverage.new_year ?? changeMatrixData.new_year ?? '当前';
  const lines = [
    { label: '矿区面积', value: formatAreaM2(coverage.roi_area_m2) },
    { label: `${oldYear} 年有效覆盖`, value: `${formatAreaM2(coverage.old_valid_area_m2)}（${formatRatio(coverage.old_valid_ratio)}）` },
    { label: `${newYear} 年有效覆盖`, value: `${formatAreaM2(coverage.new_valid_area_m2)}（${formatRatio(coverage.new_valid_ratio)}）` },
    { label: '两期共同有效', value: `${formatAreaM2(coverage.common_valid_area_m2)}（${formatRatio(coverage.common_valid_ratio)}）` },
  ];
  const threshold = finiteOrNull(changeMatrixData.coverage_warn_ratio);
  const ratio = finiteOrNull(coverage.common_valid_ratio);
  const warn = threshold !== null && ratio !== null && ratio < threshold;
  const note = warn
    ? `${coverage.note || ''} 两期共同有效区域仅占矿区 ${(ratio * 100).toFixed(1)}%，低于提醒值 ${(threshold * 100).toFixed(0)}%，请勿据此判断整个矿区的变化。`
    : (coverage.note || '变化矩阵仅反映两期共同有效区域，不代表整个矿区。');
  return { legacy: false, lines, note: note.trim(), warn };
}

/** 某一行（旧年类别）在共同有效区内是否有样本：无样本时显示"无样本"而不是 0%。 */
export function matrixRowHasSamples(changeMatrixData, rowIndex) {
  const areas = changeMatrixData?.area_m2;
  if (!Array.isArray(areas) || !Array.isArray(areas[rowIndex])) return true;
  return areas[rowIndex].some((value) => Number(value) > 0);
}

/** 占比序列 → 堆叠时序数据行（每类一行，按年取值），供简单条形/表格渲染 */
export function buildRatioSeriesRows(traceability) {
  const series = traceability?.ratio_series;
  const years = series?.years;
  const percent = series?.series_percent;
  if (!Array.isArray(years) || !years.length || !percent || typeof percent !== 'object') return [];
  return Object.entries(percent)
    .filter(([, values]) => Array.isArray(values))
    .map(([name, values]) => ({
      name,
      label: RATIO_CLASS_LABELS[name] || name,
      // 缺失年份保持 NaN，由界面显示 '--'，不伪装成 0%
      values: years.map((_, index) => Number(values[index] ?? NaN)),
    }));
}
