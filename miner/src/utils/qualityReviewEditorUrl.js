// 智能复核 → 编辑器：在既有编辑器链接上只追加受控的复核参数（契约 docs/vector-result-v1-contract.md §6.3）。
// 编辑器加载成果后会自己重新请求线索并核对修订号，这里的修订号只用于跳转前的版本一致性提示。
export function withReviewParams(editorUrl, { revisionNo, thresholdM2, featureId = null } = {}) {
  if (!editorUrl) return '';
  const url = new URL(editorUrl);
  url.searchParams.set('review', '1');
  if (Number.isSafeInteger(revisionNo) && revisionNo >= 0) url.searchParams.set('review_revision', String(revisionNo));
  if (Number.isFinite(thresholdM2) && thresholdM2 >= 1) url.searchParams.set('review_threshold', String(thresholdM2));
  if (typeof featureId === 'string' && featureId) url.searchParams.set('review_focus', featureId.slice(0, 120));
  return url.toString();
}
