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
