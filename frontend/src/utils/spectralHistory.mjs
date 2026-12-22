import { backendAssetUrl } from './interpretationContext.mjs';

/** 光谱历史的展示规则。契约样例见 tests/fixtures/project-hub-v1/spectral-*.json。 */

export function spectralHistoryTitle(projectId) {
  return projectId ? '本项目光谱历史' : '全部光谱历史';
}

/** 历史列表的记录 → 页面卡片：补组号，站内相对地址拼成后端绝对地址；旧记录缺图时保持为空。 */
export function buildSpectralHistoryCards(items = [], baseUrl = '') {
  return items.map((item, index) => ({
    ...item,
    display_index: index + 1,
    before_img: backendAssetUrl(baseUrl, item.before_img),
    after_img: backendAssetUrl(baseUrl, item.after_img),
  }));
}

/** 是否有逐矿明细可展开：新记录看 fid_count，旧记录看内联的 fid_stats。 */
export function hasSpectralDetail(data) {
  if (!data || typeof data !== 'object') return false;
  if (Array.isArray(data.fid_stats) && data.fid_stats.length) return true;
  return Number.isSafeInteger(data.fid_count) && data.fid_count > 0;
}

/** 明细接口响应（或旧记录内联明细）→ 表格行；缺失或损坏按空处理。 */
export function spectralDetailRows(detail) {
  if (!Array.isArray(detail?.fid_stats)) return [];
  return detail.fid_stats
    .filter(row => row && (Number.isSafeInteger(row.fid) || (typeof row.fid === 'string' && row.fid.trim())))
    .map(({ fid, pixel_count, mean }) => ({
      fid,
      pixel_count: Number.isSafeInteger(pixel_count) && pixel_count >= 0 ? pixel_count : null,
      mean: typeof mean === 'number' || typeof mean === 'string' ? mean : null,
    }));
}

/** 历史读取失败的原因：优先服务端原话（如“项目不存在”），其余给通用提示。 */
export function spectralHistoryErrorText(error, fallback = '历史记录读取失败，请刷新重试') {
  return error?.response?.data?.msg || error?.message || fallback;
}
