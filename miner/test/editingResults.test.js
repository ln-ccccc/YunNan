import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { filterEditingResults, normalizeEditingState, editingEditorUrl } from '../src/utils/editingResults.js';

const rows = [
  { resultId: 7, fid: 424, mineName: '青山', year: 2024, vectorStatus: 'ready', effective: false },
  { resultId: 9, fid: 424, mineName: '青山', year: 2025, vectorStatus: 'ready', effective: true },
  { resultId: 8, fid: 1330, mineName: '白云', year: 2025, vectorStatus: 'vector_failed', effective: null },
];
test('按名称、FID、年份、状态及有效性过滤，未知有效性不被误判为历史成果', () => {
  assert.deepEqual(filterEditingResults(rows, { query: '青山', effectiveness: 'all' }).map(r => r.resultId), [9, 7]);
  assert.deepEqual(filterEditingResults(rows, { query: '1330', effectiveness: 'all' }).map(r => r.resultId), [8]);
  assert.deepEqual(filterEditingResults(rows, { year: '2025', status: 'ready', effectiveness: 'current' }).map(r => r.resultId), [9]);
  assert.deepEqual(filterEditingResults(rows, { effectiveness: 'current' }).map(r => r.resultId), [9, 8]);
  assert.deepEqual(filterEditingResults(rows, { effectiveness: 'superseded' }).map(r => r.resultId), [7]);
});
test('排序稳定且不更改原始成果数组', () => {
  assert.deepEqual(filterEditingResults(rows, { effectiveness: 'all', sort: 'year_asc' }).map(r => r.resultId), [7, 9, 8]);
  assert.deepEqual(rows.map(r => r.resultId), [7, 9, 8]);
});
test('恢复状态仅接受受限字段与有限值', () => {
  assert.deepEqual(normalizeEditingState({ projectId: '106', query: '424', year: '2025', status: 'ready', effectiveness: 'all', sort: 'year_asc', page: 3, scrollTop: 200 }), { projectId: 106, query: '424', year: '2025', status: 'ready', effectiveness: 'all', sort: 'year_asc', page: 3, scrollTop: 200 });
  const state = normalizeEditingState({ projectId: -1, status: 'bad', effectiveness: 'bad', sort: 'bad', page: -2, scrollTop: Infinity });
  assert.equal(state.projectId, null); assert.equal(state.status, 'all'); assert.equal(state.effectiveness, 'current'); assert.equal(state.sort, 'year_desc'); assert.equal(state.page, 1); assert.equal(state.scrollTop, 0);
});
test('编辑链接仅携带固定来源枚举，不接受任意跳转地址', () => {
  const url = new URL(editingEditorUrl('http://localhost:3000', { href: 'http://10.0.0.5:4000/#/editing', hostname: '10.0.0.5' }, 106, 27));
  assert.equal(url.origin, 'http://10.0.0.5:3000'); assert.equal(url.pathname, '/classification-results/editor');
  assert.equal(url.searchParams.get('source'), 'editing'); assert.equal(url.searchParams.get('return_to'), null);
});

test('图斑编辑列表的返回状态只用一次：用完即删，存着的项目已不存在时丢弃', () => {
  const source = readFileSync(new URL('../src/components/EditingView.vue', import.meta.url), 'utf8');
  assert.match(source, /const forgetStoredState = \(\) => \{\s*restoredState = null;\s*try \{ window\.sessionStorage\.removeItem\(STORAGE_KEY\); \}/);
  const load = source.slice(source.indexOf('const loadResults = async () => {'), source.indexOf('const statusText ='));
  assert.match(load, /forgetStoredState\(\);/);
  assert.doesNotMatch(load, /restoredState = null/, '不得只清内存变量而把会话存储里的旧状态留下');
  const projects = source.slice(source.indexOf('const loadProjects = async () => {'), source.indexOf('const EDITABLE_STATUS'));
  assert.match(projects, /!projects\.value\.some\(\(p\) => p\.id === restoredState\.projectId\)\) forgetStoredState\(\);/);
});
