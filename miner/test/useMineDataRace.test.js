import assert from 'node:assert/strict';
import test from 'node:test';

import { useMineData } from '../src/composables/useMineData.js';

// 用可控 deferred 替换 axios.get 的网络层：通过 axios 默认 adapter 注入
import axios from 'axios';

function setupAdapter(handlers) {
  axios.defaults.adapter = (config) => new Promise((resolve, reject) => {
    const url = config.url;
    const h = handlers.find((x) => url.includes(x.match) && (!x.fid || url.includes(`fid=${x.fid}`) || url.includes(`/mines/${x.fid}/`)));
    if (!h) return reject(Object.assign(new Error('no handler ' + url), { config }));
    h.run(resolve, reject, config);
  });
}
const ok = (data) => (resolve, _r, config) => resolve({ data: { data }, status: 200, statusText: 'OK', headers: {}, config });
const fail = (_res, reject, config) => reject(Object.assign(new Error('Request failed with status code 404'), { config, response: { status: 404, data: { msg: '不存在' } } }));

test('FR-16 指数请求失败不影响矩阵与溯源', async () => {
  const { fetchIndices, mineChangeMatrix, mineTraceability, mineDetailLoading } = useMineData(() => 1);
  setupAdapter([
    { match: '/mines/indices', run: fail },
    { match: '/mines/change-matrix', run: ok({ has_change_matrix: true, headers: ['a'], matrix: [] }) },
    { match: '/mines/original-imagery', run: ok({ items: [] }) },
    { match: '/traceability', run: ok({ years: [{ year: 2020 }] }) },
  ]);
  await fetchIndices(7);
  assert.equal(mineChangeMatrix.value.has_change_matrix, true);
  assert.equal(mineTraceability.value.years.length, 1);
  assert.equal(mineDetailLoading.value, false);
});

test('FR-03 打开新矿山时清空旧数据、置 loading，并丢弃过期响应', async () => {
  const { fetchIndices, mineChangeMatrix, mineDetailLoading } = useMineData(() => 1);
  const pending = {};
  const slow = (fid) => (resolve, _r, config) => { pending[fid] = () => resolve({ data: { data: { fid, has_change_matrix: true, headers: [], matrix: [] } }, status: 200, statusText: 'OK', headers: {}, config }); };
  const empty = ok({});
  setupAdapter([
    { match: '/mines/indices', run: empty },
    { match: '/mines/change-matrix', fid: 'A', run: slow('A') },
    { match: '/mines/change-matrix', fid: 'B', run: slow('B') },
    { match: '/mines/original-imagery', run: ok({ items: [] }) },
    { match: '/traceability', run: ok({ years: [] }) },
  ]);
  const pa = fetchIndices('A');
  await new Promise((r) => setImmediate(r));
  const pb = fetchIndices('B');
  assert.equal(mineChangeMatrix.value, null);
  assert.equal(mineDetailLoading.value, true);
  await new Promise((r) => setImmediate(r));
  pending.B();
  await pb;
  assert.equal(mineChangeMatrix.value.fid, 'B');
  assert.equal(mineDetailLoading.value, false);
  pending.A();
  await pa;
  assert.equal(mineChangeMatrix.value.fid, 'B');
});
