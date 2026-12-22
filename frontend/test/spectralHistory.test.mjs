import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  buildSpectralHistoryCards,
  hasSpectralDetail,
  spectralDetailRows,
  spectralHistoryErrorText,
  spectralHistoryTitle,
} from '../src/utils/spectralHistory.mjs';

// 与后端共用同一批契约样例：后端测试拿真实响应逐字段比对，这里拿它驱动页面展示规则
const fixture = (name) => JSON.parse(readFileSync(
  new URL(`../../tests/fixtures/project-hub-v1/${name}.json`, import.meta.url), 'utf8'));
const BASE = 'http://127.0.0.1:5008/';

test('光谱历史列表的四种响应：成功建卡片，无数据为空，参数错误与失败取服务端原话', () => {
  const cards = buildSpectralHistoryCards(fixture('spectral-history-project').data, BASE);
  assert.equal(cards.length, 1);
  assert.equal(cards[0].display_index, 1);
  assert.equal(cards[0].before_img, `${BASE}_uploads/photos/res/preview_000000000000.png`);
  assert.equal(cards[0].data.fid_count, 2);
  assert.equal(hasSpectralDetail(cards[0].data), true);
  assert.deepEqual(buildSpectralHistoryCards(fixture('spectral-history-empty').data, BASE), []);
  for (const name of ['spectral-history-invalid-project', 'spectral-history-missing-project']) {
    const body = fixture(name);
    assert.equal(body.success, false);
    assert.equal(spectralHistoryErrorText({ response: { data: body } }), body.msg);
  }
});

test('全局历史里的旧记录：缺图保持为空，无数据或无归属的记录不提供逐矿明细', () => {
  const cards = buildSpectralHistoryCards(fixture('spectral-history-all').data, BASE);
  const byId = Object.fromEntries(cards.map((card) => [card.id, card]));
  assert.equal(byId[5].before_img, null);
  assert.equal(byId[5].after_img, null);
  assert.equal(byId[1].after_img, `${BASE}_uploads/photos/res/spectral_ndvi_000000000000.png`);
  assert.deepEqual([5, 4, 3, 2, 1].map((id) => hasSpectralDetail(byId[id].data)), [false, false, false, false, true]);
});

test('逐矿明细是否可展开：只认正整数矿山数或非空内联明细', () => {
  const none = [
    null, undefined, 0, 'x', {}, { fid_count: 0 }, { fid_count: -1 }, { fid_count: '2' },
    { fid_stats: [] }, { fid_stats: null }, { fid_count: 2.5 },
  ];
  for (const data of none) assert.equal(hasSpectralDetail(data), false, JSON.stringify(data));
  assert.equal(hasSpectralDetail({ fid_count: 565 }), true);
  assert.equal(hasSpectralDetail({ fid_stats: [{ fid: 7, mean: 0.25, pixel_count: 4 }] }), true);
});

test('逐矿明细响应转表格行：缺失或损坏按空处理', () => {
  const detail = fixture('spectral-detail').data;
  assert.deepEqual(spectralDetailRows(detail).map((row) => row.fid), [530102, 530103]);
  assert.deepEqual(detail.matched_fid_list, [530102, 530103]);
  for (const broken of [undefined, null, {}, { fid_stats: 'x' }, { fid_stats: null }]) {
    assert.deepEqual(spectralDetailRows(broken), []);
  }
  assert.equal(fixture('spectral-detail-missing').success, false);
});

test('标题区分本项目与全部，失败提示在没有服务端信息时用通用文案', () => {
  assert.equal(spectralHistoryTitle(3), '本项目光谱历史');
  assert.equal(spectralHistoryTitle(null), '全部光谱历史');
  assert.equal(spectralHistoryErrorText(new Error('网络异常')), '网络异常');
  assert.equal(spectralHistoryErrorText({ response: { data: fixture('spectral-history-missing-project') } }), '项目不存在');
  assert.equal(spectralHistoryErrorText({}), '历史记录读取失败，请刷新重试');
});

test('异常逐矿行不会阻断整张表，合法零值和字符串矿山编号保持不变', () => {
  const rows = spectralDetailRows({ fid_stats: [
    null, false, 'bad', [], {}, { fid: '   ' }, { fid: {} },
    { fid: 0, mean: 0, pixel_count: 0 },
    { fid: '001', mean: [0], pixel_count: -2 },
  ] });
  assert.deepEqual(rows, [
    { fid: 0, mean: 0, pixel_count: 0 },
    { fid: '001', mean: null, pixel_count: null },
  ]);
});
