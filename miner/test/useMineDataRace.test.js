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

test('底图 manifest 不等 /stats：stats 慢时地图先渲染，统计后到', async () => {
  const { loadData, mapManifest, mineTotal } = useMineData(() => 1);
  const pending = {};
  setupAdapter([
    { match: '/map/manifest', run: ok({ tile_url: '/tiles/projects/1/2/{z}/{x}/{y}.png' }) },
    { match: '/geojson', run: ok({ type: 'FeatureCollection', features: [] }) },
    { match: '/stats', run: (resolve, _reject, config) => { pending.stats = () => resolve({ data: { data: { mineTotal: 5 } }, status: 200, statusText: 'OK', headers: {}, config }); } },
  ]);
  const loading = loadData();
  await new Promise((r) => setImmediate(r));
  // /stats 还挂着：地图 manifest 必须已经落地（切项目时底图先出现，不等侧栏聚合）
  assert.ok(mapManifest.value?.tile_url, 'manifest 应在 stats 之前先落到 mapManifest');
  assert.equal(mineTotal.value, 0);
  pending.stats();
  await loading;
  assert.equal(mineTotal.value, 5);
});

test('stats 失败不推翻已渲染的地图，只报统计错误', async () => {
  const { loadData, mapManifest, dataLoadError } = useMineData(() => 1);
  setupAdapter([
    { match: '/map/manifest', run: ok({ tile_url: '/tiles/projects/1/2/{z}/{x}/{y}.png' }) },
    { match: '/geojson', run: ok({ type: 'FeatureCollection', features: [] }) },
    { match: '/stats', run: fail },
  ]);
  await loadData();
  assert.ok(mapManifest.value?.tile_url, 'stats 失败时底图 manifest 必须保留');
  // 错误要浮出来（取服务端 msg 口径），但地图不因此清空
  assert.ok(dataLoadError.value, 'stats 失败必须给出可见错误');
});

test('上次定位的矿山 ID 不会把切换后的州市筛成空集', () => {
  const model = useMineData(() => 1);
  const first = { properties: { FID_1: 1, SHI: '甲市' } };
  const second = { properties: { FID_1: 2, SHI: '乙市', status_normalized: 'treated' } };
  model.allMinesData.value = [first, second];
  model.searchMineId.value = '1';
  model.filterCity.value = '乙市';
  model.applyFilters();
  assert.deepEqual(model.filteredMinesData.value, [second]);
  model.filterStatus.value = 'untreated';
  model.applyFilters();
  assert.deepEqual(model.filteredMinesData.value, []);
  model.resetFilters();
  assert.deepEqual(model.filteredMinesData.value, [first, second]);
});
