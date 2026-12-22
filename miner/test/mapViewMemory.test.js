import test from 'node:test';
import assert from 'node:assert/strict';
import { computed, effectScope, nextTick, ref } from 'vue';
import { useMineData } from '../src/composables/useMineData.js';
import { rememberMapView } from '../src/components/mapViewMemory.js';

function mount(memory, id) {
  const scope = effectScope();
  const selectedMine = ref({});
  const selectedTab = ref('Classification');
  const restored = [];
  const model = useMineData(id);
  const selectedVisible = computed(() => model.filteredMinesData.value.some(
    item => item.properties.FID_1 === selectedMine.value.mine_id,
  ));
  scope.run(() => rememberMapView(memory, id, {
    ...model, selectedMine, selectedTab, selectedVisible,
  }, (fid, tab) => restored.push([fid, tab])));
  return { ...model, selectedMine, selectedTab, restored, stop: () => scope.stop() };
}

test('同一 FID 不跨项目，返回时按当前矿界恢复选择，注销清空后无残留', async () => {
  const memory = new Map();
  const a = mount(memory, 7);
  a.filterCity.value = '甲市';
  a.filterMethod.value = '露天';
  a.filterStatus.value = 'treated';
  a.searchMineId.value = '矿山';
  a.selectedMine.value = { mine_id: 12, name: '不缓存详情' };
  a.filteredMinesData.value = [{ properties: { FID_1: 12 } }];
  a.selectedTab.value = 'NDVI';
  await nextTick();
  a.stop();
  assert.deepEqual(memory.get(7), {
    city: '甲市', method: '露天', status: 'treated', query: '矿山', fid: 12, tab: 'NDVI',
  });
  const b = mount(memory, 8);
  assert.equal(b.filterCity.value, '');
  assert.equal(b.searchMineId.value, '');
  b.stop();
  const back = mount(memory, 7);
  assert.equal(back.filterCity.value, '甲市');
  assert.equal(back.filterStatus.value, 'treated');
  back.cityOptions.value = ['甲市'];
  back.miningMethodOptions.value = ['露天'];
  back.mapManifest.value = { tile_url: '/tiles' };
  await nextTick();
  await nextTick();
  assert.deepEqual(back.restored, [[12, 'NDVI']]);
  back.stop();
  memory.clear();
  const nextLogin = mount(memory, 7);
  assert.equal(nextLogin.searchMineId.value, '');
  nextLogin.stop();
});

test('新矿界不再包含原有州市或开采方式时清除失效筛选', async () => {
  const memory = new Map([[7, {
    city: '甲市', method: '露天', status: '', query: '', fid: null, tab: 'Classification',
  }]]);
  const model = mount(memory, 7);
  model.cityOptions.value = ['乙市'];
  model.allMinesData.value = [{ properties: { FID_1: 14, SHI: '乙市' } }];
  model.mapManifest.value = { tile_url: '/tiles' };
  await nextTick();
  await nextTick();
  assert.equal(model.filterCity.value, '');
  assert.equal(model.filterMethod.value, '');
  assert.equal(model.filteredMinesData.value.length, 1);
  assert.deepEqual(model.restored, []);
  model.stop();
});
