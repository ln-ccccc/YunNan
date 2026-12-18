import assert from 'node:assert/strict';
import test from 'node:test';

import { snapshotContentText } from '../src/projectWorkspace/snapshotContent.js';

test('快照内容摘要：写明带没带指数数据，没有就明说没有', () => {
  assert.equal(
    snapshotContentText({ mines: 565, datasets: 3, exports: 0, activities: 50, indices: { mines: 565, types: ['ndvi', 'ndwi'], sources: 3 } }),
    '含：矿山 565 座、数据登记 3 份、指数数据 NDVI、NDWI（565 座，来源表 3 份）、活动记录 50 条；不含影像、瓦片和成果文件本身（只带它们的登记信息）',
  );
  assert.equal(
    snapshotContentText({ mines: 565, datasets: 5, exports: 2, activities: 12, indices: { mines: 0, types: [], sources: 0 } }),
    '含：矿山 565 座、数据登记 5 份、指数数据：无、导出记录 2 条、活动记录 12 条；不含影像、瓦片和成果文件本身（只带它们的登记信息）',
  );
});

test('快照内容摘要：这项功能上线前的快照没有摘要，也不当成"没有数据"', () => {
  assert.match(snapshotContentText(null), /内容明细未记录/);
  assert.match(snapshotContentText(undefined), /可下载清单查看/);
});
