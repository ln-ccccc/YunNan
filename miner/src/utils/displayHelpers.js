// 展示层纯函数：HTML 转义、缺失值格式化、CSV 导出、错误文案提取。

// ECharts tooltip 以 HTML 渲染，导入的矢量属性名可能含标签，必须转义（FR-15）
export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

// null/undefined/'' 表示缺失，不能被 Number() 变成 0
export function toFiniteOrNull(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

// 缺失或非有限数一律显示 '--'
export function formatFixedOrDash(value, digits = 1) {
  const n = toFiniteOrNull(value);
  return n === null ? '--' : n.toFixed(digits);
}

// CSV 单元格：中和电子表格公式注入（= + - @ 制表符 回车开头加 '），再按 RFC4180 加引号
export function csvCell(value) {
  if (value === null || value === undefined) return '';
  // 数值原样输出：负数（如变化量 -0.12）不能被当成公式前缀改成文本
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : '';
  let text = String(value);
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

export const CSV_BOM = '﻿';

export function buildCsv(header, rows) {
  return CSV_BOM + [header, ...rows].map((row) => row.map(csvCell).join(',')).join('\r\n');
}

// 没有响应的请求层错误的中文原因（网络中断 / 超时）；有响应或不是请求层错误时返回空串。
// axios 的原始提示是英文（Network Error / timeout of 15000ms exceeded），不直接给用户看。
export function requestFailureReason(error) {
  if (!error || error.response) return '';
  const message = String(error.message || '');
  if (error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT' || /timeout/i.test(message)) return '请求超时';
  if (error.isAxiosError === true || error.code === 'ERR_NETWORK' || message === 'Network Error') return '网络连接中断';
  return '';
}

// 后端错误字段为 msg（旧代码读 error），都没有时回退中文文案，避免用户看到英文 axios 提示
export function extractErrorMessage(error, fallback) {
  const data = error?.response?.data;
  return data?.msg || data?.error || fallback;
}

// 治理/未治理合计非正（或缺失）时饼图应显示空状态
export function isPieEmpty(...counts) {
  return counts.reduce((sum, c) => sum + (toFiniteOrNull(c) ?? 0), 0) <= 0;
}
