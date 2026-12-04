import assert from 'node:assert/strict';
import test from 'node:test';

import { withReviewParams } from '../src/utils/qualityReviewEditorUrl.js';

const editor = 'http://127.0.0.1:23000/classification-results/editor?project_id=106&result_id=27&source=interpretation';

test('复核跳转只追加受控参数，保留既有链接内容', () => {
  const url = new URL(withReviewParams(editor, { revisionNo: 0, thresholdM2: 100, featureId: 'auto-27-3-00' }));
  assert.equal(url.origin + url.pathname, 'http://127.0.0.1:23000/classification-results/editor');
  assert.equal(url.searchParams.get('project_id'), '106');
  assert.equal(url.searchParams.get('result_id'), '27');
  assert.equal(url.searchParams.get('source'), 'interpretation');
  assert.equal(url.searchParams.get('review'), '1');
  assert.equal(url.searchParams.get('review_revision'), '0');
  assert.equal(url.searchParams.get('review_threshold'), '100');
  assert.equal(url.searchParams.get('review_focus'), 'auto-27-3-00');
});

test('缺失或非法的修订号、阈值、图斑编号不带进链接', () => {
  const params = new URL(withReviewParams(editor, { revisionNo: null, thresholdM2: 0, featureId: 42 })).searchParams;
  assert.equal(params.get('review'), '1');
  assert.equal(params.has('review_revision'), false);
  assert.equal(params.has('review_threshold'), false);
  assert.equal(params.has('review_focus'), false);
  assert.equal(new URL(withReviewParams(editor, { revisionNo: -1, thresholdM2: Number.NaN })).searchParams.has('review_revision'), false);
  // 没有定位目标时只带阈值，不带空的 focus
  const whole = new URL(withReviewParams(editor, { revisionNo: 3, thresholdM2: 50 })).searchParams;
  assert.equal(whole.get('review_threshold'), '50');
  assert.equal(whole.has('review_focus'), false);
});

test('没有编辑器链接时不编造地址', () => {
  assert.equal(withReviewParams('', { revisionNo: 1, thresholdM2: 100 }), '');
  assert.equal(withReviewParams(undefined, { revisionNo: 1 }), '');
});
