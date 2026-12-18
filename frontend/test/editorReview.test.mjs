import assert from 'node:assert/strict';
import test from 'node:test';

import {
  bindReviewSuspects,
  neighboringReviewSuspect,
  pendingReviewSuspects,
  readReviewContext,
} from '../src/utils/editorReview.mjs';

const payload = (overrides = {}) => ({
  vector_source: 'current',
  revision_no: 3,
  small_area_threshold_m2: 100,
  suspects: [
    { feature_id: 'auto-9-1-00', class_code: 1, area_m2: 4.2, centroid: [100.1, 26.1] },
    { feature_id: 'auto-9-2-00', class_code: 2, area_m2: 12.5, centroid: [100.2, 26.2] },
    { feature_id: 'manual-9-a', class_code: 1, area_m2: 60.0, centroid: [100.3, 26.3] },
  ],
  ...overrides,
});

test('readReviewContext: 没有 review=1 就不是复核跳转', () => {
  assert.equal(readReviewContext('project_id=1&result_id=9'), null);
  assert.equal(readReviewContext('project_id=1&result_id=9&review=true'), null);
  assert.equal(readReviewContext(''), null);
  assert.equal(readReviewContext(undefined), null);
});

test('readReviewContext: 读出修订号、阈值与优先定位的图斑，非法值给 null', () => {
  assert.deepEqual(
    readReviewContext('project_id=1&result_id=9&review=1&review_revision=3&review_threshold=100&review_focus=auto-9-1-00'),
    { revision: 3, threshold: 100, focus: 'auto-9-1-00' },
  );
  assert.deepEqual(readReviewContext('review=1&review_revision=-1&review_threshold=0&review_focus='), { revision: null, threshold: null, focus: null });
  assert.deepEqual(readReviewContext('review=1&review_revision=1.5&review_threshold=abc'), { revision: null, threshold: null, focus: null });
  assert.deepEqual(readReviewContext('review=1'), { revision: null, threshold: null, focus: null });
  // 阈值封顶在接口上限，超长 focus 截断而不是带进请求
  assert.equal(readReviewContext('review=1&review_threshold=5000000').threshold, 1000000);
  assert.equal(readReviewContext(`review=1&review_focus=${'x'.repeat(400)}`).focus.length, 120);
});

test('bindReviewSuspects: 修订号与画布一致才给线索，按 feature_id 去重并丢弃没有身份的', () => {
  const suspects = bindReviewSuspects(payload({
    suspects: [
      { feature_id: 'auto-9-1-00', class_code: 1, area_m2: 4.2, centroid: [100.1, 26.1] },
      { feature_index: 7, class_code: 2, area_m2: 9.9 },
      { feature_id: 'auto-9-1-00', class_code: 3, area_m2: 1.0 },
      { feature_id: 42, class_code: 0, area_m2: 1.0 },
    ],
  }), 3);
  assert.deepEqual(suspects, [{ featureId: 'auto-9-1-00', classCode: 1, areaM2: 4.2, centroid: [100.1, 26.1] }]);

  assert.equal(bindReviewSuspects(payload(), 4), null, '画布已是别的版本');
  assert.equal(bindReviewSuspects(payload({ revision_no: undefined }), 3), null, '响应没带修订号');
  assert.equal(bindReviewSuspects(payload({ revision_no: null }), 3), null, '修订号为空');
  assert.equal(bindReviewSuspects(payload({ vector_source: 'auto', revision_no: 0 }), 0), null, 'auto 线索没有版本约束力');
  assert.equal(bindReviewSuspects(null, 3), null);
  assert.equal(bindReviewSuspects(payload({ suspects: 'x' }), 3), null);
  // 空清单是有效结果：进入复核导航并提示没有线索
  assert.deepEqual(bindReviewSuspects(payload({ suspects: [] }), 3), []);
});

test('pendingReviewSuspects: 只留画布上还在、面积仍小于阈值的线索，顺序不变', () => {
  const suspects = bindReviewSuspects(payload(), 3);
  const areas = new Map([['auto-9-1-00', 4.2], ['auto-9-2-00', 130.4], ['manual-9-a', 8]]);
  const areaOf = (featureId) => areas.get(featureId) ?? null;
  assert.deepEqual(
    pendingReviewSuspects(suspects, 100, areaOf).map((item) => item.featureId),
    ['auto-9-1-00', 'manual-9-a'],
    '被放大到阈值以上的跳过',
  );
  areas.delete('manual-9-a');
  assert.deepEqual(pendingReviewSuspects(suspects, 100, areaOf).map((item) => item.featureId), ['auto-9-1-00'], '已删除的跳过');
  assert.deepEqual(pendingReviewSuspects(suspects, 0, areaOf), [], '阈值无效时不给线索');
  assert.deepEqual(pendingReviewSuspects(null, 100, areaOf), []);
});

test('neighboringReviewSuspect: 相邻、循环、未选中时的落点', () => {
  const pending = bindReviewSuspects(payload(), 3);
  const id = (item) => item.featureId;
  assert.equal(id(neighboringReviewSuspect(pending, 'auto-9-1-00', 1)), 'auto-9-2-00');
  assert.equal(id(neighboringReviewSuspect(pending, 'auto-9-1-00', -1)), 'manual-9-a', '向上越过第一条回到最后一条');
  assert.equal(id(neighboringReviewSuspect(pending, 'manual-9-a', 1)), 'auto-9-1-00', '向下越过最后一条回到第一条');
  assert.equal(id(neighboringReviewSuspect(pending, null, 1)), 'auto-9-1-00', '没选中时向下取第一条');
  assert.equal(id(neighboringReviewSuspect(pending, null, -1)), 'manual-9-a', '没选中时向上取最后一条');
  assert.equal(id(neighboringReviewSuspect(pending, 'auto-9-0-ff', 1)), 'auto-9-1-00', '选中的不是线索');
  assert.equal(neighboringReviewSuspect([], 'auto-9-1-00', 1), null);
  assert.equal(neighboringReviewSuspect(undefined, null, 1), null);
});
