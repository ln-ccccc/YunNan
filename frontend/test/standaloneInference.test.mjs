import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildStandaloneResultCards,
  standaloneOutcomeMessage,
  summarizeStandaloneJobs,
} from '../src/utils/standaloneInference.mjs';

const job = (overrides = {}) => ({
  id: '3f2a9c1e-7b4d-4e8a-9c01-1234567890ab',
  status: 'succeeded',
  result: {
    display_results: [
      {
        key: '000',
        kind: 'raster',
        tiles: 6,
        failed_tiles: 0,
        before_img: '/api/analysis/standalone_output/3f2a9c1e-7b4d-4e8a-9c01-1234567890ab/000/source.png',
        after_img: '/api/analysis/standalone_output/3f2a9c1e-7b4d-4e8a-9c01-1234567890ab/000/preview.png',
        label_tif: '/api/analysis/standalone_output/3f2a9c1e-7b4d-4e8a-9c01-1234567890ab/000/label.tif',
        overlay_tif: '/api/analysis/standalone_output/3f2a9c1e-7b4d-4e8a-9c01-1234567890ab/000/overlay.tif',
        output_dir: '/runtime/should-not-leak',
      },
      { key: '001', kind: 'picture', tiles: 1, failed_tiles: 0, after_img: '/api/analysis/standalone_output/x/001/preview.png' },
      { key: '002', kind: 'raster' },
    ],
  },
  ...overrides,
});

test('buildStandaloneResultCards turns job results into history-like standalone cards', () => {
  const cards = buildStandaloneResultCards(job(), 'http://127.0.0.1:5008/');

  assert.equal(cards.length, 2, '没有预览图的结果不出卡片');
  assert.equal(cards[0].record_source, 'standalone');
  assert.equal(cards[0].type, '地物分类');
  assert.equal(cards[0].display_index, 1);
  assert.equal(
    cards[0].after_img,
    'http://127.0.0.1:5008/api/analysis/standalone_output/3f2a9c1e-7b4d-4e8a-9c01-1234567890ab/000/preview.png',
  );
  assert.equal(
    cards[0].before_img,
    'http://127.0.0.1:5008/api/analysis/standalone_output/3f2a9c1e-7b4d-4e8a-9c01-1234567890ab/000/source.png',
  );
  // GeoTIFF 保持站内相对地址：下载时由卡片拼后端地址；服务器的物理路径不进卡片
  assert.equal(cards[0].data.standalone.files.label, job().result.display_results[0].label_tif);
  assert.equal(cards[0].data.standalone.files.overlay, job().result.display_results[0].overlay_tif);
  assert.equal(JSON.stringify(cards).includes('should-not-leak'), false);
  assert.equal(cards[0].data.standalone.job_id, job().id);
  // 普通图片（裁剪框）没有 GeoTIFF；没有原图时预览图同时当原图
  assert.equal(cards[1].data.standalone.files, undefined);
  assert.equal(cards[1].before_img, cards[1].after_img);
});

test('buildStandaloneResultCards tolerates empty or malformed jobs', () => {
  assert.deepEqual(buildStandaloneResultCards(null), []);
  assert.deepEqual(buildStandaloneResultCards({ id: 'a', status: 'succeeded', result: null }), []);
  assert.deepEqual(buildStandaloneResultCards({ id: 'a', result: { display_results: 'nope' } }), []);
});

test('summarizeStandaloneJobs counts outcomes and collects the first error', () => {
  const summary = summarizeStandaloneJobs([
    job(),
    job({ id: 'b', status: 'partial_failed', result: { failed_tiles: 3 } }),
    job({ id: 'c', status: 'failed', error: { code: 'X', message: '切片读取失败' } }),
    job({ id: 'd', status: 'cancelled' }),
    job({ id: 'e', status: 'succeeded_with_fallback' }),
  ]);

  assert.deepEqual(
    { total: summary.total, succeeded: summary.succeeded, partial: summary.partial, failed: summary.failed, cancelled: summary.cancelled, completed: summary.completed, failedTiles: summary.failedTiles },
    { total: 5, succeeded: 2, partial: 1, failed: 1, cancelled: 1, completed: 3, failedTiles: 3 },
  );
  assert.equal(summary.firstError, '切片读取失败');
});

test('standaloneOutcomeMessage reads well for each outcome', () => {
  assert.equal(standaloneOutcomeMessage(summarizeStandaloneJobs([])), '');
  assert.equal(standaloneOutcomeMessage(summarizeStandaloneJobs([job()])), '独立地物分类完成，结果已放入历史记录');
  assert.equal(
    standaloneOutcomeMessage(summarizeStandaloneJobs([job({ status: 'partial_failed', result: { failed_tiles: 2 } })])),
    '独立地物分类完成，2 个切片失败（成果中记为无数据）',
  );
  assert.equal(
    standaloneOutcomeMessage(summarizeStandaloneJobs([job({ status: 'failed', error: { message: '显存不足' } })])),
    '独立地物分类失败，未生成结果：显存不足',
  );
  assert.equal(
    standaloneOutcomeMessage(summarizeStandaloneJobs([job({ status: 'cancelled' })])),
    '已取消独立分类，未生成结果',
  );
});
