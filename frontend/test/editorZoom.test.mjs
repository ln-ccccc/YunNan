import test from 'node:test';
import assert from 'node:assert/strict';

import {
  beyondNativeHint,
  defaultLocateZoom,
  effectiveMetersPerPixel,
  effectiveResolution,
  formatMeters,
  groundResolutionAtZoom,
  isBeyondNative,
  zoomForGroundResolution,
} from '../src/utils/editorZoom.mjs';

// 云南大理一带（北纬 26.5°）：项目底图切到 15 级，约 4.28 米/像素（地面）；当年原始影像约 1.10 米/像素
const LATITUDE = 26.5;
const sourceImagery = {
  available: true,
  native_resolution_m: 1.1,
  display_resolution_m: 1.1,
};
const basemapOnly = { sourceImagery: { available: false, reason: '未找到当年原始影像' }, basemapMaxZoom: 15, latitude: LATITUDE };
const imageryCovering = (coverage) => ({ sourceImagery: { ...sourceImagery, coverage_ratio: coverage }, basemapMaxZoom: 15, latitude: LATITUDE });

function closeTo(actual, expected, tolerance = 1e-3) {
  assert.ok(Math.abs(actual - expected) <= tolerance * expected, `${actual} ≈ ${expected}`);
}

test('Web Mercator 地面分辨率与缩放级别互算', () => {
  closeTo(groundResolutionAtZoom(0, 0), 156543.03392804097);
  closeTo(groundResolutionAtZoom(15, LATITUDE), 4.277);
  closeTo(groundResolutionAtZoom(19, LATITUDE), 0.267);
  assert.equal(groundResolutionAtZoom('abc', LATITUDE), null);
  assert.equal(groundResolutionAtZoom(15, null), null);
  closeTo(zoomForGroundResolution(groundResolutionAtZoom(17.3, LATITUDE), LATITUDE), 17.3);
  assert.equal(zoomForGroundResolution(0, LATITUDE), null);
  assert.equal(zoomForGroundResolution(null, LATITUDE), null);
});

test('画面上能看清的最小地物：按盖住矿区面积更大的那一层', () => {
  // 影像盖住整个矿区：影像与底图里较细的那个（影像）；layer 指明取自哪一层
  closeTo(effectiveMetersPerPixel(imageryCovering(1)), 1.1);
  assert.deepEqual(effectiveResolution(imageryCovering(1)), { meters: 1.1, layer: 'imagery' });
  // 影像只盖住 6%（2026-12-03 沙盒 2025 年成果的真实情况）：按底图——默认定位若按影像放到 17 级，
  // 占画面九成的底图就被放大 4 倍多
  closeTo(effectiveMetersPerPixel(imageryCovering(0.06)), 4.277);
  assert.deepEqual(effectiveResolution(imageryCovering(0.06)), { meters: groundResolutionAtZoom(15, LATITUDE), layer: 'basemap' });
  // 正好一半按影像；没有覆盖比例这个信息时也按较细的那个
  closeTo(effectiveMetersPerPixel(imageryCovering(0.5)), 1.1);
  closeTo(effectiveMetersPerPixel({ sourceImagery, basemapMaxZoom: 15, latitude: LATITUDE }), 1.1);
  // 影像隐藏或不可用：底图
  closeTo(effectiveMetersPerPixel({ sourceImagery, sourceImageryVisible: false, basemapMaxZoom: 15, latitude: LATITUDE }), 4.277);
  closeTo(effectiveMetersPerPixel(basemapOnly), 4.277);
  // 没有底图：影像；影像比底图还粗时取较细的（底图）
  closeTo(effectiveMetersPerPixel({ sourceImagery, basemapMaxZoom: null, latitude: LATITUDE }), 1.1);
  assert.deepEqual(effectiveResolution({ sourceImagery: { ...sourceImagery, native_resolution_m: 9, display_resolution_m: 9 }, basemapMaxZoom: 15, latitude: LATITUDE }),
    { meters: groundResolutionAtZoom(15, LATITUDE), layer: 'basemap' });
  // 概览长边封顶 4096 被降采样时，画面上实际显示的是 display 分辨率
  closeTo(effectiveMetersPerPixel({
    sourceImagery: { ...sourceImagery, display_resolution_m: 2.2 }, basemapMaxZoom: 15, latitude: LATITUDE,
  }), 2.2);
  assert.equal(effectiveResolution({ sourceImagery: null, basemapMaxZoom: undefined, latitude: LATITUDE }), null);
  assert.equal(effectiveMetersPerPixel(), null);
});

