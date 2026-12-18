// 智能复核「细碎阈值」的取值规则与记忆。
// 阈值本身由后端按请求计算（quality_review.small_area_threshold_m2），这里只管三件事：
// 给出几档常用值、把平方米折成亩方便判断、按项目记住上次用的值（不每次都回到 100 m²）。

export const DEFAULT_SMALL_AREA_THRESHOLD_M2 = 100;      // 与后端 DEFAULT_SMALL_AREA_THRESHOLD_M2 一致
export const MAX_SMALL_AREA_THRESHOLD_M2 = 1_000_000;    // 与后端 MAX_SMALL_AREA_THRESHOLD_M2 一致
// 快捷档：100 m² 约一个篮球场的一半；5000 m² 约 7.5 亩。覆盖从高分影像小图斑到粗影像大片误判
export const THRESHOLD_PRESETS_M2 = [100, 500, 1000, 5000];

const STORAGE_PREFIX = 'yunnan.qualityReview.threshold.';
const MU_PER_SQUARE_METER = 1 / 666.6666667;

export function isValidThreshold(value) {
  const number = Number(value);
  return Number.isFinite(number) && number >= 1 && number <= MAX_SMALL_AREA_THRESHOLD_M2;
}

function storageKey(projectId) {
  return `${STORAGE_PREFIX}${projectId}`;
}

/** 读某项目上次用的阈值；没记过、记坏了或存储不可用，都回到默认值。storage 传 localStorage 一类的对象。 */
export function readRememberedThreshold(storage, projectId) {
  if (!storage || projectId === null || projectId === undefined || projectId === '') return DEFAULT_SMALL_AREA_THRESHOLD_M2;
  try {
    const raw = storage.getItem(storageKey(projectId));
    return isValidThreshold(raw) && raw !== null && raw !== '' ? Number(raw) : DEFAULT_SMALL_AREA_THRESHOLD_M2;
  } catch {
    return DEFAULT_SMALL_AREA_THRESHOLD_M2;
  }
}

/** 记住某项目这次用的阈值。存储不可用（隐私模式、配额满）时静默放弃，不影响筛查本身。 */
export function rememberThreshold(storage, projectId, value) {
  if (!storage || !isValidThreshold(value)) return false;
  if (projectId === null || projectId === undefined || projectId === '') return false;
  try {
    storage.setItem(storageKey(projectId), String(Math.round(Number(value) * 100) / 100));
    return true;
  } catch {
    return false;
  }
}

/** 平方米 → 亩，保留两位小数：100 m² ≈ 0.15 亩，5000 m² = 7.50 亩。 */
export function formatMu(squareMeters) {
  const number = Number(squareMeters);
  if (!Number.isFinite(number)) return '--';
  return `${(number * MU_PER_SQUARE_METER).toFixed(2)} 亩`;
}
