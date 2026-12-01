import { toFiniteOrNull } from '../utils/displayHelpers.js';

/**
 * 趋势表里每一行的「解译范围」与「可比性」。
 * 地类占比以当年的解译范围为分母。两期解译范围不重叠或重叠不足时，两期占比相减没有含义
 * （2026-12-01 真实数据：某矿 2025 年只盖住 5.7%，表里曾写「裸地 66.87% → 0.98%」）。
 * 可比性由后端按两期解译范围的空间交集（共同有效范围）判定，前端只负责呈现。
 */

const percent = (value) => `${(value * 100).toFixed(1)}%`;

/** 'comparable' 可比 / 'incomparable' 不可比 / 'unknown' 无从判断（没有共同有效范围数据或没配提醒值）。 */
export function comparability(row) {
  if (row?.comparable === true) return 'comparable';
  if (row?.comparable === false) return 'incomparable';
  return 'unknown';
}

export function formatCoverageCell(row) {
  const start = toFiniteOrNull(row?.start_coverage_ratio);
  const end = toFiniteOrNull(row?.end_coverage_ratio);
  if (start === null && end === null) return '未知';
  return `${start === null ? '未知' : percent(start)} → ${end === null ? '未知' : percent(end)}`;
}

/** 两期解译范围的空间交集：面积与占矿区的比例；算不出来显示「未知」。 */
export function formatCommonValidCell(row) {
  const ratio = toFiniteOrNull(row?.common_valid_ratio);
  const area = toFiniteOrNull(row?.common_valid_area_m2);
  if (ratio === null && area === null) return '未知';
  const ratioText = ratio === null ? '' : `（${percent(ratio)}）`;
  const areaText = area === null ? '' : `${Math.round(area).toLocaleString('zh-CN')} m²`;
  return `${areaText || '比例未知'}${ratioText}`;
}

/** 提醒值（0~1）的百分比文字；后端没配提醒值时不判可比性，界面写明。 */
export function warnPercentText(value) {
  const ratio = toFiniteOrNull(value);
  return ratio === null ? '（未配置）' : `${(ratio * 100).toFixed(0)}%`;
}

/** 占比变化单元格的文字：可比矿山给出升降；不可比的不给数（两期占比不能相减）。 */
export function formatDeltaCell(row, digits = 2) {
  const state = comparability(row);
  if (state === 'incomparable') return '不可比';
  const delta = toFiniteOrNull(row?.delta_percent);
  return delta === null ? '-' : delta.toFixed(digits);
}