test('默认定位比完整适配退半级，且不超过可用影像的原生级别一级', () => {
  const nativeImagery = zoomForGroundResolution(1.1, LATITUDE); // 约 17 级
  closeTo(defaultLocateZoom({ ...imageryCovering(1), fitZoom: 14 }), 13.5);
  closeTo(defaultLocateZoom({ ...imageryCovering(0.06), fitZoom: 18.1 }), Math.min(17.6, nativeImagery + 1));
  closeTo(defaultLocateZoom({ ...imageryCovering(1), fitZoom: 25 }), nativeImagery + 1);
  closeTo(defaultLocateZoom({ ...basemapOnly, fitZoom: 20.3 }), 16);
  closeTo(defaultLocateZoom({ ...imageryCovering(0.06), sourceImageryVisible: false, fitZoom: 16.9 }), 16);
  // 无可用分辨率时仍完整适配范围；地图最小缩放为 0。
  closeTo(defaultLocateZoom({ sourceImagery: null, basemapMaxZoom: null, latitude: LATITUDE, fitZoom: 17 }), 16.5);
  assert.equal(defaultLocateZoom({ ...basemapOnly, fitZoom: 0.2 }), 0);
  assert.equal(defaultLocateZoom({ ...imageryCovering(1), latitude: 100, fitZoom: 17 }), 16.5);
  assert.equal(defaultLocateZoom({ ...imageryCovering(1), fitZoom: Infinity }), null);
  assert.equal(defaultLocateZoom({ ...imageryCovering(1), fitZoom: null }), null);
  assert.equal(defaultLocateZoom(), null);
});

test('放大超过原生分辨率约 1.4 倍才提示', () => {
  // 底图原生 15 级：15 级不提示，15.4 级（保底定位可能落在这里）也不提示；再放大一级开始提示
  assert.equal(isBeyondNative({ zoom: 15, latitude: LATITUDE, nativeMeters: 4.277 }), false);
  assert.equal(isBeyondNative({ zoom: 15.4, latitude: LATITUDE, nativeMeters: 4.277 }), false);
  assert.equal(isBeyondNative({ zoom: 16, latitude: LATITUDE, nativeMeters: 4.277 }), true);
  assert.equal(isBeyondNative({ zoom: 20, latitude: LATITUDE, nativeMeters: 4.277 }), true);
  // 影像原生 1.10 米：17 级（约 1.07 米/像素）不提示；19 级提示
  assert.equal(isBeyondNative({ zoom: 17, latitude: LATITUDE, nativeMeters: 1.1 }), false);
  assert.equal(isBeyondNative({ zoom: 19, latitude: LATITUDE, nativeMeters: 1.1 }), true);
  // 原生分辨率未知时不提示
  assert.equal(isBeyondNative({ zoom: 22, latitude: LATITUDE, nativeMeters: null }), false);
  assert.equal(isBeyondNative({ zoom: null, latitude: LATITUDE, nativeMeters: 1.1 }), false);
});

test('分辨率与提示文案', () => {
  assert.equal(formatMeters(1.1), '1.10');
  assert.equal(formatMeters(4.277), '4.28');
  assert.equal(formatMeters(0.134), '0.134');
  assert.equal(formatMeters(null), '');
  assert.equal(beyondNativeHint(1.1), '已放大超过影像原生分辨率（约 1.10 米/像素），再放大只是插值、不会更清晰');
  assert.equal(beyondNativeHint(4.277, 'basemap'), '已放大超过底图原生分辨率（约 4.28 米/像素），再放大只是插值、不会更清晰');
  assert.equal(beyondNativeHint(null), '已放大超过影像原生分辨率，再放大只是插值、不会更清晰');
});
