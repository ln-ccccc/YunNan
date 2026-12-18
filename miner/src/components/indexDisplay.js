// 矿山详情里四个指数页签的展示逻辑（纯函数，便于单测）。
// 数据来自后端 index_series 的读出口径：每个点带来源（imported 历史导入 / computed 系统计算）
// 与统计周期（year–year_end、label），条目带 origin / sources / definition。

export const ORIGIN_LABELS = {
  imported: '历史导入',
  computed: '系统计算',
  mixed: '历史导入 + 系统计算',
  missing: '暂无数据',
};

const CODES = { ndvi: 'NDVI', ndbi: 'NDBI', ndwi: 'NDWI', ndsi: 'NDSI' };
const COLORS = { ndvi: '#246c59', ndbi: '#96611b', ndwi: '#286b9a', ndsi: '#a34e3e' };

const finite = (value) => (typeof value === 'number' && Number.isFinite(value) ? value : null);

function pointKey(point) {
  return `${point.year}-${point.year_end ?? point.year}`;
}

// 时间轴：两种来源的周期合并后按（起始年、结束年）排序
export function buildIndexChart(entry, indexKey) {
  const points = (entry?.data || []).filter((point) => finite(point.value) !== null);
  const periods = new Map();
  for (const point of points) {
    const key = pointKey(point);
    if (!periods.has(key)) {
      periods.set(key, {
        key,
        year: Number(point.year),
        year_end: Number(point.year_end ?? point.year),
        label: point.label || (point.year_end && point.year_end !== point.year ? `${point.year}–${point.year_end}` : String(point.year)),
        imported: null,
        computed: null,
      });
    }
    const period = periods.get(key);
    // 旧文件没有 origin：按条目的 source_file 判断（project_inference 是系统计算）
    const origin = point.origin || (entry?.source_file === 'project_inference' ? 'computed' : 'imported');
    period[origin] = point.value;
  }
  const ordered = [...periods.values()].sort((a, b) => a.year - b.year || a.year_end - b.year_end);
  const color = COLORS[indexKey] || COLORS.ndvi;
  const hasImported = ordered.some((period) => period.imported !== null);
  const hasComputed = ordered.some((period) => period.computed !== null);
  const series = [];
  if (hasImported) {
    series.push({
      name: ORIGIN_LABELS.imported,
      type: 'line',
      data: ordered.map((period) => period.imported),
      // 历史导入的每个点是一个统计周期的均值（多为一期两年）：周期之间没有观测，用折线相连，
      // 平滑曲线会画出数据里没有的起伏
      smooth: false,
      lineStyle: { color, width: 3, type: hasComputed ? 'dashed' : 'solid' },
      itemStyle: { color, borderType: hasComputed ? 'dashed' : 'solid' },
    });
  }
  if (hasComputed) {
    series.push({
      name: ORIGIN_LABELS.computed,
      type: 'line',
      data: ordered.map((period) => period.computed),
      smooth: !hasImported,
      lineStyle: { color, width: 3 },
      itemStyle: { color },
    });
  }
  return {
    labels: ordered.map((period) => period.label),
    series,
  };
}

// 同一周期两种来源都有：说明统计口径（采用系统计算值）
export function hasSharedPeriods(entry) {
  const seen = new Set();
  for (const point of entry?.data || []) {
    const key = pointKey(point);
    if (seen.has(key)) return true;
    seen.add(key);
  }
  return false;
}

function joinPeriods(periods) {
  const list = (periods || []).filter(Boolean);
  if (!list.length) return '';
  return list.length > 4 ? `${list[0]} … ${list[list.length - 1]}（共 ${list.length} 期）` : list.join('、');
}

// 条目的来源说明（给使用人看的一句话到几句话）
export function describeIndexSources(entry) {
  const sources = (entry?.sources || []).filter((item) => item && typeof item === 'object');
  const parts = [];
  // 同一座矿山先后导入过多份表时，最近一次排在最前：当前的值就是它给的
  const imported = sources.filter((item) => item.origin === 'imported')
    .sort((a, b) => String(b.imported_at || '').localeCompare(String(a.imported_at || '')));
  imported.forEach((item, order) => {
    if (item.legacy) {
      parts.push('历史迁移数据（只保留了周期起始年，原始周期未记录）');
    } else if (order === 0) {
      parts.push(`历史导入：${item.file || 'Excel'}${item.periods?.length ? `，${joinPeriods(item.periods)}` : ''}`);
    } else {
      parts.push(`更早的导入：${item.file || 'Excel'}`);
    }
  });
  for (const item of sources.filter((one) => one.origin === 'computed')) {
    parts.push('系统计算：解译平台「光谱指数计算」，取矿山边界内有效像元的均值（单年）');
  }
  if (!parts.length) {
    // 旧文件没有来源记录：按条目的 source_file 兜底
    if (entry?.source_file === 'project_inference') parts.push('系统计算：解译平台「光谱指数计算」');
    else if (entry?.source_file) parts.push(`历史导入：${entry.source_file}`);
  }
  return [...new Set(parts)].join('；');
}

export function indexOriginLabel(entry) {
  return ORIGIN_LABELS[entry?.origin] || ORIGIN_LABELS.missing;
}

// 来源徽标（「历史导入」）后面跟的说明：说明开头与徽标重复时去掉，不写成"历史导入 · 历史导入：…"
export function indexSourceDetail(entry) {
  const text = describeIndexSources(entry);
  const label = indexOriginLabel(entry);
  return text.startsWith(`${label}：`) ? text.slice(label.length + 1) : text;
}

// 定义与读法：后端随条目下发（definition）；旧数据没有时只给通用说明，不编造业务解释
export function describeIndexDefinition(entry, selectedTab) {
  const code = CODES[selectedTab?.toLowerCase()] || selectedTab;
  const definition = entry?.definition;
  if (definition?.formula) {
    return `${code} = ${definition.formula}。${definition.reading || ''}`;
  }
  return `${code} 取值 −1～1。`;
}

export function indexNoDataText(entry, selectedTab) {
  const code = CODES[selectedTab?.toLowerCase()] || selectedTab;
  if (entry?.message) return entry.message;
  return `暂无真实的 ${code} 数据：这个项目还没有导入过历史数据，也没有系统计算结果。可在项目工作台「指数数据」里导入历史 Excel。`;
}

export const INDEX_COLORS = COLORS;
