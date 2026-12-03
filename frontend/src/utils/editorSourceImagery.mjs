// 编辑器近距离底图（2026-11-28）：成果当年的原始影像，以 image source 叠在项目底图之上、
// 编辑图层之下。纯逻辑放在这里（组件里 import 了 maplibre 的 Map，内置 Map 会被遮蔽）。

export const SOURCE_IMAGERY_SOURCE_ID = 'result_source_imagery';
export const SOURCE_IMAGERY_LAYER_ID = 'result-source-imagery';

// 影像要插在底图类图层之上、编辑/绘制图层之下：返回第一个不属于底图类的图层 id，
// 没有则返回 undefined（放到最上层，此时也没有可遮挡的编辑图层）
const BASE_LAYER_IDS = new Set(['editor-background', 'project-basemap', SOURCE_IMAGERY_LAYER_ID]);

export function sourceImageryBeforeId(styleLayers) {
  const layers = Array.isArray(styleLayers) ? styleLayers : [];
  const next = layers.find((layer) => layer && !BASE_LAYER_IDS.has(layer.id));
  return next ? next.id : undefined;
}

function validCoordinates(coordinates) {
  return Array.isArray(coordinates)
    && coordinates.length === 4
    && coordinates.every((point) => Array.isArray(point)
      && point.length === 2
      && point.every((value) => Number.isFinite(Number(value))));
}

export function sourceImagerySpec(meta, baseUrl) {
  if (!meta?.available || !meta.image_url || !validCoordinates(meta.coordinates)) return null;
  const url = new URL(meta.image_url, baseUrl).toString();
  return {
    source: {
      type: 'image',
      url,
      coordinates: meta.coordinates.map(([lon, lat]) => [Number(lon), Number(lat)]),
    },
    layer: {
      id: SOURCE_IMAGERY_LAYER_ID,
      type: 'raster',
      source: SOURCE_IMAGERY_SOURCE_ID,
      paint: { 'raster-opacity': 1, 'raster-fade-duration': 0 },
    },
  };
}

// 影像只盖住矿区一部分时必须说清楚：其余区域只有项目底图。
// 2026-12-01 用户在编辑器里看到一条清楚带、其余全是马赛克，页面上没有任何说明——
// 那一年的登记影像只盖住矿区约 6%。低于九成即按“部分覆盖”提示。
export const SOURCE_IMAGERY_PARTIAL_RATIO = 0.9;

// 'unavailable'：没有高清影像；'partial'：只盖住一部分；'full'：基本盖住；'unknown'：接口没给覆盖率
export function sourceImageryCoverageState(meta) {
  if (!meta?.available) return 'unavailable';
  const ratio = Number(meta.coverage_ratio);
  if (!Number.isFinite(ratio)) return 'unknown';
  return ratio < SOURCE_IMAGERY_PARTIAL_RATIO ? 'partial' : 'full';
}

// 工具区的影像说明：来源年份 + 原生分辨率；不可用时说明原因（退回项目底图）
export function describeSourceImagery(meta) {
  if (!meta) return '';
  if (!meta.available) {
    return `高清影像不可用：${meta.reason || '未找到当年原始影像'}，当前仅显示项目底图`;
  }
  const native = Number(meta.native_resolution_m);
  const display = Number(meta.display_resolution_m);
  const parts = [`${meta.year} 年原始影像`];
  if (Number.isFinite(native)) parts.push(`原生约 ${native.toFixed(2)} m/像元`);
  if (Number.isFinite(display) && Number.isFinite(native) && display > native * 1.05) {
    parts.push(`显示已降采样至 ${display.toFixed(2)} m`);
  }
  const ratio = Number(meta.coverage_ratio);
  if (Number.isFinite(ratio) && ratio < 1) {
    parts.push(`仅覆盖矿区约 ${(ratio * 100).toFixed(0)}%，其余区域只有项目底图`);
  }
  return parts.join(' · ');
}
