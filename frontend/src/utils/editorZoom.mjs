// 编辑器地图的显示分辨率（2026-12-03）：默认定位放到接近影像原生分辨率；放大超过原生时给一句简洁提示。
// 纯逻辑，不依赖 maplibre，node --test 可直接测。
//
// Web Mercator 下 z 级的地面分辨率 = 156543.03 × cos(纬度) / 2^z（米/像素）。底图金字塔切到 max_zoom 级，
// 再放大只是把最后一级瓦片插值拉大；叠加的当年原始影像有自己的原生分辨率（米/像素，地面真米）。

const TILE_METERS_AT_ZOOM_0 = 156543.03392804097;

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

/**
 * 画面上能看清的最小地物尺度（米/像素）：取"正在显示的图层"里最细的那个。
 * - 高清影像勾选显示时用它的显示分辨率（概览长边封顶 4096，降采样后 display 比原生粗；没有 display 用原生）
 * - 项目底图按金字塔的最大级别换算
 * 两样都没有（没有底图、影像信息未到）返回 null。
 */
export function effectiveMetersPerPixel({ sourceImagery, sourceImageryVisible = true, basemapMaxZoom, latitude } = {}) {
  const candidates = [];
  if (sourceImageryVisible && sourceImagery?.available) {
    const displayed = toNumber(sourceImagery.display_resolution_m) ?? toNumber(sourceImagery.native_resolution_m);
    if (displayed !== null && displayed > 0) candidates.push(displayed);
  }
  const maxZoom = toNumber(basemapMaxZoom);
  if (maxZoom !== null) {
    const basemap = groundResolutionAtZoom(maxZoom, latitude);
    if (basemap !== null && basemap > 0) candidates.push(basemap);
  }
  return candidates.length ? Math.min(...candidates) : null;
}

/**
 * 默认定位的最大缩放级别：取最接近"画面分辨率 = 影像原生分辨率"的那一级（与原生相差不到 1.4 倍）。
 * 算不出来（没有底图也没有影像信息）返回 null，由调用方沿用自己的上限。
 */
export function defaultLocateMaxZoom({ sourceImagery, basemapMaxZoom, latitude } = {}) {
  const meters = effectiveMetersPerPixel({ sourceImagery, sourceImageryVisible: true, basemapMaxZoom, latitude });
  const zoom = zoomForGroundResolution(meters, latitude);
  return zoom === null ? null : Math.max(0, Math.round(zoom));
}

/**
 * 当前画面是否已放大超过影像原生分辨率。tolerance：画面分辨率不到原生的这个比例才算超过——
 * 默认 0.7，即放大超过约 1.4 倍才提示，默认定位那一级（与原生相差不到 1.4 倍）不会一上来就提示。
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

/** 超过原生分辨率时的那一句提示（原生分辨率未知时省略括号）。 */
export function beyondNativeHint(nativeMeters) {
  const native = formatMeters(nativeMeters);
  return `已放大超过影像原生分辨率${native ? `（约 ${native} 米/像素）` : ''}，再放大只是插值、不会更清晰`;
}
