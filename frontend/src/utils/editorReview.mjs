// 复核线索导航（纯逻辑，不依赖 maplibre / Vue，node --test 可直接测）。
// 入口参数由 Miner「智能复核」的跳转带来；线索本身在编辑器加载成果后重新向复核接口请求，
// 并以修订号绑定画布。只按 feature_id 定位——下标在保存一版之后就会漂移。
// 契约见 docs/vector-result-v1-contract.md §6.3。
const MAX_THRESHOLD_M2 = 1000000;

/** 从地址里读复核入口参数；不是复核跳转（没有 review=1）返回 null，编辑器按普通方式打开。 */
export function readReviewContext(search = '') {
  const params = new URLSearchParams(typeof search === 'string' ? search : '');
  if (params.get('review') !== '1') return null;
  const revisionValue = params.get('review_revision');
  const revision = revisionValue === null || revisionValue.trim() === '' ? null : Number(revisionValue);
  const threshold = Number(params.get('review_threshold'));
  const focus = params.get('review_focus');
  return {
    revision: Number.isSafeInteger(revision) && revision >= 0 ? revision : null,
    threshold: Number.isFinite(threshold) && threshold >= 1 ? Math.min(threshold, MAX_THRESHOLD_M2) : null,
    focus: typeof focus === 'string' && focus ? focus.slice(0, 120) : null,
  };
}

/**
 * 复核接口的响应与画布版本对得上才返回线索列表，否则返回 null（不进入线索导航）。
 * 线索依据的不是当前版本（vector_source 不是 current）、响应没带修订号或与画布当前版本不同，
 * 都算对不上。没有 feature_id 的线索丢弃，不拿 feature_index 顶替。
 */
export function bindReviewSuspects(payload, currentRevision) {
  if (!payload || payload.vector_source !== 'current' || !Array.isArray(payload.suspects)) return null;
  if (payload.revision_no !== currentRevision) return null;
  const seen = new Set();
  const suspects = [];
  for (const item of payload.suspects) {
    const featureId = typeof item?.feature_id === 'string' ? item.feature_id : '';
    if (!featureId || seen.has(featureId)) continue;
    seen.add(featureId);
    suspects.push({
      featureId,
      classCode: item.class_code,
      areaM2: item.area_m2,
      centroid: Array.isArray(item.centroid) ? item.centroid : null,
    });
  }
  return suspects;
}

/**
 * 画布现状下仍需处理的线索：图斑还在画布上、面积仍小于阈值。保持线索原有顺序。
 * areaOf(featureId) 返回该图斑此刻在画布上的面积（m²），不在画布上返回 null。
 */
export function pendingReviewSuspects(suspects, thresholdM2, areaOf) {
  const threshold = Number(thresholdM2);
  if (!Number.isFinite(threshold) || threshold <= 0) return [];
  return (suspects || []).filter((item) => {
    const area = areaOf(item.featureId);
    return Number.isFinite(area) && area < threshold;
  });
}

/**
 * 上一条 / 下一条。currentFeatureId 在待处理列表里时取相邻的一条（首尾循环）；
 * 不在列表里（没选中、选中的不是线索、或线索刚被处理掉）时，向下取第一条、向上取最后一条。
 */
export function neighboringReviewSuspect(pending, currentFeatureId, direction) {
  if (!pending || !pending.length) return null;
  const index = pending.findIndex((item) => item.featureId === currentFeatureId);
  if (index < 0) return direction < 0 ? pending[pending.length - 1] : pending[0];
  return pending[(index + direction + pending.length) % pending.length];
}
