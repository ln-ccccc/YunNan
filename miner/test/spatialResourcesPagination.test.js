import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const spatialResourcesSource = fs.readFileSync(
  new URL('../src/components/projectWorkspace/ProjectSpatialResources.vue', import.meta.url),
  'utf8',
);

// 2026-12-03 使用人反馈：导入目录的底图候选与一次性导入几百座矿山的「已绑定矿山」
// 整列渲染过长——两个列表都按 7 条一页翻页。
test('底图候选与已绑定矿山列表按 7 条一页分页渲染', () => {
  assert.match(
    spatialResourcesSource,
    /const LIST_PAGE_SIZE = 7;/,
    '分页大小固定为 7 条/页',
  );
  assert.match(
    spatialResourcesSource,
    /v-for="item in pagedBasemapCandidates"/,
    '底图候选必须渲染分页切片而不是整列 basemapCandidates',
  );
  assert.match(
    spatialResourcesSource,
    /v-for="item in pagedMineOptions"/,
    '已绑定矿山必须渲染分页切片而不是整列 mineOptions',
  );
  // 列表刷新（上传成功/刷新导入目录）后回到第一页，避免停在过期页码
  assert.match(
    spatialResourcesSource,
    /watch\(\s*\(\) => \[props\.basemapCandidates, props\.mineOptions\],[\s\S]*?basemapCandidatePage\.value = 1;[\s\S]*?mineOptionPage\.value = 1;/,
    '列表数据变化时两个分页页码必须重置到第一页',
  );
  // 翻页控件在只有一页时不渲染，页码指示带总数
  assert.match(
    spatialResourcesSource,
    /v-if="basemapCandidatePageCount > 1"/,
    '候选不足一页时不出现翻页控件',
  );
  assert.match(
    spatialResourcesSource,
    /v-if="mineOptionPageCount > 1"/,
    '矿山不足一页时不出现翻页控件',
  );
});

// 2026-12-05 最终综合验收：底图上传成功后会自动选中刚上传的底图，而导入目录里可能有
// 几百个候选，新底图排在后面几页。选中项变化时要翻到它所在的页，否则选中的底图在屏幕上看不见。
// 列表刷新的监听在前（页码回第一页）、选中项的监听在后，两者同一刻触发时以选中项为准。
test('选中项变化时底图候选翻到它所在的那一页', () => {
  const listWatcher = spatialResourcesSource.indexOf('() => [props.basemapCandidates, props.mineOptions]');
  const selectionWatcher = spatialResourcesSource.indexOf('() => props.selectedBasemapCandidate,');
  assert.ok(listWatcher > 0 && selectionWatcher > listWatcher, '选中项监听必须在列表监听之后注册');
  assert.match(
    spatialResourcesSource.slice(selectionWatcher),
    /^\(\) => props\.selectedBasemapCandidate,\s*\(candidate\) => \{[\s\S]*?basemapCandidatePage\.value = Math\.floor\(index \/ LIST_PAGE_SIZE\) \+ 1;/,
    '选中项变化时按它在列表中的下标换算页码',
  );
});
