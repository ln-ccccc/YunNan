// 框选解译区域（2026-12-03）的纯逻辑：地图上拖出的两个角 → 经纬度外包框、限制在影像范围内、
// GeoJSON 面、给用户看的范围与像元数、切片重叠率的可选项。不依赖 maplibre / element-plus，node --test 可直接测。

// 保留 7 位小数（与后端一致；经度 1e-7° 约 1 厘米）
function round(value) {
  return Number(value.toFixed(7));
}

/** 两个角点 [经度, 纬度] → { bbox: [西, 南, 东, 北] }；点相同或坐标无效时返回 null。 */
export function bboxFromCorners(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b)) return null;
  const [lonA, latA] = a;
  const [lonB, latB] = b;
  if (![lonA, latA, lonB, latB].every(Number.isFinite)) return null;
  const west = Math.min(lonA, lonB);
  const east = Math.max(lonA, lonB);
  const south = Math.min(latA, latB);
  const north = Math.max(latA, latB);
  if (west === east || south === north) return null;
  return { bbox: [round(west), round(south), round(east), round(north)] };
}

/** 影像概览四角（左上、右上、右下、左下）的经纬度外包框 [西, 南, 东, 北]。 */
export function imageBounds(coordinates) {
  if (!Array.isArray(coordinates) || coordinates.length < 2) return null;
  const lons = [];
  const lats = [];
  for (const point of coordinates) {
    if (!Array.isArray(point) || !Number.isFinite(point[0]) || !Number.isFinite(point[1])) return null;
    lons.push(point[0]);
    lats.push(point[1]);
  }
  return [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)];
}

/** 把外包框限制在 limits（[西, 南, 东, 北]）之内；没有交集时返回 null。 */
export function clampBbox(bbox, limits) {
  if (!isValidBbox(bbox) || !isValidBbox(limits)) return null;
  const west = Math.max(bbox[0], limits[0]);
  const south = Math.max(bbox[1], limits[1]);
  const east = Math.min(bbox[2], limits[2]);
  const north = Math.min(bbox[3], limits[3]);
  if (west >= east || south >= north) return null;
  return [round(west), round(south), round(east), round(north)];
}

export function isValidBbox(value) {
  return Array.isArray(value) && value.length === 4 && value.every(Number.isFinite)
    && value[0] < value[2] && value[1] < value[3]
    && value[0] >= -180 && value[2] <= 180 && value[1] >= -90 && value[3] <= 90;
}

/** 外包框 → GeoJSON 面（给地图上的选区图层用）。 */
export function bboxPolygon(bbox) {
  const [west, south, east, north] = bbox;
  return {
    type: 'Feature',
    geometry: {
      type: 'Polygon',
      coordinates: [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
    },
    properties: {},
  };
}

/** 给用户看的范围："经度 100.1234°–100.2100°，纬度 25.6000°–25.7500°"；digits 是小数位。 */
export function formatBbox(bbox, digits = 4) {
  if (!isValidBbox(bbox)) return '';
  return `经度 ${bbox[0].toFixed(digits)}°–${bbox[2].toFixed(digits)}°，纬度 ${bbox[1].toFixed(digits)}°–${bbox[3].toFixed(digits)}°`;
}

// Web Mercator 的 x 只与经度有关：影像四角在 Mercator 下是矩形，按 x、y 各自的比例换算最稳
const mercatorX = (lon) => (lon * Math.PI) / 180;
const mercatorY = (lat) => Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));

/**
 * 所选范围在源影像里大约多少像元：概览图的长边封顶 4096，源影像的像元数 = 概览宽 × (显示分辨率 / 原生分辨率)。
 * 返回 { width, height }（整数）或 null（概览信息不全）。只是给用户看的约数，后端按坐标精确换算。
 */
export function estimateRoiPixels(bbox, overview) {
  const bounds = imageBounds(overview?.coordinates);
  if (!isValidBbox(bbox) || !bounds || !overview) return null;
  const imageW = Number(overview.width);
  const imageH = Number(overview.height);
  const native = Number(overview.native_resolution_m);
  const display = Number(overview.display_resolution_m);
  if (!(imageW > 0 && imageH > 0 && native > 0 && display > 0)) return null;
  const imageX0 = mercatorX(bounds[0]);
  const imageX1 = mercatorX(bounds[2]);
  const imageY0 = mercatorY(bounds[1]);
  const imageY1 = mercatorY(bounds[3]);
  const spanX = imageX1 - imageX0;
  const spanY = imageY1 - imageY0;
  if (!(spanX > 0 && spanY > 0)) return null;
  const fractionW = (mercatorX(Math.min(bbox[2], bounds[2])) - mercatorX(Math.max(bbox[0], bounds[0]))) / spanX;
  const fractionH = (mercatorY(Math.min(bbox[3], bounds[3])) - mercatorY(Math.max(bbox[1], bounds[1]))) / spanY;
  const scale = display / native;
  return {
    width: Math.max(1, Math.round(fractionW * imageW * scale)),
    height: Math.max(1, Math.round(fractionH * imageH * scale)),
  };
}

// 切片重叠率（与后端 OVERLAP_CHOICES 一致）。默认 50%：真实 GPU 实验里换 4 个切片起点后整幅一致率平均 93.8%、最差 89.8%，
// 25% / 12.5% 平均 91.1% / 90.1%（最差都是 88.2%），不重叠 86.7%；接缝与矩形伪影 12.5% 起即消失。
export const TILE_OVERLAP_OPTIONS = [
  { value: 0.5, label: '50%（推荐：换切片位置结果最稳）' },
  { value: 0.25, label: '25%' },
  { value: 0.125, label: '12.5%' },
  { value: 0, label: '不重叠（与旧版成果相同）' },
];
export const DEFAULT_TILE_OVERLAP = 0.5;

/** 历史卡片上的范围说明：框选的区域给出经纬度范围，整幅不写。 */
export function describeRoi(roiBbox) {
  return isValidBbox(roiBbox) ? `自定义区域：${formatBbox(roiBbox)}` : '';
}
