import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildCsv,
  csvCell,
  escapeHtml,
  extractErrorMessage,
  formatFixedOrDash,
  isPieEmpty,
  requestFailureReason,
  toFiniteOrNull,
} from '../src/utils/displayHelpers.js';
import { makeStatBarOption } from '../src/components/statBarOption.js';

test('escapeHtml 转义 HTML 特殊字符', () => {
  assert.equal(escapeHtml('<img src=x onerror=alert(1)>&"\''), '&lt;img src=x onerror=alert(1)&gt;&amp;&quot;&#39;');
  assert.equal(escapeHtml(null), '');
  assert.equal(escapeHtml(12), '12');
});

test('statBar tooltip formatter 转义类目名', () => {
  const option = makeStatBarOption({ names: [], values: [] });
  const html = option.tooltip.formatter([{ name: '<script>alert(1)</script>', value: 3 }]);
  assert.ok(!html.includes('<script>'));
  assert.ok(html.includes('&lt;script&gt;'));
  assert.ok(html.includes('<br/>3 个'));
});

test('formatFixedOrDash 对 null/非有限值显示 --', () => {
  assert.equal(formatFixedOrDash(null), '--');
  assert.equal(formatFixedOrDash(undefined), '--');
  assert.equal(formatFixedOrDash(''), '--');
  assert.equal(formatFixedOrDash(NaN), '--');
  assert.equal(formatFixedOrDash('abc'), '--');
  assert.equal(formatFixedOrDash(12.345, 1), '12.3');
  assert.equal(formatFixedOrDash(0, 1), '0.0');
});

test('toFiniteOrNull 不把缺失值变成 0', () => {
  assert.equal(toFiniteOrNull(null), null);
  assert.equal(toFiniteOrNull(''), null);
  assert.equal(toFiniteOrNull(undefined), null);
  assert.equal(toFiniteOrNull(0), 0);
  assert.equal(toFiniteOrNull('1.5'), 1.5);
});

test('csvCell 中和公式注入并保持引号转义', () => {
  for (const lead of ['=', '+', '-', '@', '\t', '\r']) {
    assert.ok(csvCell(`${lead}cmd`).replace(/^"/, '').startsWith("'"), `lead ${JSON.stringify(lead)}`);
  }
  assert.equal(csvCell('=1+1'), "'=1+1");
  assert.equal(csvCell('a,b'), '"a,b"');
  assert.equal(csvCell('say "hi"'), '"say ""hi"""');
  assert.equal(csvCell(null), '');
  assert.equal(csvCell(0), '0');
});

test('buildCsv 以 UTF-8 BOM 开头', () => {
  const csv = buildCsv(['A', 'B'], [['矿山', '=HYPERLINK("x")']]);
  assert.equal(csv.charCodeAt(0), 0xfeff);
  assert.ok(csv.includes('矿山,"\'=HYPERLINK(""x"")"'));
});

test('extractErrorMessage 优先 msg，再 error，最后中文兜底', () => {
  assert.equal(extractErrorMessage({ response: { data: { msg: '甲', error: '乙' } }, message: 'Request failed with status code 404' }, '兜底'), '甲');
  assert.equal(extractErrorMessage({ response: { data: { error: '乙' } } }, '兜底'), '乙');
  assert.equal(extractErrorMessage({ message: 'Request failed with status code 404' }, '兜底'), '兜底');
  assert.equal(extractErrorMessage(undefined, '兜底'), '兜底');
});

test('请求层错误给中文原因，不外露英文 axios 提示', () => {
  const network = { isAxiosError: true, code: 'ERR_NETWORK', message: 'Network Error' };
  assert.equal(requestFailureReason(network), '网络连接中断');
  assert.equal(requestFailureReason({ code: 'ECONNABORTED', message: 'timeout of 15000ms exceeded' }), '请求超时');
  // 有响应的 HTTP 错误与发请求之前就抛出的普通 Error 都不算请求层错误
  assert.equal(requestFailureReason({ response: { status: 500 }, message: 'Request failed with status code 500' }), '');
  assert.equal(requestFailureReason(new Error('boom')), '');
  assert.equal(extractErrorMessage(network, '底图上传失败'), '底图上传失败');
});

test('isPieEmpty 合计为 0 或缺失时为空', () => {
  assert.equal(isPieEmpty(0, 0), true);
  assert.equal(isPieEmpty(undefined, null), true);
  assert.equal(isPieEmpty(0, 2), false);
});

test('csvCell 数值（含负数）原样输出，不被当成公式', async () => {
  const { csvCell } = await import('../src/utils/displayHelpers.js');
  assert.equal(csvCell(-0.12), '-0.12');
  assert.equal(csvCell(0), '0');
  assert.equal(csvCell(Number.NaN), '');
  assert.equal(csvCell('-cmd'), "'-cmd");
});
