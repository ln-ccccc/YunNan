import test from 'node:test';
import assert from 'node:assert/strict';

import {
  beyondNativeHint,
  defaultLocateMaxZoom,
  effectiveMetersPerPixel,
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

test('画面上最细的图层：高清影像显示时用它的分辨率，隐藏或不可用时退回项目底图', () => {
  closeTo(effectiveMetersPerPixel({ sourceImagery, basemapMaxZoom: 15, latitude: LATITUDE }), 1.1);
  closeTo(effectiveMetersPerPixel({ sourceImagery, sourceImageryVisible: false, basemapMaxZoom: 15, latitude: LATITUDE }), 4.277);
  closeTo(effectiveMetersPerPixel(basemapOnly), 4.277);
  // 概览长边封顶 4096 被降采样时，画面上实际显示的是 display 分辨率
  closeTo(effectiveMetersPerPixel({
    sourceImagery: { ...sourceImagery, display_resolution_m: 2.2 }, basemapMaxZoom: 15, latitude: LATITUDE,
  }), 2.2);
  assert.equal(effectiveMetersPerPixel({ sourceImagery: null, basemapMaxZoom: undefined, latitude: LATITUDE }), null);
  assert.equal(effectiveMetersPerPixel(), null);
});

test('默认定位取最接近影像原生分辨率的那一级；算不出来为 null', () => {
  assert.equal(defaultLocateMaxZoom({ sourceImagery, basemapMaxZoom: 15, latitude: LATITUDE }), 17);
  assert.equal(defaultLocateMaxZoom(basemapOnly), 15);
  assert.equal(defaultLocateMaxZoom({ sourceImagery: null, basemapMaxZoom: null, latitude: LATITUDE }), null);
  // 影像比底图还粗时取较细的那个（底图原生级别）
  assert.equal(defaultLocateMaxZoom({
    sourceImagery: { available: true, native_resolution_m: 9, display_resolution_m: 9 }, basemapMaxZoom: 15, latitude: LATITUDE,
  }), 15);
});

test('放大超过原生分辨率约 1.4 倍才提示；默认定位那一级不会一上来就提示', () => {
  // 底图原生 15 级：默认定位就是 15 级，不提示；再放大两级开始提示
  assert.equal(isBeyondNative({ zoom: 15, latitude: LATITUDE, nativeMeters: 4.277 }), false);
  assert.equal(isBeyondNative({ zoom: 16, latitude: LATITUDE, nativeMeters: 4.277 }), true);
  assert.equal(isBeyondNative({ zoom: 20, latitude: LATITUDE, nativeMeters: 4.277 }), true);
  // 影像原生 1.10 米：默认定位 17 级（约 1.07 米/像素）不提示；19 级提示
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
  assert.equal(beyondNativeHint(null), '已放大超过影像原生分辨率，再放大只是插值、不会更清晰');
});
