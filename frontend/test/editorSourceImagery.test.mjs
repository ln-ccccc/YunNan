import assert from 'node:assert/strict';
import test from 'node:test';

import {
  SOURCE_IMAGERY_LAYER_ID,
  describeSourceImagery,
  sourceImageryBeforeId,
  sourceImageryCoverageState,
  sourceImagerySpec,
} from '../src/utils/editorSourceImagery.mjs';

const meta = {
  available: true,
  year: 2025,
  image_url: '/api/projects/19/classification-results/4/source-imagery.png?v=abc',
  coordinates: [[100.33, 25.65], [100.35, 25.65], [100.35, 25.64], [100.33, 25.64]],
  native_resolution_m: 1.12,
  display_resolution_m: 1.12,
};

test('imagery layer goes above the basemap and below the first editing layer', () => {
  const layers = [
    { id: 'editor-background' },
    { id: 'project-basemap' },
    { id: 'gl-draw-polygon-fill-inactive.cold' },
    { id: 'gl-draw-line.cold' },
  ];
  assert.equal(sourceImageryBeforeId(layers), 'gl-draw-polygon-fill-inactive.cold');
  assert.equal(sourceImageryBeforeId([{ id: 'editor-background' }]), undefined);
  assert.equal(sourceImageryBeforeId(null), undefined);
});

test('spec resolves the image URL against the backend and keeps four corners', () => {
  const spec = sourceImagerySpec(meta, 'http://10.0.0.5:5008/');
  assert.equal(spec.source.type, 'image');
  assert.equal(spec.source.url, 'http://10.0.0.5:5008/api/projects/19/classification-results/4/source-imagery.png?v=abc');
  assert.equal(spec.source.coordinates.length, 4);
  assert.equal(spec.layer.id, SOURCE_IMAGERY_LAYER_ID);
});

test('unavailable or malformed imagery yields no layer', () => {
  assert.equal(sourceImagerySpec({ available: false }, 'http://x/'), null);
  assert.equal(sourceImagerySpec({ ...meta, coordinates: [[1, 2]] }, 'http://x/'), null);
  assert.equal(sourceImagerySpec({ ...meta, coordinates: [[1, 'a'], [1, 2], [1, 2], [1, 2]] }, 'http://x/'), null);
});

test('description states year and native resolution, or why it is missing', () => {
  assert.equal(describeSourceImagery(meta), '2025 年原始影像 · 原生约 1.12 m/像元');
  assert.match(describeSourceImagery({ ...meta, display_resolution_m: 2.4 }), /显示已降采样至 2\.40 m/);
  assert.match(describeSourceImagery({ available: false, reason: '2025 年原始影像文件缺失' }), /文件缺失，当前仅显示项目底图/);
  assert.equal(describeSourceImagery(null), '');
});

test('partial coverage says how much of the mine has imagery and flags the bar', () => {
  const partial = { ...meta, coverage_ratio: 0.0567 };
  assert.equal(describeSourceImagery(partial), '2025 年原始影像 · 原生约 1.12 m/像元 · 仅覆盖矿区约 6%，其余区域只有项目底图');
  assert.equal(sourceImageryCoverageState(partial), 'partial');
  assert.equal(sourceImageryCoverageState({ ...meta, coverage_ratio: 0.98 }), 'full');
  // 接口没给覆盖率（旧缓存）时不误报
  assert.equal(sourceImageryCoverageState(meta), 'unknown');
  assert.equal(describeSourceImagery(meta), '2025 年原始影像 · 原生约 1.12 m/像元');
  assert.equal(sourceImageryCoverageState({ available: false }), 'unavailable');
  assert.equal(sourceImageryCoverageState(null), 'unavailable');
});
