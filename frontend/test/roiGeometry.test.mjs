import test from 'node:test';
import assert from 'node:assert/strict';

import {
  DEFAULT_TILE_OVERLAP,
  TILE_OVERLAP_OPTIONS,
  bboxFromCorners,
  bboxPolygon,
  clampBbox,
  describeRoi,
  estimateRoiPixels,
  formatBbox,
  imageBounds,
  isValidBbox,
} from '../src/utils/roiGeometry.mjs';
import { buildStandaloneResultCards } from '../src/utils/standaloneInference.mjs';

// 大理宾川一小块：EPSG:3857 上的 4.8 米影像，四角换算成经纬度（左上、右上、右下、左下）
const overview = {
  available: true,
  width: 3072,
  height: 2048,
  native_resolution_m: 4.29,
  display_resolution_m: 4.29,
  coordinates: [
    [100.70, 25.90],
    [100.80, 25.90],
    [100.80, 25.80],
    [100.70, 25.80],
  ],
  image_url: '/api/analysis/standalone_overview/0123456789abcdef01234567.png',
};

test('两个角点换成外包框：顺序随意，保留 7 位小数，重合或无效时为 null', () => {
  const forward = bboxFromCorners([100.75, 25.85], [100.80, 25.82]);
  assert.deepEqual(forward.bbox, [100.75, 25.82, 100.8, 25.85]);
  const backward = bboxFromCorners([100.80, 25.82], [100.75, 25.85]);
  assert.deepEqual(backward.bbox, forward.bbox);
  assert.equal(bboxFromCorners([100.75, 25.85], [100.75, 25.85]), null);
  assert.equal(bboxFromCorners([100.75, 25.85], [NaN, 25.82]), null);
  assert.equal(bboxFromCorners(null, [100.8, 25.82]), null);
  const rounded = bboxFromCorners([100.12345671, 25.5], [100.2, 25.6]);
  assert.equal(rounded.bbox[0], 100.1234567);
  assert.ok(isValidBbox(rounded.bbox));
});

test('影像四角的外包框与 GeoJSON 面', () => {
  assert.deepEqual(imageBounds(overview.coordinates), [100.7, 25.8, 100.8, 25.9]);
  assert.equal(imageBounds([[100.7, 25.9]]), null);
  assert.equal(imageBounds('x'), null);
  const polygon = bboxPolygon([100.72, 25.82, 100.78, 25.88]);
  assert.equal(polygon.type, 'Feature');
  assert.equal(polygon.geometry.type, 'Polygon');
  assert.deepEqual(polygon.geometry.coordinates[0], [
    [100.72, 25.82], [100.78, 25.82], [100.78, 25.88], [100.72, 25.88], [100.72, 25.82],
  ]);
});

test('拖出影像范围的选框被限制在影像之内；完全在影像外则为 null', () => {
  assert.deepEqual(clampBbox([100.65, 25.85, 100.75, 25.95], imageBounds(overview.coordinates)), [100.7, 25.85, 100.75, 25.9]);
  assert.equal(clampBbox([99.0, 25.0, 99.1, 25.1], imageBounds(overview.coordinates)), null);
  assert.equal(clampBbox([100.65, 25.85, 100.75, 25.95], null), null);
});

test('所选范围约多少像元：按 Mercator 比例换算，整幅等于影像像元数', () => {
  const whole = estimateRoiPixels(imageBounds(overview.coordinates), overview);
  assert.deepEqual(whole, { width: 3072, height: 2048 });
  const half = estimateRoiPixels([100.70, 25.80, 100.75, 25.90], overview);
  assert.deepEqual(half, { width: 1536, height: 2048 });
  // 概览是降采样图时按显示/原生分辨率换算回源影像的像元数
  const downsampled = estimateRoiPixels(imageBounds(overview.coordinates), { ...overview, display_resolution_m: 8.58 });
  assert.deepEqual(downsampled, { width: 6144, height: 4096 });
  assert.equal(estimateRoiPixels([100.7, 25.8, 100.8, 25.9], null), null);
  assert.equal(estimateRoiPixels([100.7, 25.8, 100.8, 25.9], { ...overview, width: 0 }), null);
});

test('范围文案', () => {
  assert.equal(formatBbox([100.75, 25.82, 100.8, 25.85]), '经度 100.7500°–100.8000°，纬度 25.8200°–25.8500°');
  assert.equal(formatBbox([100.75, 25.82, 100.8, 25.85], 3), '经度 100.750°–100.800°，纬度 25.820°–25.850°');
  assert.equal(formatBbox([100.8, 25.82, 100.75, 25.85]), '');
  assert.equal(describeRoi([100.75, 25.82, 100.8, 25.85]), '自定义区域：经度 100.7500°–100.8000°，纬度 25.8200°–25.8500°');
  assert.equal(describeRoi(null), '');
});

test('切片重叠率的可选项与后端一致，默认 50%', () => {
  assert.deepEqual(TILE_OVERLAP_OPTIONS.map((option) => option.value), [0.5, 0.25, 0.125, 0]);
  assert.equal(DEFAULT_TILE_OVERLAP, 0.5);
});

test('历史卡片带上框选范围与重叠率；整幅成果不带范围', () => {
  const job = {
    id: 'job-1',
    status: 'succeeded',
    result: {
      display_results: [
        { key: '000', kind: 'raster', tiles: 4, after_img: '/a/preview.jpg', before_img: '/a/source.jpg',
          label_tif: '/a/label.tif', overlay_tif: '/a/overlay.tif', roi_bbox: [100.75, 25.82, 100.8, 25.85], tile_overlap: 0.5 },
        { key: '001', kind: 'raster', tiles: 36, after_img: '/b/preview.jpg', before_img: '/b/source.jpg',
          label_tif: '/b/label.tif', overlay_tif: '/b/overlay.tif', roi_bbox: null, tile_overlap: 0 },
      ],
    },
  };
  const cards = buildStandaloneResultCards(job, 'http://127.0.0.1:5008/');
  assert.deepEqual(cards[0].data.standalone.roi_bbox, [100.75, 25.82, 100.8, 25.85]);
  assert.equal(cards[0].data.standalone.tile_overlap, 0.5);
  assert.equal(cards[1].data.standalone.roi_bbox, null);
  assert.equal(cards[1].data.standalone.tile_overlap, 0);
});
