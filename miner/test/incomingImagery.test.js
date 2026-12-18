import assert from 'node:assert/strict';
import test from 'node:test';

import {
  describeIncomingImagery,
  fileExtension,
  formatBytes,
  groundResolutionM,
  isImageryCandidate,
  resolutionLevel,
  yearFromFilename,
} from '../src/projectWorkspace/incomingImagery.js';

// r02 验收用的真实登记影像（EPSG:4326，859×642，约 1.08 米/像素）
const real2022 = {
  type: 'raster',
  candidate: 'incoming/r09-real-424-2022.tif',
  filename: 'r09-real-424-2022.tif',
  size_bytes: 1421513,
  crs: 'EPSG:4326',
  width: 859,
  height: 642,
  bounds: [100.337088, 25.638344, 100.346304, 25.645232],
  intersects_mines: true,
};

test('地面分辨率：经纬度影像按纬度换算成米', () => {
  const resolution = groundResolutionM(real2022);
  assert.ok(resolution > 1.0 && resolution < 1.2, `约 1.1 米/像素，实际 ${resolution}`);
});

test('地面分辨率：Web 墨卡托底图按中心纬度换算成地面真米', () => {
  // 生产 Level 15 底图：3857 下 4.777 米/像素，在北纬 25.6° 约 4.3 米/像素
  const level15 = {
    crs: 'WGS 84 / Pseudo-Mercator', width: 99, height: 61,
    bounds: [11169747.72, 2954639.89, 11170220.67, 2954931.3],
  };
  const resolution = groundResolutionM(level15);
  assert.ok(resolution > 4.1 && resolution < 4.5, `约 4.3 米/像素，实际 ${resolution}`);
});

test('地面分辨率：信息不足时返回 null，不编造数字', () => {
  assert.equal(groundResolutionM(null), null);
  assert.equal(groundResolutionM({ ...real2022, bounds: undefined }), null);
  assert.equal(groundResolutionM({ ...real2022, width: 0 }), null);
});

test('清晰度分档与给用户的说明', () => {
  assert.equal(resolutionLevel(0.5), 'sharp');
  assert.equal(resolutionLevel(2), 'medium');
  assert.equal(resolutionLevel(4.3), 'coarse');
  assert.equal(resolutionLevel(null), 'unknown');
  const fine = describeIncomingImagery(real2022);
  assert.equal(fine.level, 'sharp');
  assert.match(fine.note, /清晰度足够/);
  assert.equal(fine.coverageOk, true);
  assert.equal(fine.pixelText, '859×642 像素');
  const coarse = describeIncomingImagery({
    ...real2022, width: 90, height: 70, crs: 'EPSG:4326', intersects_mines: false,
  });
  assert.equal(coarse.level, 'coarse');
  assert.match(coarse.note, /明显发虚/);
  assert.match(coarse.coverageText, /不相交/);
});

test('文件名里的唯一年份用作默认年份；多个年份或没有就不猜', () => {
  assert.equal(yearFromFilename('r09-real-424-2022.tif'), 2022);
  assert.equal(yearFromFilename('大理2022_2025合成.tif'), null);
  assert.equal(yearFromFilename('影像.tif'), null);
});

test('只有影像类栅格文件进入“从导入目录选择”，已登记的由调用方剔除', () => {
  assert.equal(isImageryCandidate(real2022), true);
  assert.equal(isImageryCandidate({ ...real2022, type: 'tileset' }), false);
  assert.equal(isImageryCandidate({ ...real2022, filename: 'readme.txt' }), false);
  assert.equal(fileExtension('A.TIFF'), 'tiff');
  assert.equal(fileExtension('noext'), '');
});

test('文件大小用业务人员熟悉的单位', () => {
  assert.equal(formatBytes(1421513), '1.4 MB');
  assert.equal(formatBytes(512), '512 B');
  assert.equal(formatBytes(3 * 1024 ** 3), '3.0 GB');
  assert.equal(formatBytes(1536 * 1024), '1.5 MB');
  assert.equal(formatBytes(200 * 1024), '200 KB');
  assert.equal(formatBytes(-1), '');
});
