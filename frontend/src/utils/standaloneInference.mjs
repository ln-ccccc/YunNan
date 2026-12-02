// 独立地物分类（解译平台「地物分类」没匹配到矿山、或裁剪框裁出的图片）的任务结果 →
// 展示卡片与提示文案。纯逻辑，不依赖 axios/element-plus，node --test 可直接测。
import { backendAssetUrl } from './interpretationContext.mjs';

/**
 * 把一个独立分类任务的展示结果转成历史卡片（与历史列表里的记录同构：
 * record_source='standalone'，data.standalone 里带可下载的 GeoTIFF 地址）。
 */
export function buildStandaloneResultCards(job, backendBaseUrl = '') {
  const jobId = job?.id;
  const results = Array.isArray(job?.result?.display_results) ? job.result.display_results : [];
  return results
    .filter((item) => item?.after_img)
    .map((item, index) => {
      const standalone = {
        job_id: jobId,
        kind: item.kind ?? null,
        tiles: item.tiles ?? null,
        failed_tiles: item.failed_tiles ?? 0,
        roi_bbox: Array.isArray(item.roi_bbox) ? item.roi_bbox : null,
        tile_overlap: item.tile_overlap ?? null,
      };
      if (item.label_tif) {
        standalone.files = { label: item.label_tif, overlay: item.overlay_tif || null };
      }
      return {
        id: `standalone-${jobId}-${item.key}`,
        record_source: 'standalone',
        type: '地物分类',
        display_index: index + 1,
        before_img: backendAssetUrl(backendBaseUrl, item.before_img || item.after_img),
        after_img: backendAssetUrl(backendBaseUrl, item.after_img),
        data: { standalone },
      };
    });
}

/** 一批独立分类任务的结果汇总（用于提示文案与断言）。 */
export function summarizeStandaloneJobs(jobs = []) {
  const summary = { total: jobs.length, succeeded: 0, partial: 0, failed: 0, cancelled: 0, failedTiles: 0, firstError: '' };
  for (const job of jobs) {
    if (job?.status === 'cancelled') {
      summary.cancelled += 1;
    } else if (job?.status === 'failed') {
      summary.failed += 1;
      if (!summary.firstError) summary.firstError = job?.error?.message || '推理失败';
    } else if (job?.status === 'partial_failed') {
      summary.partial += 1;
      summary.failedTiles += Number(job?.result?.failed_tiles) || 0;
    } else if (job?.status === 'succeeded' || job?.status === 'succeeded_with_fallback') {
      summary.succeeded += 1;
    } else {
      summary.failed += 1;
      if (!summary.firstError) summary.firstError = `任务状态异常：${job?.status}`;
    }
  }
  summary.completed = summary.succeeded + summary.partial;
  return summary;
}

/** 独立分类部分的提示文案；没有独立分类任务时返回空串。 */
export function standaloneOutcomeMessage(summary) {
  if (!summary || summary.total === 0) return '';
  if (summary.completed === 0) {
    if (summary.cancelled > 0 && summary.failed === 0) return '已取消独立分类，未生成结果';
    return `独立地物分类失败，未生成结果${summary.firstError ? `：${summary.firstError.slice(0, 120)}` : ''}`;
  }
  if (summary.partial > 0) {
    return `独立地物分类完成，${summary.failedTiles} 个切片失败（成果中记为无数据）`;
  }
  return '独立地物分类完成，结果已放入历史记录';
}
