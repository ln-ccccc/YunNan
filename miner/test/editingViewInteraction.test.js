import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { compileScript, parse } from '@vue/compiler-sfc';
import * as Vue from 'vue';
import * as editing from '../src/utils/editingResults.js';

function setup(saved = null) {
  let stored = saved;
  const requests = [];
  const scrollContainer = { scrollTop: 180 };
  const dependencies = {
    ...Vue, ...editing,
    axios: { get: async (url) => { requests.push(url); return url === '/api/projects'
      ? { data: { data: { items: [{ id: 106, name: '项目' }] } } }
      : { data: { data: { items: [
        { result_id: 27, mine_fid: 424, year: 2025, vector_status: 'ready', effective: true },
        { result_id: 26, mine_fid: 424, year: 2024, vector_status: 'ready', effective: false },
      ] } } }; } },
    getSelectedProjectId: () => null, setSelectedProjectId: () => {},
    formatLifecycleStatus: (status) => status,
    window: { location: { href: 'http://localhost:4000/#/editing', protocol: 'http:', hostname: 'localhost' },
      sessionStorage: { getItem: () => stored, setItem: (_key, value) => { stored = value; } },
      requestAnimationFrame: (fn) => fn() },
    document: { querySelector: () => scrollContainer },
    auditEnv: {},
  };
  const source = fs.readFileSync(new URL('../src/components/EditingView.vue', import.meta.url), 'utf8');
  const { descriptor } = parse(source);
  const script = compileScript(descriptor, { id: 'editing' }).content.replace(/^import[\s\S]*?;\s*/gm, '').replaceAll('import.meta.env', 'auditEnv').replace('export default', 'return');
  const component = new Function('dependencies', `with (dependencies) { ${script} }`)(dependencies);
  const bindings = component.setup({}, { expose: () => {} });
  return { bindings, requests, scrollContainer, stored: () => JSON.parse(stored) };
}
const flush = () => new Promise(resolve => setImmediate(resolve));
test('成果列表恢复项目及筛选，并保存页码和滚动', async () => {
  const h = setup(JSON.stringify({ projectId: 106, query: '424', year: '2025', status: 'ready', effectiveness: 'all', sort: 'year_asc', page: 1, scrollTop: 150 }));
  await flush(); await flush();
  assert.equal(h.bindings.selectedProjectId.value, 106);
  assert.deepEqual(h.bindings.filteredResults.value.map(row => row.resultId), [27]);
  assert.equal(h.scrollContainer.scrollTop, 150);
  h.scrollContainer.scrollTop = 180;
  h.bindings.rememberState();
  assert.equal(h.stored().projectId, 106); assert.equal(h.stored().query, '424'); assert.equal(h.stored().scrollTop, 180);
});
