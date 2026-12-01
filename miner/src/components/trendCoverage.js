import { toFiniteOrNull } from '../utils/displayHelpers.js';
import { coverageThreshold } from './mineDetailPresentation.js';

/**
 * 趋势表里每一行的「解译范围」：两端年份图斑各自盖住矿区的比例（0~1）。
 * 某一年影像只盖住矿区一角时，那一年的地类占比只描述这一角，与另一年的占比相减
 * 得到的升降没有意义（2026-12-01 真实数据：某矿 2025 年只盖住 5.7%，表里写「裸地 66.87% → 0.98%」）。
 */

export function trendCoverageThreshold(report) {
  return coverageThreshold(report?.coverage_warn_ratio);
}

const knownRatios = (row) => [row?.start_coverage_ratio, row?.end_coverage_ratio]
  .map((value) => toFiniteOrNull(value))
  .filter((value) => value !== null);

/** 两端里只要有一端已知盖不住矿区，这行的升降就不可比；两端都未知时不算。 */
export function isIncomparable(row, threshold) {
  const known = knownRatios(row);
  return known.length > 0 && Math.min(...known) < threshold;
}

const percent = (value) => `${(value * 100).toFixed(1)}%`;

export function formatCoverageCell(row) {
  const start = toFiniteOrNull(row?.start_coverage_ratio);
  const end = toFiniteOrNull(row?.end_coverage_ratio);
  if (start === null && end === null) return '未知';
  return `${start === null ? '未知' : percent(start)} → ${end === null ? '未知' : percent(end)}`;
}
