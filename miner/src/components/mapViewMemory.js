import { nextTick, watch } from 'vue';

// 登录期间由 App 持有。只记录界面选择，矿界、指标和影像始终从当前项目重新获取。
export function rememberMapView(memory, projectId, model, restoreSelection) {
  if (!memory) return;
  const {
    filterCity, filterMethod, filterStatus, searchMineId, selectedMine, selectedTab, selectedVisible,
    cityOptions, miningMethodOptions, mapManifest, applyFilters,
  } = model;
  const saved = memory.get(projectId);
  if (saved) {
    filterCity.value = saved.city;
    filterMethod.value = saved.method;
    filterStatus.value = saved.status;
    searchMineId.value = saved.query;

    // 清单和矿界一起到达，等筛选后的图层挂载再按精确 FID 定位，绝不回退到名称匹配。
    watch(mapManifest, async () => {
      if (!mapManifest.value?.tile_url) return;
      if (filterCity.value && !cityOptions.value.includes(filterCity.value)) filterCity.value = '';
      if (filterMethod.value && !miningMethodOptions.value.includes(filterMethod.value)) filterMethod.value = '';
      if (filterCity.value !== saved.city || filterMethod.value !== saved.method) applyFilters();
      await nextTick();
      if (saved.fid != null) restoreSelection(saved.fid, saved.tab);
    }, { once: true });
  }

  watch([filterCity, filterMethod, filterStatus, searchMineId, selectedMine, selectedTab], () => {
    memory.set(projectId, {
      city: filterCity.value,
      method: filterMethod.value,
      status: filterStatus.value,
      query: searchMineId.value,
      fid: selectedVisible.value ? selectedMine.value.mine_id : null,
      tab: selectedTab.value,
    });
  });
}
