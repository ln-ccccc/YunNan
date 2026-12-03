// 编辑器地图的显示分辨率（2026-12-03）：默认定位放到接近影像原生分辨率；放大超过原生时给一句简洁提示。
// 纯逻辑，不依赖 maplibre，node --test 可直接测。
//
// Web Mercator 下 z 级的地面分辨率 = 156543.03 × cos(纬度) / 2^z（米/像素）。底图金字塔切到 max_zoom 级，
// 再放大只是把最后一级瓦片插值拉大；叠加的当年原始影像有自己的原生分辨率（米/像素，地面真米）。

const TILE_METERS_AT_ZOOM_0 = 156543.03392804097;

// 高清影像盖住矿区的面积达到这个比例，画面上"看得清的最小地物"才按它算；只盖一小半时按项目底图算——
// 默认定位若按影像放到 17 级，占画面九成以上的底图就被放大了 4 倍多（2026-12-03 沙盒 2025 年成果实测）
export const IMAGERY_DOMINANT_COVERAGE = 0.5;
// 默认定位离"原生分辨率那一级"最多退到比"铺满画布"小这么多级：生产的小矿山只有 60 ~ 320 米，
// 只按底图原生级别定位（15 级，约 4.8 米/像素）时整座矿只有十几个像素；退 1.5 级后内容仍占铺满时的三分之一以上
export const MAX_LEVELS_BELOW_FIT = 1.5;

function toNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

/** z 级、给定纬度下的地面分辨率（米/像素）。 */
export function groundResolutionAtZoom(zoom, latitude) {
  const z = toNumber(zoom);
  const lat = toNumber(latitude);
  if (z === null || lat === null) return null;
  return (TILE_METERS_AT_ZOOM_0 * Math.cos((lat * Math.PI) / 180)) / 2 ** z;
}

/** 地面分辨率为 meters（米/像素）时的缩放级别（小数）。 */
export function zoomForGroundResolution(meters, latitude) {
  const lat = toNumber(latitude);
  if (toNumber(meters) === null || lat === null || Number(meters) <= 0) return null;
  return Math.log2((TILE_METERS_AT_ZOOM_0 * Math.cos((lat * Math.PI) / 180)) / Number(meters));
}

/** 正在显示的高清影像的显示分辨率（米/像素）：概览长边封顶 4096，降采样后 display 比原生粗；没有 display 用原生。 */
function imageryMetersPerPixel(sourceImagery) {
  if (!sourceImagery?.available) return null;
  const displayed = toNumber(sourceImagery.display_resolution_m) ?? toNumber(sourceImagery.native_resolution_m);
  return displayed !== null && displayed > 0 ? displayed : null;
}

/**
 * 画面上能看清的最小地物尺度：取"盖住矿区面积更大的那一层"的原生分辨率（米/像素）。
 * - 高清影像盖住矿区一半以上（或没有覆盖比例这个信息）：影像与底图里较细的那个，layer 指明是哪一个
 * - 影像只盖住一小半、被隐藏或不可用：项目底图按金字塔的最大级别换算
 * 两样都没有（没有底图、影像信息未到）返回 null。
 */
export function effectiveResolution({ sourceImagery, sourceImageryVisible = true, basemapMaxZoom, latitude } = {}) {
  const imagery = sourceImageryVisible ? imageryMetersPerPixel(sourceImagery) : null;
  const maxZoom = toNumber(basemapMaxZoom);
  const basemap = maxZoom === null ? null : groundResolutionAtZoom(maxZoom, latitude);
  const coverage = toNumber(sourceImagery?.coverage_ratio);
  const imageryDominates = imagery !== null && (basemap === null || coverage === null || coverage >= IMAGERY_DOMINANT_COVERAGE);
  if (imageryDominates && basemap !== null && basemap < imagery) return { meters: basemap, layer: 'basemap' };
  if (imageryDominates) return { meters: imagery, layer: 'imagery' };
  if (basemap !== null && basemap > 0) return { meters: basemap, layer: 'basemap' };
  return null;
}

/** effectiveResolution 的米/像素；算不出来为 null。 */
export function effectiveMetersPerPixel(context) {
  return effectiveResolution(context)?.meters ?? null;
}

/**
 * 默认定位的缩放级别（小数）：内容铺满画布时是 fitZoom；原生分辨率那一级（nativeZoom）比它近就停在原生那一级；
 * 原生那一级太远（小矿山）时最多比铺满退 MAX_LEVELS_BELOW_FIT 级，保证内容在画面里看得清。
 * fitZoom 或原生分辨率算不出来时返回 null，由调用方沿用自己的做法。
 */
export function defaultLocateZoom({ fitZoom, ...context } = {}) {
  const fit = toNumber(fitZoom);
  if (fit === null) return null;
  // 定位成果时，局部影像即使覆盖率低，也仍是成果作业区域的分辨率参考。
  const imagery = context.sourceImageryVisible !== false ? imageryMetersPerPixel(context.sourceImagery) : null;
  const nativeZoom = zoomForGroundResolution(imagery ?? effectiveMetersPerPixel(context), context?.latitude);
  if (nativeZoom === null) return null;
  return Math.max(0, Math.min(fit, Math.max(nativeZoom, fit - MAX_LEVELS_BELOW_FIT)));
}

/**
 * 当前画面是否已放大超过原生分辨率。tolerance：画面分辨率不到原生的这个比例才算超过——
 * 默认 0.7，即放大超过约 1.4 倍才提示。默认定位停在原生那一级时不提示；小矿山的保底定位明显超过原生时，
 * 提示从打开起就写在说明栏里（一句、常驻，不弹窗）。
 */
export function isBeyondNative({ zoom, latitude, nativeMeters, tolerance = 0.7 } = {}) {
  const resolution = groundResolutionAtZoom(zoom, latitude);
  const native = toNumber(nativeMeters);
  if (resolution === null || native === null || native <= 0) return false;
  return resolution < native * tolerance;
}

/** 给用户看的分辨率："1.10"、"4.3"、"0.13"。 */
export function formatMeters(meters, digits = 2) {
  const value = toNumber(meters);
  if (value === null) return '';
  return value >= 1 ? value.toFixed(digits) : value.toFixed(digits + 1);
}

/** 超过原生分辨率时的那一句提示（原生分辨率未知时省略括号）。layer 是 effectiveResolution 给出的 'imagery' | 'basemap'。 */
export function beyondNativeHint(nativeMeters, layer = 'imagery') {
  const native = formatMeters(nativeMeters);
  const subject = layer === 'basemap' ? '底图' : '影像';
  return `已放大超过${subject}原生分辨率${native ? `（约 ${native} 米/像素）` : ''}，再放大只是插值、不会更清晰`;
}
