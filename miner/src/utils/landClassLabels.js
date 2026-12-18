// 地物类别中文名的唯一来源。键是后端下发（并写进矢量属性）的英文类名：
// grassland / forest / building / road / bareground / water，顺序即类别编码 0–5。
// 图例、占比表、变化矩阵、复核弹窗都从这里取名，不在组件里各写一份。
export const LAND_CLASS_LABELS = Object.freeze({
  grassland: '草地',
  forest: '林地',
  building: '建筑',
  road: '道路',
  bareground: '裸地',
  water: '水体',
});

export const LAND_CLASS_KEYS = Object.freeze(Object.keys(LAND_CLASS_LABELS));

/** 英文类名 → 中文名；不认识的值（空、其它）原样返回，不吞掉。 */
export function formatLandClass(name) {
  return LAND_CLASS_LABELS[name] || name || '';
}

/** 变化矩阵的表头形如 T1_grassland / T2_forest：去掉期次前缀再取中文名。 */
export function formatMatrixClassLabel(label) {
  const text = String(label || '');
  const key = text.replace(/^T[12]_/, '').toLowerCase();
  return LAND_CLASS_LABELS[key] || key;
}
